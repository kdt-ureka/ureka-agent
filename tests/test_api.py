import copy
from datetime import date

import httpx
import pytest

from app import mock
from app.limits import DailyCallLimit
from app.main import app
from app.prompt import PROMPT_VERSION
from tests.conftest import HEADERS, METRICS_TOKEN, content_id, opened

URL = "/internal/v1/dwell-judgments"
EMPTY = {"openedContents": [], "clickedPeople": [], "searchCount": 0}
THRILLERS = {"openedContents": [opened(1), opened(2), opened(3)], "clickedPeople": [], "searchCount": 1}
PERSON = {
    "openedContents": [opened(1, "PERSON", "123")],
    "clickedPeople": [{"personId": "123", "count": 2}],
    "searchCount": 1,
}


# 표가 정하지 않는 요청: 같은 인물을 2번 눌렀지만 검색만 4번 했다(①과 ⑥). Gemini를 부른다.
OPEN = {"openedContents": [], "clickedPeople": [{"personId": "123", "count": 2}], "searchCount": 4}
# 조건에 맞는 인물이 둘이고 관심의 세기가 같다. 표가 더 최근에 누른 인물(앞)을 고르므로 Gemini를 부르지 않는다.
TWO_PEOPLE = {
    "openedContents": [],
    "clickedPeople": [{"personId": "123", "count": 2}, {"personId": "456", "count": 2}],
    "searchCount": 0,
}
# 1위 장르가 둘이다. 표의 동률 규칙이 최근에 연 장르로 정하므로 Gemini를 부르지 않는다.
TIE = {"openedContents": [opened(n) for n in (1, 2, 3, 4)], "clickedPeople": [], "searchCount": 1}


def thrillers(harness) -> None:
    harness.genres = {content_id(n): ["스릴러", "드라마"] for n in (1, 2, 3)}


def open_case(harness) -> None:
    harness.people = {"123": ("김가람", True)}


def two_people(harness) -> None:
    harness.people = {"123": ("김가람", True), "456": ("이도윤", True)}


def tie(harness) -> None:
    harness.genres = {content_id(n): ["액션", "드라마"] for n in (1, 2)} | {
        content_id(n): ["코미디"] for n in (3, 4)
    }


# ---- 공통 엔드포인트


