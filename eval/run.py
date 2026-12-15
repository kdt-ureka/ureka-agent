"""합성 평가 예시(eval/cases.json)를 돌린다. 서버 이미지에는 들어가지 않는다(로컬·평가 전용).

    python -m eval.run --dry-run                       # Gemini를 부르지 않고, 표 판정이 예시의 정답과 같은지만 본다
    python -m eval.run                                 # 서비스의 프롬프트 버전으로 예시마다 3번씩 부른다(유료 호출)
    python -m eval.run --prompt-version dwell-act-v0.5 --repeat 3 --run-name v05-first
    python -m eval.run --call-llm-for-all          # 표가 답하는 예시에도 LLM을 부른다(v04-base와 같은 방식)

서비스는 표가 행동과 후보를 하나로 정하면 LLM을 부르지 않는다(2026-12-11 결정). 평가도 기본으로 같게 한다.
그런 예시는 표 판정만 확인하고, LLM은 표가 정하지 않은 예시에만 부른다.

예시는 두 묶음이다.
- tableClear: 표가 분명히 답하는 경우. 정답이 하나다. LLM의 출력이 검사를 통과하고 정답과 같은지 센다.
- tableOpen: 표가 정하지 않은 경우. 정답이 없다. LLM의 출력을 적어 두고 사람이 본다.

같은 예시를 여러 번 부르는 이유: temperature 0이어도 답이 흔들릴 수 있다. 한 번만 부르면 버전의 차이인지
우연인지 가릴 수 없다.

결과는 eval/results/<실행 이름>.json에 남긴다(Git에 넣지 않는다). 입력은 센 값과 지어낸 이름뿐이다.
결과에는 무엇으로 돌렸는지(프롬프트 버전과 파일 해시, 예시 파일 해시, 모델, 커밋)를 함께 적는다.
두 실행의 비교는 eval/compare.py가 한다.
"""

import argparse
import asyncio
import hashlib
import json
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI

from app.config import Settings
from app.counting import Counts, GenreCount, PersonCount
from app.genai import GenAIError, generate_json
from app.prompt import OUTPUT_SCHEMA, PROMPT_VERSION, check_output, prompt_sha256, prompt_text, user_input
from app.table import Verdict, decide

ROOT = Path(__file__).parent
CASES_PATH = ROOT / "cases.json"
RESULTS_DIR = ROOT / "results"
RUN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
DEFAULT_REPEAT = 3


def load_cases() -> dict:
    return json.loads(CASES_PATH.read_text(encoding="utf-8"))


def cases_sha256() -> str:
    return hashlib.sha256(CASES_PATH.read_bytes()).hexdigest()


def build_counts(case_input: dict) -> Counts:
    ordered = sorted(case_input["genres"], key=lambda item: (-item["count"], item["name"]))
    people = case_input["people"]
    # 예시의 인물 순서를 chat이 보내는 clickedPeople의 순서로 본다. 누르지 않은 인물(clickCount 0)은 자리가 없다.
    clicked = [p["name"] for p in people if p["clickCount"] > 0]
    key_of = {g["name"]: f"G{i}" for i, g in enumerate(ordered, start=1)}
    return Counts(
        opened_count=case_input["openedCount"],
        search_count=case_input["searchCount"],
        genres=tuple(
            GenreCount(f"G{i}", g["name"], g["count"], g.get("openedFromSearch", 0))
            for i, g in enumerate(ordered, start=1)
        ),
        people=tuple(
            PersonCount(
                f"P{i}",
                p["name"],
                str(1000 + i),
                p["clickCount"],
                p["openedFromPersonPage"],
                clicked.index(p["name"]) if p["name"] in clicked else None,
            )
            for i, p in enumerate(people, start=1)
        ),
        clicked_any_person=case_input.get("clickedAnyPerson", any(p["clickCount"] > 0 for p in people)),
        # 예시에 순서가 없으면 비워 둔다. 장르는 이름으로 적는다.
        opened_in_order=tuple(
            tuple(key_of[name] for name in names) for names in case_input.get("openedInOrder", [])
        ),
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


async def call(app: FastAPI, settings: Settings, version: str, counts: Counts, verdict: Verdict) -> dict:
    started = time.monotonic()
    try:
        output, execution = await generate_json(
            app,
            settings,
            prompt_text(version),
            user_input(version, counts),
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


def answer_key(result: dict) -> str:
    """같은 답인지 비교하는 값. 판단을 마쳤으면 행동과 고른 이름, 아니면 reasonCode다."""
    if result["reasonCode"] != "JUDGED":
        return result["reasonCode"]
    return f"{result['output']['action']}:{result['pickName']}"


def score_open(result: dict, accept: list[str]) -> dict:
    """tableOpen 한 번의 채점. 받아들일 수 있는 답(accept) 가운데 하나면 맞다."""
    return {"accepted": answer_key(result) in accept}


def score_clear(result: dict, expected: dict) -> dict:
    """tableClear 한 번의 채점. 정답은 행동과 고른 이름이 같은 것이다."""
    judged = result["reasonCode"] == "JUDGED"
    return {
        "correct": judged
        and result["output"]["action"] == expected["action"]
        and result["pickName"] == expected.get("pick"),
        "situationCorrect": judged and result["output"]["situation"] == expected["situation"],
    }


async def run_cases(
    app: FastAPI,
    settings: Settings,
    cases: dict,
    version: str,
    repeat: int,
    pause: float,
    dry_run: bool,
    call_llm_for_all: bool = False,
) -> list[dict]:
    rows: list[dict] = []
    for group in ("tableClear", "tableOpen"):
        for case in cases[group]:
            counts = build_counts(case["input"])
            verdict = decide(counts)
            row: dict = {
                "id": case["id"],
                "group": group,
                "note": case["note"],
                "table": {
                    "determined": verdict.determined,
                    "situation": verdict.situation,
                    "action": verdict.action,
                },
                "decidedBy": "TABLE" if verdict.answers_alone else "LLM",
            }
            if group == "tableClear":
                row["expected"] = case["expected"]
                if not table_matches(counts, verdict, case["expected"]):
                    row["tableMismatch"] = True
            else:
                row["guide"] = case.get("guide")
                row["accept"] = case["accept"]
            if not dry_run and (call_llm_for_all or not verdict.answers_alone):
                runs = []
                for _ in range(repeat):
                    result = await call(app, settings, version, counts, verdict)
                    if group == "tableClear":
                        result.update(score_clear(result, case["expected"]))
                    else:
                        result.update(score_open(result, case["accept"]))
                    runs.append(result)
                    await asyncio.sleep(pause)
                row["runs"] = runs
                row["consistent"] = len({answer_key(r) for r in runs}) == 1
                if group == "tableClear":
                    row["correctRuns"] = sum(r["correct"] for r in runs)
                else:
                    row["acceptedRuns"] = sum(r["accepted"] for r in runs)
            rows.append(row)
    return rows


def _percentile(values: list[int], ratio: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * ratio))]


