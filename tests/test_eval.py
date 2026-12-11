"""평가 도구(eval/)와 프롬프트 버전 선택의 시험. Gemini는 가짜 응답을 쓴다."""

import asyncio
import json
import re

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from app.prompt import PROMPT_VERSION, available_versions, prompt_path, prompt_sha256, prompt_text
from eval.compare import compare
from eval.run import answer_key, load_cases, run_cases, summarize
from tests.conftest import METRICS_TOKEN


def test_service_version_file_exists_and_is_listed():
    assert PROMPT_VERSION in available_versions()
    assert prompt_text(PROMPT_VERSION)
    assert re.fullmatch(r"[0-9a-f]{64}", prompt_sha256(PROMPT_VERSION))


@pytest.mark.parametrize("name", ["../config", "dwell-act-v0.4/../x", "other-v1", "dwell-act-v99.9"])
def test_prompt_path_rejects_bad_or_missing_versions(name):
    with pytest.raises(ValueError):
        prompt_path(name)


def fake_gemini(replies: list[dict]) -> tuple[FastAPI, list[int]]:
    """부를 때마다 replies를 차례로 돌려주는 가짜 Gemini. 끝나면 처음으로 돌아간다."""
    calls: list[int] = []

    def reply(request: httpx.Request) -> httpx.Response:
        text = json.dumps(replies[len(calls) % len(replies)])
        calls.append(1)
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 600, "candidatesTokenCount": 20},
            },
        )

    app = FastAPI()
    app.state.genai_transport = httpx.MockTransport(reply)
    return app, calls


def run(app: FastAPI, repeat: int, call_llm_for_all: bool = False) -> list[dict]:
    settings = Settings(_env_file=None, gemini_api_key="test-gemini-key", retry_base_delay=0.01)
    return asyncio.run(
        run_cases(app, settings, load_cases(), PROMPT_VERSION, repeat, 0, False, call_llm_for_all)
    )


def test_run_calls_llm_only_where_the_table_does_not_answer():
    app, calls = fake_gemini([{"situation": 5, "action": "NONE", "pick": None}])
    rows = run(app, repeat=2)
    cases = load_cases()
    # 표가 답하는 예시는 모두 표만으로 답이 정해진다. LLM은 나머지에만 부른다.
    assert all(
        row["decidedBy"] == "TABLE" and "runs" not in row for row in rows if row["group"] == "tableClear"
    )
    called = [row for row in rows if "runs" in row]
    assert called and all(row["decidedBy"] == "LLM" for row in called)
    assert len(calls) == len(called) * 2
    summary = summarize(rows)
    assert summary["decidedByTable"] == len(rows) - len(called) >= len(cases["tableClear"])
    assert summary["calledCases"] == len(called)
    assert "clearCalls" not in summary


def test_run_can_call_llm_for_every_case_like_v04_base():
    app, calls = fake_gemini([{"situation": 5, "action": "NONE", "pick": None}])
    rows = run(app, repeat=2, call_llm_for_all=True)
    cases = load_cases()
    total = len(cases["tableClear"]) + len(cases["tableOpen"])
    assert len(calls) == total * 2
    summary = summarize(rows)
    assert summary["calls"] == total * 2
    assert summary["consistentCases"] == total
    # 늘 NONE이라고 답하면, 정답이 NONE인 예시만 맞는다.
    none_cases = sum(1 for case in cases["tableClear"] if case["expected"]["action"] == "NONE")
    assert summary["clearCorrect"] == none_cases * 2
    assert summary["clearCasesAlwaysCorrect"] == none_cases
    # 표가 RECOMMEND라고 답하는 예시에서 NONE은 형식 검사에서 버려진다.
    recommend_by_table = sum(
        1 for row in rows if row["table"]["determined"] and row["table"]["action"] == "RECOMMEND"
    )
    assert summary["reasonCodes"]["INVALID_OUTPUT"] == recommend_by_table * 2
    assert summary["inputTokens"] == 600 * total * 2
    assert summary["latencyMs"]["max"] is not None


def test_run_marks_cases_whose_answer_changes_between_repeats():
    app, _ = fake_gemini(
        [{"situation": 5, "action": "NONE", "pick": None}, {"situation": 9, "action": "NONE", "pick": None}]
    )
    rows = run(app, repeat=2, call_llm_for_all=True)
    # 두 번째 답은 상황 번호가 틀려 늘 버려진다(INVALID_OUTPUT). 첫 번째 답(NONE)이 받아들여지는 예시는
    # 반복마다 답이 달라지고, 표가 RECOMMEND라서 첫 번째 답도 버려지는 예시는 두 번 다 INVALID_OUTPUT이다.
    for row in rows:
        table_says_recommend = row["table"]["determined"] and row["table"]["action"] == "RECOMMEND"
        assert row["consistent"] == table_says_recommend, row["id"]
    assert summarize(rows)["consistentCases"] == sum(1 for row in rows if row["consistent"]) > 0