def test_health_ready_bootstrap(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json() == {"status": "ok"}
    assert client.get("/internal/bootstrap").json() == {
        "service": "ureka-agent",
        "status": "local-implementation",
        "businessFeatures": "must-local",
    }


def test_ready_without_key_and_with_switch_off(client, configure):
    configure(agent_enabled=False, mock_mode=False, gemini_api_key="", internal_service_token="")
    assert client.get("/readyz").status_code == 200
    assert client.get("/healthz").status_code == 200


def test_metrics_needs_bearer_token(client, harness, configure):
    assert client.get("/internal/v1/metrics").status_code == 401
    assert client.get("/internal/v1/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/internal/v1/metrics", headers={"Authorization": METRICS_TOKEN}).status_code == 401
    thrillers(harness)
    open_case(harness)
    client.post(URL, json=THRILLERS, headers=HEADERS)  # 표가 답한다. Gemini를 부르지 않는다
    client.post(URL, json=OPEN, headers=HEADERS)  # Gemini를 한 번 부른다
    response = client.get("/internal/v1/metrics", headers={"Authorization": f"Bearer {METRICS_TOKEN}"})
    assert response.status_code == 200
    assert 'agent_judgments_total{action="RECOMMEND",reason="JUDGED",keyword="GENRE"} 1' in response.text
    assert "agent_gemini_daily_calls_used 1" in response.text
    assert "agent_gemini_input_tokens_total 640" in response.text
    assert "스릴러" not in response.text
    configure(agent_metrics_token="")
    assert client.get("/internal/v1/metrics", headers={"Authorization": "Bearer "}).status_code == 401


def test_api_docs_are_hidden_by_default(client, configure):
    assert client.get("/openapi.json").status_code == 404
    configure(api_docs_enabled=True)
    assert client.get("/openapi.json").status_code == 200


def test_request_id_is_echoed(client):
    assert client.get("/healthz", headers={"X-Request-Id": "abc-1"}).headers["X-Request-Id"] == "abc-1"
    assert client.get("/healthz", headers={"X-Request-Id": "bad id!"}).headers["X-Request-Id"] != "bad id!"


# ---- 인증


def test_internal_token_is_required(client, harness, configure):
    for headers in ({}, {"X-Internal-Token": "wrong"}, {"X-Internal-Token": ""}):
        response = client.post(URL, json=EMPTY, headers=headers)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "AUTH_UNAUTHORIZED"
    # 인증 실패가 형식 오류보다 먼저다.
    assert client.post(URL, content=b"not json").status_code == 401
    # 토큰이 설정되지 않은 서버는 어떤 값도 받지 않는다.
    configure(internal_service_token="")
    assert client.post(URL, json=EMPTY, headers={"X-Internal-Token": ""}).status_code == 401
    assert not harness.gemini_calls


# ---- 형식 검사


def bad(path: list, value: object, base: dict = PERSON) -> dict:
    body = copy.deepcopy(base)
    target = body
    for key in path[:-1]:
        target = target[key]
    if value is ...:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return body


@pytest.mark.parametrize(
    "body",
    [
        bad(["searchCount"], ...),
        bad(["openedContents"], ...),
        bad(["clickedPeople"], ...),
        bad(["searchCount"], -1),
        bad(["searchCount"], "3"),
        bad(["searchCount"], 1.5),
        bad(["searchCount"], True),
        bad(["openedContents"], None),
        bad(["openedContents", 0, "contentId"], "not-a-uuid"),
        bad(["openedContents", 0, "contentId"], 1),
        bad(["openedContents", 0, "source"], "HOME"),
        bad(["openedContents", 0, "personId"], None),  # PERSON인데 personId가 없다
        bad(["openedContents", 0, "personId"], 123),
        bad(["openedContents", 0, "personId"], "abc"),
        bad(["openedContents", 0, "personId"], "0"),
        bad(["openedContents", 0, "source"], "SEARCH"),  # SEARCH인데 personId가 있다
        bad(["openedContents"], [opened(1), opened(1)]),  # 같은 작품을 두 번
        bad(["openedContents"], [opened(n) for n in range(51)]),
        bad(["clickedPeople", 0, "count"], 0),
        bad(["clickedPeople", 0, "count"], "2"),
        bad(["clickedPeople", 0, "personId"], "-1"),
        bad(["clickedPeople"], [{"personId": "1", "count": 1}, {"personId": "1", "count": 2}]),
        bad(["clickedPeople"], [{"personId": str(n), "count": 1} for n in range(1, 22)]),
        [],
        "text",
    ],
)
def test_invalid_request_is_400(client, harness, body):
    response = client.post(URL, json=body, headers=HEADERS)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "COMMON_INVALID_INPUT"
    assert response.json()["meta"]["requestId"] == "test-request-1"
    assert not harness.content_calls and not harness.gemini_calls


def test_broken_json_is_400(client):
    assert client.post(URL, content=b"{", headers=HEADERS).status_code == 400
    assert client.post(URL, content=b" " * (64 * 1024 + 1), headers=HEADERS).status_code == 400


def test_limits_of_50_works_and_20_people_are_accepted(client, harness):
    body = {
        "openedContents": [opened(n) for n in range(50)],
        "clickedPeople": [{"personId": str(n), "count": 1} for n in range(1, 21)],
        "searchCount": 0,
        "futureField": "ignored",
    }
    assert client.post(URL, json=body, headers=HEADERS).status_code == 200
    # 최근 20편만 조회한다. 인물 20명은 한 번에 묻는다.
    paths = [call.url.path for call in harness.content_calls]
    assert len([p for p in paths if p.startswith("/api/content/v1/contents/")]) == 20
    assert paths.count("/internal/v1/people") == 1
    assert f"/api/content/v1/contents/{content_id(49)}" in paths
    assert f"/api/content/v1/contents/{content_id(29)}" not in paths


# ---- 중단 스위치와 모의 응답


def test_switch_off_returns_disabled_without_calls(client, harness, configure):
    configure(agent_enabled=False, mock_mode=False)
    response = client.post(URL, json=PERSON, headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == {
        "action": "NONE",
        "reasonCode": "DISABLED",
        "metadata": {"promptVersion": PROMPT_VERSION, "modelVersion": "gemini-3.1-flash-lite"},
    }
    assert not harness.content_calls and not harness.gemini_calls


def test_default_settings_are_disabled_and_mock(client, configure):
    settings = configure(agent_enabled=False, mock_mode=True)
    assert type(settings).model_fields["agent_enabled"].default is False
    assert type(settings).model_fields["mock_mode"].default is True
    assert type(settings).model_fields["judge_timeout_seconds"].default == 4.5
    assert client.post(URL, json=PERSON, headers=HEADERS).json()["reasonCode"] == "DISABLED"


def test_mock_mode_returns_fixed_answers(client, harness, configure):
    configure(mock_mode=True)
    person = client.post(URL, json=PERSON, headers=HEADERS).json()
    assert person == {
        "action": "RECOMMEND",
        "keyword": {"type": "PERSON", "name": mock.MOCK_PERSON_NAME, "personId": "123"},
        "reasonCode": "JUDGED",
        "metadata": {"promptVersion": PROMPT_VERSION, "modelVersion": "mock"},
    }
    genre = client.post(URL, json=THRILLERS, headers=HEADERS).json()
    assert genre["keyword"] == {"type": "GENRE", "name": "스릴러"}
    none = client.post(URL, json=EMPTY, headers=HEADERS).json()
    assert none["action"] == "NONE" and "keyword" not in none and none["reasonCode"] == "JUDGED"
    assert not harness.content_calls and not harness.gemini_calls


# ---- 실제 판단


def test_genre_recommendation_by_the_table_does_not_call_gemini(client, harness, configure):
    thrillers(harness)
    response = client.post(URL, json=THRILLERS, headers=HEADERS)
    assert response.status_code == 200
    body = response.json()
    assert body["action"] == "RECOMMEND"
    assert body["keyword"] == {"type": "GENRE", "name": "스릴러"}
    assert body["reasonCode"] == "JUDGED"
    assert body["metadata"]["promptVersion"] == PROMPT_VERSION
    assert body["metadata"]["modelVersion"] == "gemini-3.1-flash-lite"
    # 표가 답하면 Gemini를 부르지 않으므로 execution이 없고 하루 호출 상한도 쓰지 않는다.
    assert "execution" not in body["metadata"]
    assert not harness.gemini_calls
    assert app.state.call_limit.used == 0
    # 상한을 넘었어도 표가 답하는 판단은 표대로 돌려준다(2026-12-11 결정).
    configure(gemini_daily_call_limit=0)
    limited = client.post(URL, json=THRILLERS, headers=HEADERS).json()
    assert limited["keyword"]["name"] == "스릴러"
    assert limited["reasonCode"] == "JUDGED"
    assert "execution" not in limited["metadata"]


def test_genre_tie_is_decided_without_gemini(client, harness):
    tie(harness)
    body = client.post(URL, json=TIE, headers=HEADERS).json()
    assert body["keyword"] == {"type": "GENRE", "name": "코미디"}
    assert "execution" not in body["metadata"]
    assert not harness.gemini_calls


def test_gemini_gets_only_counted_values(client, harness):
    two_people(harness)
    harness.genres = {content_id(1): ["액션", "드라마"]}
    harness.gemini_replies = [(200, {"situation": 1, "action": "RECOMMEND", "pick": "P1"})]
    # 검색을 3번 했고 1편만 열었다(①과 ⑥). 표가 정하지 않으므로 Gemini를 부른다.
    request = TWO_PEOPLE | {"openedContents": [opened(1, "SEARCH")], "searchCount": 3}
    body = client.post(URL, json=request, headers=HEADERS).json()
    assert body["action"] == "RECOMMEND" and body["reasonCode"] == "JUDGED"
    execution = body["metadata"]["execution"]
    assert execution["attempts"] == 1 and execution["inputTokens"] == 640 and execution["outputTokens"] == 28
    assert isinstance(execution["latencyMs"], int)
    # LLM 입력에는 센 값만 있다. 드라마는 뺀다. 작품 ID는 넣지 않는다.
    assert harness.llm_input() == {
        "openedCount": 1,
        "searchCount": 3,
        "genres": [{"key": "G1", "name": "액션", "count": 1}],
        "people": [
            {"key": "P1", "name": "김가람", "clickCount": 2, "openedFromPersonPage": 0},
            {"key": "P2", "name": "이도윤", "clickCount": 2, "openedFromPersonPage": 0},
        ],
    }
    call = harness.gemini_calls[0]
    assert call["generationConfig"]["temperature"] == 0
    assert "관심의 세기" in call["systemInstruction"]["parts"][0]["text"]
    assert all(c.headers["X-Request-Id"] == "test-request-1" for c in harness.content_calls)


def test_person_recommendation_uses_the_name_from_content(client, harness):
    harness.genres = {content_id(1): ["범죄"]}
    harness.people = {"123": ("김가람", True)}
    harness.gemini_replies = [(200, {"situation": 1, "action": "RECOMMEND", "pick": "P1"})]
    body = client.post(URL, json=PERSON, headers=HEADERS).json()
    assert body["keyword"] == {"type": "PERSON", "name": "김가람", "personId": "123"}
    people_call = next(c for c in harness.content_calls if c.url.path == "/internal/v1/people")
    assert people_call.headers["X-Internal-Token"] == HEADERS["X-Internal-Token"]
    detail_call = next(c for c in harness.content_calls if c.url.path != "/internal/v1/people")
    assert "X-Internal-Token" not in detail_call.headers


def test_clicked_person_without_opened_works_can_be_the_keyword(client, harness):
    harness.people = {"7": ("이도윤", True)}
    harness.gemini_replies = [(200, {"situation": 1, "action": "RECOMMEND", "pick": "P1"})]
    body = {"openedContents": [], "clickedPeople": [{"personId": "7", "count": 2}], "searchCount": 0}
    assert client.post(URL, json=body, headers=HEADERS).json()["keyword"]["name"] == "이도윤"


def test_ineligible_and_unknown_people_are_not_candidates(client, harness):
    harness.people = {"1": ("제작자", False)}
    body = {
        "openedContents": [],
        "clickedPeople": [{"personId": "1", "count": 3}, {"personId": "2", "count": 3}],
        "searchCount": 0,
    }
    harness.gemini_replies = [(200, {"situation": 1, "action": "RECOMMEND", "pick": "P1"})]
    response = client.post(URL, json=body, headers=HEADERS).json()
    assert harness.llm_input()["people"] == []
    assert response["action"] == "NONE" and response["reasonCode"] == "INVALID_OUTPUT"


def test_judged_none_omits_keyword(client, harness):
    body = client.post(URL, json=EMPTY, headers=HEADERS).json()
    assert body["action"] == "NONE" and body["reasonCode"] == "JUDGED"
    assert "keyword" not in body
    assert "execution" not in body["metadata"]  # 표(⑤)가 답했다
    assert not harness.content_calls and not harness.gemini_calls


def test_missing_work_is_skipped(client, harness):
    # 1·2번은 액션, 3번은 404, 4번은 코미디. 3번을 건너뛰면 3편 가운데 액션이 2편이라 표(②)가 답한다.
    harness.genres = {content_id(n): ["액션"] for n in (1, 2)} | {content_id(4): ["코미디"]}
    body = client.post(URL, json=TIE, headers=HEADERS).json()
    assert body["keyword"] == {"type": "GENRE", "name": "액션"}


# ---- 실패별 reasonCode


def assert_none(response: httpx.Response, reason: str, execution: bool) -> dict:
    assert response.status_code == 200
    body = response.json()
    assert body["action"] == "NONE" and body["reasonCode"] == reason and "keyword" not in body
    assert ("execution" in body["metadata"]) is execution
    assert body["metadata"]["promptVersion"] == PROMPT_VERSION
    return body


@pytest.mark.parametrize("status", [500, 503, 401])
def test_content_detail_failure(client, harness, status):
    harness.content_status = status
    assert_none(client.post(URL, json=THRILLERS, headers=HEADERS), "CONTENT_FAILED", False)
    assert not harness.gemini_calls


def test_content_people_failure(client, harness):
    harness.people_status = 404  # INT-CONTENT-006이 아직 배포되지 않은 content
    assert_none(client.post(URL, json=PERSON, headers=HEADERS), "CONTENT_FAILED", False)


def test_content_detail_without_the_content_wrapper_fails(client, harness):
    # API-CONTENT-002는 data.content 안에 작품을 담는다. 다른 자리의 값은 읽지 않는다.
    flat = {"data": {"contentId": content_id(1), "genreNames": ["스릴러"]}, "meta": {}}
    app.state.content_transport = httpx.MockTransport(lambda request: httpx.Response(200, json=flat))
    assert_none(client.post(URL, json=THRILLERS, headers=HEADERS), "CONTENT_FAILED", False)


def test_content_broken_body_and_timeout(client, harness):
    app.state.content_transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"data": {}}))
    assert_none(client.post(URL, json=THRILLERS, headers=HEADERS), "CONTENT_FAILED", False)

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    app.state.content_transport = httpx.MockTransport(timeout)
    assert_none(client.post(URL, json=THRILLERS, headers=HEADERS), "CONTENT_FAILED", False)