def summarize(rows: list[dict]) -> dict:
    """버전끼리 비교할 숫자. 항목은 바꾸지 않는다(바꾸면 이전 실행과 비교할 수 없다)."""
    clear = [row for row in rows if row["group"] == "tableClear"]
    summary: dict = {
        "cases": {"tableClear": len(clear), "tableOpen": len(rows) - len(clear)},
        "tableMismatch": sum(1 for row in clear if row.get("tableMismatch")),
        "decidedByTable": sum(1 for row in rows if row.get("decidedBy") == "TABLE"),
    }
    called = [row for row in rows if "runs" in row]
    if not called:
        return summary
    calls = [run for row in called for run in row["runs"]]
    clear_called = [row for row in clear if "runs" in row]
    clear_calls = [run for row in clear_called for run in row["runs"]]
    executions = [run["execution"] for run in calls if run.get("execution")]
    latencies = [e["latencyMs"] for e in executions if "latencyMs" in e]
    reasons: dict[str, int] = {}
    for run in calls:
        reasons[run["reasonCode"]] = reasons.get(run["reasonCode"], 0) + 1
    summary.update(
        {
            "calledCases": len(called),
            "calls": len(calls),
            "judged": reasons.get("JUDGED", 0),
            "reasonCodes": dict(sorted(reasons.items())),
            "consistentCases": sum(1 for row in called if row["consistent"]),
            "latencyMs": {
                "median": _percentile(latencies, 0.5),
                "p90": _percentile(latencies, 0.9),
                "max": max(latencies) if latencies else None,
            },
            "attemptsTotal": sum(e.get("attempts", 0) for e in executions),
            "inputTokens": sum(e.get("inputTokens", 0) for e in executions),
            "outputTokens": sum(e.get("outputTokens", 0) for e in executions),
        }
    )
    open_called = [row for row in called if row["group"] == "tableOpen"]
    if open_called:
        summary.update(
            {
                "openAccepted": sum(row["acceptedRuns"] for row in open_called),
                "openCalls": sum(len(row["runs"]) for row in open_called),
                "openCasesAlwaysAccepted": sum(
                    1 for row in open_called if row["acceptedRuns"] == len(row["runs"])
                ),
            }
        )
    if clear_calls:
        summary.update(
            {
                "clearCorrect": sum(run["correct"] for run in clear_calls),
                "clearCalls": len(clear_calls),
                "clearCasesAlwaysCorrect": sum(
                    1 for row in clear_called if row["correctRuns"] == len(row["runs"])
                ),
                "clearSituationCorrect": sum(run["situationCorrect"] for run in clear_calls),
            }
        )
    return summary


def git_state() -> dict:
    """결과를 만든 코드의 커밋. 커밋하지 않은 변경이 있으면 dirty다."""
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}
    return {"commit": commit, "dirty": bool(dirty)}