def test_dry_run_does_not_call_gemini():
    app, calls = fake_gemini([{"situation": 5, "action": "NONE", "pick": None}])
    settings = Settings(_env_file=None, gemini_api_key="test-gemini-key")
    rows = asyncio.run(run_cases(app, settings, load_cases(), PROMPT_VERSION, 3, 0, dry_run=True))
    assert calls == []
    assert summarize(rows)["tableMismatch"] == 0
    assert "calls" not in summarize(rows)


def judged(action: str, pick: str | None, *, correct: bool) -> dict:
    return {
        "reasonCode": "JUDGED",
        "output": {"situation": 1, "action": action, "pick": pick},
        "pickName": pick,
        "correct": correct,
    }


def result(clear_runs: list[dict], open_runs: list[dict]) -> dict:
    rows = [
        {"id": "C01", "group": "tableClear", "note": "가", "runs": clear_runs},
        {"id": "O01", "group": "tableOpen", "note": "나", "runs": open_runs},
    ]
    rows[0]["correctRuns"] = sum(r["correct"] for r in clear_runs)
    return {"summary": {"clearCorrect": rows[0]["correctRuns"], "latencyMs": {"median": 900}}, "rows": rows}


def test_compare_lists_better_worse_and_changed_open_answers():
    before = result(
        [judged("NONE", None, correct=False), judged("NONE", None, correct=False)],
        [judged("NONE", None, correct=False)],
    )
    after = result(
        [judged("RECOMMEND", "김가람", correct=True), judged("NONE", None, correct=False)],
        [judged("RECOMMEND", "이도윤", correct=False)],
    )
    diff = compare(before, after)
    assert [item["id"] for item in diff["better"]] == ["C01"]
    assert diff["worse"] == []
    assert diff["openChanged"][0]["after"] == ["RECOMMEND:이도윤"]
    metrics = {m["label"]: m for m in diff["metrics"]}
    clear = metrics["표가 답하는 경우의 정답(회)"]
    assert (clear["before"], clear["after"]) == (0, 1)
    assert metrics["지연 가운데값(ms)"]["before"] == 900
    assert compare(after, before)["worse"][0]["id"] == "C01"


def test_every_open_case_has_accepted_answers():
    for case in load_cases()["tableOpen"]:
        assert case["accept"], case["id"]
        assert all(a == "NONE:None" or a.startswith("RECOMMEND:") for a in case["accept"]), case["id"]


def test_open_cases_are_scored_by_accepted_answers():
    # 늘 NONE이라고 답하면, 받아들일 답에 NONE이 있는 예시만 맞는다.
    app, _ = fake_gemini([{"situation": 5, "action": "NONE", "pick": None}])
    rows = run(app, repeat=2)
    open_rows = [row for row in rows if row["group"] == "tableOpen"]
    for row in open_rows:
        assert row["acceptedRuns"] == (2 if "NONE:None" in row["accept"] else 0), row["id"]
    summary = summarize(rows)
    none_ok = sum(1 for row in open_rows if "NONE:None" in row["accept"])
    assert summary["openAccepted"] == none_ok * 2
    assert summary["openCalls"] == len(open_rows) * 2
    assert summary["openCasesAlwaysAccepted"] == none_ok


def test_compare_ranks_open_cases_when_both_runs_are_scored():
    before = result([judged("NONE", None, correct=False)], [judged("RECOMMEND", "김가람", correct=False)])
    after = result([judged("NONE", None, correct=False)], [judged("NONE", None, correct=False)])
    before["rows"][1]["acceptedRuns"], after["rows"][1]["acceptedRuns"] = 0, 1
    diff = compare(before, after)
    assert [item["id"] for item in diff["better"]] == ["O01"]
    assert diff["openChanged"] == []


def test_answer_key_uses_reason_code_when_not_judged():
    assert answer_key({"reasonCode": "LLM_FAILED"}) == "LLM_FAILED"


def test_every_metric_line_follows_its_type_line(client, harness):
    client.get("/healthz")
    response = client.get("/internal/v1/metrics", headers={"Authorization": f"Bearer {METRICS_TOKEN}"})
    typed: set[str] = set()
    current = None
    for line in response.text.splitlines():
        if line.startswith("# TYPE "):
            current = line.split()[2]
            assert current not in typed, f"TYPE 줄이 두 번 나온다: {current}"
            typed.add(current)
            continue
        name = line.split("{")[0].split()[0]
        assert name == current, f"{name}이 자기 TYPE 줄 아래에 있지 않다"