def test_gemini_429_is_retried_then_rate_limited(client, harness):
    open_case(harness)
    harness.gemini_replies = [(429, None)]
    body = assert_none(client.post(URL, json=OPEN, headers=HEADERS), "LLM_RATE_LIMITED", True)
    assert body["metadata"]["execution"]["attempts"] == 3
    assert "inputTokens" not in body["metadata"]["execution"]
    assert len(harness.gemini_calls) == 3 and len(harness.sleeps) == 2


def test_retry_after_is_not_shortened(client, harness):
    open_case(harness)
    harness.gemini_error_headers = {"Retry-After": "2"}
    harness.gemini_replies = [(429, None), (200, {"situation": 5, "action": "NONE", "pick": None})]
    body = client.post(URL, json=OPEN, headers=HEADERS).json()
    assert body["reasonCode"] == "JUDGED" and harness.sleeps == [2.0]


def test_retry_after_longer_than_the_deadline_is_not_retried(client, harness):
    open_case(harness)
    harness.gemini_error_headers = {"Retry-After": "30"}
    harness.gemini_replies = [(429, None)]
    body = assert_none(client.post(URL, json=OPEN, headers=HEADERS), "LLM_RATE_LIMITED", True)
    assert body["metadata"]["execution"]["attempts"] == 1
    assert len(harness.gemini_calls) == 1 and harness.sleeps == []


