"""두 평가 실행(eval/run.py의 결과 파일)을 나란히 비교한다. 로컬·평가 전용이다.

    python -m eval.compare <이전 실행 이름> <새 실행 이름>

실행 이름 대신 결과 파일의 경로를 줘도 된다. 예시 파일(cases.json)이 다른 두 실행은 같은 시험이 아니므로
비교하지 않는다(--allow-different-cases로만 넘긴다).
"""

import argparse
import json
from pathlib import Path

from eval.run import RESULTS_DIR, answer_key

# 버전끼리 비교할 숫자. (이름, summary의 위치, 클수록 좋은가)
METRICS = (
    ("LLM을 부른 예시(개)", ("calledCases",), False),
    ("표가 답하는 경우의 정답(회)", ("clearCorrect",), True),
    ("모든 반복에서 맞힌 예시(개)", ("clearCasesAlwaysCorrect",), True),
    ("상황 번호까지 같은 것(회)", ("clearSituationCorrect",), True),
    ("표가 정하지 않은 경우, 받아들일 답(회)", ("openAccepted",), True),
    ("모든 반복에서 받아들일 답인 예시(개)", ("openCasesAlwaysAccepted",), True),
    ("형식 검사를 통과한 호출(회)", ("judged",), True),
    ("반복해도 답이 같은 예시(개)", ("consistentCases",), True),
    ("지연 가운데값(ms)", ("latencyMs", "median"), False),
    ("지연 90%(ms)", ("latencyMs", "p90"), False),
    ("지연 최대(ms)", ("latencyMs", "max"), False),
    ("입력 토큰", ("inputTokens",), False),
    ("출력 토큰", ("outputTokens",), False),
)


def load_run(name_or_path: str) -> dict:
    path = Path(name_or_path)
    if not path.is_file():
        path = RESULTS_DIR / f"{name_or_path}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if not any("runs" in row for row in data["rows"]):
        raise ValueError(f"Gemini를 부르지 않은 실행이다: {path.name}")
    return data


def _pick(summary: dict, keys: tuple[str, ...]) -> int | None:
    value: object = summary
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, int) else None


def compare(before: dict, after: dict) -> dict:
    """숫자의 차이와, 예시마다 좋아지거나 나빠진 것을 돌려준다."""
    metrics = []
    for label, keys, higher_is_better in METRICS:
        a, b = _pick(before["summary"], keys), _pick(after["summary"], keys)
        metrics.append({"label": label, "before": a, "after": b, "higherIsBetter": higher_is_better})
    before_rows = {row["id"]: row for row in before["rows"]}
    better, worse, open_changed = [], [], []
    for row in after["rows"]:
        old = before_rows.get(row["id"])
        # 한쪽에서만 LLM을 부른 예시는 비교하지 않는다(표가 답해서 부르지 않은 경우).
        if old is None or "runs" not in old or "runs" not in row:
            continue
        score = "correctRuns" if row["group"] == "tableClear" else "acceptedRuns"
        if score in old and score in row:
            a_rate = old[score] / len(old["runs"])
            b_rate = row[score] / len(row["runs"])
            item = {
                "id": row["id"],
                "note": row["note"],
                "before": [answer_key(r) for r in old["runs"]],
                "after": [answer_key(r) for r in row["runs"]],
            }
            if b_rate > a_rate:
                better.append(item)
            elif b_rate < a_rate:
                worse.append(item)
        else:  # 받아들일 답을 정하기 전의 결과다. 답이 바뀌었는지만 본다
            a_answers = [answer_key(r) for r in old["runs"]]
            b_answers = [answer_key(r) for r in row["runs"]]
            if a_answers != b_answers:
                open_changed.append(
                    {"id": row["id"], "note": row["note"], "before": a_answers, "after": b_answers}
                )
    return {"metrics": metrics, "better": better, "worse": worse, "openChanged": open_changed}


def _cell(value: int | None) -> str:
    return "-" if value is None else str(value)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("before", help="이전 실행 이름 또는 결과 파일")
    parser.add_argument("after", help="새 실행 이름 또는 결과 파일")
    parser.add_argument("--allow-different-cases", action="store_true", help="예시 파일이 달라도 비교한다")
    args = parser.parse_args()
    before, after = load_run(args.before), load_run(args.after)
    a_meta, b_meta = before["meta"], after["meta"]
    if a_meta["casesSha256"] != b_meta["casesSha256"] and not args.allow_different_cases:
        parser.error("두 실행의 예시 파일이 다르다. 같은 시험이 아니다")
    for meta in (a_meta, b_meta):
        flag = " (커밋하지 않은 변경 있음)" if meta.get("dirty") else ""
        print(
            f"{meta['runName']}: {meta['promptVersion']}, 모델 {meta['model']}, {meta['repeat']}번, "
            f"커밋 {str(meta.get('commit'))[:7]}{flag}"
        )
    if a_meta["model"] != b_meta["model"]:
        print("주의: 두 실행의 모델이 다르다. 프롬프트만의 차이로 읽으면 안 된다")
    if a_meta.get("callLlmForAll", True) != b_meta.get("callLlmForAll", True):
        print("주의: 한쪽은 표가 답하는 예시에도 LLM을 불렀다. 호출 수로 센 숫자는 바로 비교할 수 없다")
    if a_meta["repeat"] != b_meta["repeat"]:
        print("주의: 반복 횟수가 다르다. 횟수로 센 숫자는 바로 비교할 수 없다")
    result = compare(before, after)
    print()
    print(f"| 항목 | {a_meta['promptVersion']} | {b_meta['promptVersion']} |")
    print("|---|---|---|")
    for metric in result["metrics"]:
        print(f"| {metric['label']} | {_cell(metric['before'])} | {_cell(metric['after'])} |")
    for title, items in (("좋아진 예시", result["better"]), ("나빠진 예시", result["worse"])):
        print(f"\n{title}: {len(items)}개")
        for item in items:
            print(f"  {item['id']} {item['note']}: {item['before']} → {item['after']}")
    print(f"\n표가 정하지 않은 경우에서 답이 바뀐 예시: {len(result['openChanged'])}개 (사람이 본다)")
    for item in result["openChanged"]:
        print(f"  {item['id']} {item['note']}: {item['before']} → {item['after']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