def print_summary(meta: dict, summary: dict, rows: list[dict]) -> None:
    cases = summary["cases"]
    print(f"예시: 표가 답하는 경우 {cases['tableClear']}개, 표가 정하지 않은 경우 {cases['tableOpen']}개")
    print(f"표 판정이 정답과 다른 예시: {summary['tableMismatch']}개")
    print(f"표만으로 답이 정해져 LLM을 부르지 않는 예시: {summary['decidedByTable']}개")
    if "calls" not in summary:
        return
    print(
        f"프롬프트 {meta['promptVersion']}, 모델 {meta['model']}, "
        f"LLM을 부른 예시 {summary['calledCases']}개 × {meta['repeat']}번"
    )
    if "clearCalls" in summary:
        print(f"표가 답하는 경우의 정답: {summary['clearCorrect']}/{summary['clearCalls']}회")
        print(f"  모든 반복에서 맞힌 예시: {summary['clearCasesAlwaysCorrect']}/{cases['tableClear']}개")
        print(f"  상황 번호까지 같은 것: {summary['clearSituationCorrect']}/{summary['clearCalls']}회")
    if "openCalls" in summary:
        print(
            f"표가 정하지 않은 경우, 받아들일 답 안에 든 것: {summary['openAccepted']}/{summary['openCalls']}회"
        )
        print(
            f"  모든 반복에서 받아들일 답이었던 예시: {summary['openCasesAlwaysAccepted']}/{cases['tableOpen']}개"
        )
    print(f"형식 검사를 통과한 호출: {summary['judged']}/{summary['calls']}회")
    for reason, total in summary["reasonCodes"].items():
        print(f"  reasonCode {reason}: {total}회")
    print(f"반복해도 답이 같은 예시: {summary['consistentCases']}/{summary['calledCases']}개")
    latency = summary["latencyMs"]
    print(f"지연(ms): 가운데값 {latency['median']}, 90% {latency['p90']}, 최대 {latency['max']}")
    print(f"토큰: 입력 {summary['inputTokens']}, 출력 {summary['outputTokens']}")
    for row in rows:
        if "runs" not in row:
            continue
        answers = [answer_key(run) for run in row["runs"]]
        if row["group"] == "tableClear" and row["correctRuns"] < len(row["runs"]):
            print(f"  틀림 {row['id']} {row['note']}: {answers}")
        if row["group"] == "tableOpen" and row["acceptedRuns"] < len(row["runs"]):
            print(f"  받아들일 답 밖 {row['id']} {row['note']}: {answers} (받아들일 답 {row['accept']})")


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Gemini를 부르지 않는다")
    parser.add_argument("--prompt-version", default=PROMPT_VERSION, help="평가할 프롬프트 버전 이름")
    parser.add_argument("--repeat", type=int, default=DEFAULT_REPEAT, help="예시마다 부르는 횟수")
    parser.add_argument("--run-name", help="결과 파일 이름. 기본은 시각과 버전")
    parser.add_argument(
        "--pause", type=float, default=1.0, help="호출 사이에 쉬는 시간(초). 분당 한도를 함께 쓴다"
    )
    parser.add_argument(
        "--call-llm-for-all",
        action="store_true",
        help="표가 답하는 예시에도 LLM을 부른다(서비스와 다르다. v04-base와 같은 방식)",
    )
    args = parser.parse_args()
    if not 1 <= args.repeat <= 10:
        parser.error("--repeat는 1~10이다")
    try:
        prompt_hash = prompt_sha256(args.prompt_version)
    except ValueError as exc:
        parser.error(str(exc))
    started_at = datetime.now()
    run_name = args.run_name or f"{started_at:%Y%m%d-%H%M%S}_{args.prompt_version}"
    if not RUN_NAME.fullmatch(run_name):
        parser.error("--run-name은 영문, 숫자, 점, 밑줄, 붙임표만 쓴다")
    path = RESULTS_DIR / f"{run_name}.json"
    if not args.dry_run and path.exists():
        parser.error(f"같은 이름의 결과가 있다: {path.name}")

    settings = Settings()
    rows = await run_cases(
        FastAPI(),
        settings,
        load_cases(),
        args.prompt_version,
        args.repeat,
        args.pause,
        args.dry_run,
        args.call_llm_for_all,
    )
    meta = {
        "runName": run_name,
        "startedAt": started_at.isoformat(timespec="seconds"),
        "promptVersion": args.prompt_version,
        "promptSha256": prompt_hash,
        "casesSha256": cases_sha256(),
        "model": settings.generation_model,
        "repeat": args.repeat,
        "judgeTimeoutSeconds": settings.judge_timeout_seconds,
        "maxAttempts": settings.max_attempts,
        "callLlmForAll": args.call_llm_for_all,
        **git_state(),
    }
    summary = summarize(rows)
    print_summary(meta, summary, rows)
    if not args.dry_run:
        RESULTS_DIR.mkdir(exist_ok=True)
        path.write_text(
            json.dumps({"meta": meta, "summary": summary, "rows": rows}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
        print(f"결과 파일: {path}")
    return 1 if summary["tableMismatch"] else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