def test_gemini_recovers_after_a_retry(client, harness):
    open_case(harness)
    harness.gemini_replies = [(503, None), (200, {"situation": 5, "action": "NONE", "pick": None})]
    body = client.post(URL, json=OPEN, headers=HEADERS).json()
    assert body["reasonCode"] == "JUDGED" and body["metadata"]["execution"]["attempts"] == 2


def test_gemini_5xx_and_auth_errors_are_llm_failed(client, harness):
    open_case(harness)
    harness.gemini_replies = [(500, None)]
    assert_none(client.post(URL, json=OPEN, headers=HEADERS), "LLM_FAILED", True)
    assert len(harness.gemini_calls) == 3
    harness.gemini_calls.clear()
    harness.gemini_replies = [(403, None)]
    body = assert_none(client.post(URL, json=OPEN, headers=HEADERS), "LLM_FAILED", True)
    assert body["metadata"]["execution"]["attempts"] == 1


def test_gemini_timeout_and_deadline(client, harness, configure):
    open_case(harness)

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    app.state.genai_transport = httpx.MockTransport(timeout)
    assert_none(client.post(URL, json=OPEN, headers=HEADERS), "LLM_FAILED", True)
    # 내부 마감이 재시도 대기보다 짧으면 다시 부르지 않는다.
    configure(judge_timeout_seconds=0.2, retry_base_delay=1.0)
    app.state.genai_transport = httpx.MockTransport(harness.gemini)
    harness.gemini_replies = [(503, None)]
    body = assert_none(client.post(URL, json=OPEN, headers=HEADERS), "LLM_FAILED", True)
    assert body["metadata"]["execution"]["attempts"] == 1


