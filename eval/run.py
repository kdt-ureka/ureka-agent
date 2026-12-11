"""합성 평가 예시(eval/cases.json)를 돌린다. 서버 이미지에는 들어가지 않는다(로컬·평가 전용).

    python -m eval.run --dry-run     # Gemini를 부르지 않고, 표 판정이 예시의 정답과 같은지만 본다
    python -m eval.run               # GEMINI_API_KEY로 예시마다 Gemini를 한 번 부른다(유료 호출)

예시는 두 묶음이다.
- tableClear: 표가 분명히 답하는 경우. 정답이 하나다. LLM의 출력이 검사를 통과하고 정답과 같은지 센다.
- tableOpen: 표가 정하지 않은 경우. 정답이 없다. LLM의 출력을 적어 두고 사람이 본다.

결과는 eval/results/에 JSON으로 남긴다(Git에 넣지 않는다). 입력은 센 값과 지어낸 이름뿐이다.
"""

import argparse
import asyncio
import json
import time
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI

from app.config import Settings
from app.counting import Counts, GenreCount, PersonCount
from app.genai import GenAIError, generate_json
from app.prompt import OUTPUT_SCHEMA, PROMPT_VERSION, check_output, system_prompt
from app.table import Verdict, decide

ROOT = Path(__file__).parent


def load_cases() -> dict:
    return json.loads((ROOT / "cases.json").read_text(encoding="utf-8"))


def build_counts(case_input: dict) -> Counts:
    ordered = sorted(case_input["genres"], key=lambda item: (-item["count"], item["name"]))
    people = case_input["people"]
    return Counts(
        opened_count=case_input["openedCount"],
        search_count=case_input["searchCount"],
        genres=tuple(GenreCount(f"G{i}", g["name"], g["count"]) for i, g in enumerate(ordered, start=1)),
        people=tuple(
            PersonCount(f"P{i}", p["name"], str(1000 + i), p["clickCount"], p["openedFromPersonPage"])
            for i, p in enumerate(people, start=1)
        ),
        clicked_any_person=case_input.get("clickedAnyPerson", any(p["clickCount"] > 0 for p in people)),
    )


def table_matches(counts: Counts, verdict: Verdict, expected: dict) -> bool:
    """표 판정이 예시의 정답과 같은가."""
    if not verdict.determined or verdict.action != expected["action"]:
        return False
    if verdict.situation != expected["situation"]:
        return False
    if expected["action"] == "NONE":
        return True
    names = {counts.candidate(key).name for key in verdict.allowed_keys}
    return verdict.pick_type == expected["pickType"] and names == {expected["pick"]}


async def call(app: FastAPI, settings: Settings, counts: Counts, verdict: Verdict) -> dict:
    started = time.monotonic()
    try:
        output, execution = await generate_json(
            app,
            settings,
            system_prompt(),
            json.dumps(counts.llm_input(), ensure_ascii=False, separators=(",", ":")),
            OUTPUT_SCHEMA,
            started + settings.judge_timeout_seconds,
            lambda: True,
        )
    except GenAIError as exc:
        return {"reasonCode": exc.reason, "execution": exc.metrics}
    judgment = check_output(output, counts, verdict)
    picked = counts.candidate(judgment.pick) if judgment and judgment.pick else None
    return {
        "reasonCode": "JUDGED" if judgment else "INVALID_OUTPUT",
        "output": output,
        "pickName": picked.name if picked else None,
        "pickType": ("PERSON" if isinstance(picked, PersonCount) else "GENRE") if picked else None,
        "execution": execution,
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Gemini를 부르지 않는다")
    parser.add_argument(
        "--pause", type=float, default=1.0, help="호출 사이에 쉬는 시간(초). 분당 한도를 함께 쓴다"
    )
    args = parser.parse_args()

    cases = load_cases()
    settings = Settings()
    app = FastAPI()
    rows: list[dict] = []
    table_wrong = 0
    for group in ("tableClear", "tableOpen"):
        for case in cases[group]:
            counts = build_counts(case["input"])
            verdict = decide(counts)
            row = {
                "id": case["id"],
                "group": group,
                "note": case["note"],
                "table": {
                    "determined": verdict.determined,
                    "situation": verdict.situation,
                    "action": verdict.action,
                },
            }
            if group == "tableClear" and not table_matches(counts, verdict, case["expected"]):
                table_wrong += 1
                row["tableMismatch"] = True
            if not args.dry_run:
                row["llm"] = await call(app, settings, counts, verdict)
                if group == "tableClear":
                    expected, llm = case["expected"], row["llm"]
                    row["correct"] = (
                        llm["reasonCode"] == "JUDGED"
                        and llm["output"]["action"] == expected["action"]
                        and llm["pickName"] == expected.get("pick")
                    )
                    row["situationCorrect"] = (
                        llm["reasonCode"] == "JUDGED" and llm["output"]["situation"] == expected["situation"]
                    )
                await asyncio.sleep(args.pause)
            rows.append(row)

    clear = [row for row in rows if row["group"] == "tableClear"]
    print(f"예시: 표가 답하는 경우 {len(clear)}개, 표가 정하지 않은 경우 {len(rows) - len(clear)}개")
    print(f"표 판정이 정답과 다른 예시: {table_wrong}개")
    if not args.dry_run:
        called = [row["llm"] for row in rows]
        latencies = sorted(c["execution"]["latencyMs"] for c in called if c.get("execution"))
        print(f"프롬프트 {PROMPT_VERSION}, 모델 {settings.generation_model}")
        print(f"표가 답하는 경우의 정답: {sum(row['correct'] for row in clear)}/{len(clear)}")
        print(
            f"  그 가운데 상황 번호까지 같은 것: {sum(row['situationCorrect'] for row in clear)}/{len(clear)}"
        )
        for reason in sorted({c["reasonCode"] for c in called}):
            print(f"reasonCode {reason}: {sum(c['reasonCode'] == reason for c in called)}개")
        if latencies:
            print(f"지연(ms): 가운데값 {latencies[len(latencies) // 2]}, 최대 {latencies[-1]}")
        for row in rows:
            if row["group"] == "tableClear" and not row["correct"]:
                print(f"  틀림 {row['id']} {row['note']}: {json.dumps(row['llm'], ensure_ascii=False)}")
            if row["group"] == "tableOpen":
                llm = row["llm"]
                answer = llm.get("output") if llm["reasonCode"] == "JUDGED" else llm["reasonCode"]
                print(
                    f"  사람이 볼 것 {row['id']} {row['note']}: {json.dumps(answer, ensure_ascii=False)}"
                    f" → {llm.get('pickName')}"
                )
        out = ROOT / "results"
        out.mkdir(exist_ok=True)
        path = out / f"{datetime.now():%Y%m%d-%H%M%S}_{PROMPT_VERSION}.json"
        path.write_text(
            json.dumps(
                {"promptVersion": PROMPT_VERSION, "model": settings.generation_model, "rows": rows},
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )
        print(f"결과 파일: {path}")
    return 1 if table_wrong else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