def test_missing_gemini_key_is_llm_failed_without_execution(client, harness, configure):
    open_case(harness)
    configure(gemini_api_key="")
    assert_none(client.post(URL, json=OPEN, headers=HEADERS), "LLM_FAILED", False)


def test_gemini_envelope_problems_are_llm_failed(client, harness):
    open_case(harness)
    harness.gemini_replies = [(200, {"candidates": []})]
    assert_none(client.post(URL, json=OPEN, headers=HEADERS), "LLM_FAILED", True)
    harness.gemini_replies = [
        (200, {"candidates": [{"finishReason": "SAFETY", "content": {"parts": [{"text": "{}"}]}}]})
    ]
    assert_none(client.post(URL, json=OPEN, headers=HEADERS), "LLM_FAILED", True)


@pytest.mark.parametrize(
    "reply",
    [
        "not json",
        "[1]",
        {"action": "NONE"},
        {"situation": 9, "action": "NONE", "pick": None},
        {"situation": 5, "action": "RECOMMEND", "pick": "G1"},  # 후보에 없는 번호
        {"situation": 5, "action": "NONE", "pick": "G1"},
    ],
)
def test_invalid_output(client, harness, reply):
    open_case(harness)
    harness.gemini_replies = [(200, reply)]
    body = assert_none(client.post(URL, json=OPEN, headers=HEADERS), "INVALID_OUTPUT", True)
    assert body["metadata"]["execution"]["attempts"] == 1  # 형식 오류는 다시 부르지 않는다


def test_table_picks_the_more_recently_clicked_of_two_equal_people(client, harness):
    # chat은 누른 횟수가 같으면 최근에 누른 인물을 앞에 둔다(계약).
    two_people(harness)
    body = client.post(URL, json=TWO_PEOPLE, headers=HEADERS).json()
    assert body["keyword"] == {"type": "PERSON", "name": "김가람", "personId": "123"}
    assert "execution" not in body["metadata"]
    assert not harness.gemini_calls


def test_table_picks_the_person_whose_works_were_opened(client, harness):
    # 관심의 세기는 둘 다 2다. 인물 화면에서 작품을 연 인물이 먼저다.
    two_people(harness)
    harness.genres = {content_id(1): ["범죄"]}
    request = {
        "openedContents": [opened(1, "PERSON", "456")],
        "clickedPeople": [{"personId": "123", "count": 2}, {"personId": "456", "count": 1}],
        "searchCount": 1,
    }
    body = client.post(URL, json=request, headers=HEADERS).json()
    assert body["keyword"] == {"type": "PERSON", "name": "이도윤", "personId": "456"}
    assert not harness.gemini_calls


# ---- 호출 상한


def test_daily_call_limit(client, harness, configure):
    open_case(harness)
    configure(gemini_daily_call_limit=2)
    assert client.post(URL, json=OPEN, headers=HEADERS).json()["reasonCode"] == "JUDGED"
    assert client.post(URL, json=OPEN, headers=HEADERS).json()["reasonCode"] == "JUDGED"
    assert_none(client.post(URL, json=OPEN, headers=HEADERS), "CALL_LIMIT_EXCEEDED", False)
    assert len(harness.gemini_calls) == 2


def test_retries_count_toward_the_limit(client, harness, configure):
    open_case(harness)
    configure(gemini_daily_call_limit=2)
    harness.gemini_replies = [(429, None)]
    body = assert_none(client.post(URL, json=OPEN, headers=HEADERS), "LLM_RATE_LIMITED", True)
    assert body["metadata"]["execution"]["attempts"] == 2
    assert_none(client.post(URL, json=OPEN, headers=HEADERS), "CALL_LIMIT_EXCEEDED", False)


def test_zero_limit_never_calls(client, harness, configure):
    open_case(harness)
    configure(gemini_daily_call_limit=0)
    assert_none(client.post(URL, json=OPEN, headers=HEADERS), "CALL_LIMIT_EXCEEDED", False)
    assert not harness.gemini_calls


def test_limit_resets_when_the_day_changes():
    days = [date(2026, 12, 11)]
    limit = DailyCallLimit(1, today=lambda: days[0])
    assert limit.acquire() and not limit.acquire() and limit.used == 1
    days[0] = date(2026, 12, 12)
    assert limit.used == 0 and limit.acquire()
