import json
from collections.abc import Callable, Iterator

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.limits import DailyCallLimit
from app.main import app
from app.observability import Metrics

TOKEN = "test-internal-token"
METRICS_TOKEN = "test-metrics-token"
HEADERS = {"X-Internal-Token": TOKEN, "X-Request-Id": "test-request-1"}


def content_id(n: int) -> str:
    return f"00000000-0000-7000-8000-{n:012d}"


def opened(n: int, source: str = "OTHER", person_id: str | None = None) -> dict:
    return {"contentId": content_id(n), "source": source, "personId": person_id}


class Harness:
    """테스트 하나에서 쓰는 가짜 content와 가짜 Gemini."""

    def __init__(self) -> None:
        self.genres: dict[str, list[str]] = {}
        self.people: dict[str, tuple[str, bool]] = {}
        self.content_status: int | None = None
        self.people_status: int | None = None
        self.content_calls: list[httpx.Request] = []
        self.gemini_calls: list[dict] = []
        # 순서대로 쓰는 Gemini 응답. (상태 코드, 모델이 쓴 글 또는 응답 본문 dict). 마지막 것은 반복해서 쓴다.
        self.gemini_replies: list[tuple[int, object]] = [
            (200, {"situation": 5, "action": "NONE", "pick": None})
        ]
        # 200이 아닌 Gemini 응답에 붙일 헤더 (Retry-After 시험).
        self.gemini_error_headers: dict[str, str] = {}
        self.sleeps: list[float] = []

    def content(self, request: httpx.Request) -> httpx.Response:
        self.content_calls.append(request)
        path = request.url.path
        if path == "/internal/v1/people":
            if self.people_status:
                return httpx.Response(self.people_status)
            ids = request.url.params["personIds"].split(",")
            items = [
                {"personId": pid, "name": self.people[pid][0], "keywordEligible": self.people[pid][1]}
                for pid in ids
                if pid in self.people
            ]
            return httpx.Response(200, json={"items": items})
        cid = path.rsplit("/", 1)[-1]
        if self.content_status:
            return httpx.Response(self.content_status)
        if cid not in self.genres:
            return httpx.Response(404, json={"error": {"code": "COMMON_NOT_FOUND"}})
        return httpx.Response(
            200, json={"data": {"content": {"contentId": cid, "genreNames": self.genres[cid]}}, "meta": {}}
        )

    def gemini(self, request: httpx.Request) -> httpx.Response:
        self.gemini_calls.append(json.loads(request.content))
        index = min(len(self.gemini_calls), len(self.gemini_replies)) - 1
        status, reply = self.gemini_replies[index]
        if status != 200:
            return httpx.Response(status, headers=self.gemini_error_headers)
        if isinstance(reply, dict) and "candidates" in reply:
            return httpx.Response(200, json=reply)
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 640, "candidatesTokenCount": 28},
            },
        )

    def llm_input(self, call: int = -1) -> dict:
        return json.loads(self.gemini_calls[call]["contents"][0]["parts"][0]["text"])


@pytest.fixture
def configure() -> Iterator[Callable[..., Settings]]:
    def apply(**overrides: object) -> Settings:
        values = {
            "agent_enabled": True,
            "mock_mode": False,
            "gemini_api_key": "test-gemini-key",
            "internal_service_token": TOKEN,
            "agent_metrics_token": METRICS_TOKEN,
            "content_base_url": "http://content.test",
            "retry_base_delay": 0.01,
        } | overrides
        settings = Settings(_env_file=None, **values)
        app.dependency_overrides[get_settings] = lambda: settings
        app.state.call_limit = DailyCallLimit(settings.gemini_daily_call_limit)
        return settings

    yield apply
    app.dependency_overrides.clear()


@pytest.fixture
def harness(configure: Callable[..., Settings], monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    h = Harness()
    settings = configure()
    # 지표 인증과 문서 노출 검사는 get_settings()를 직접 부른다.
    monkeypatch.setattr("app.observability.get_settings", lambda: app.dependency_overrides[get_settings]())
    monkeypatch.setattr("app.main.get_settings", lambda: app.dependency_overrides[get_settings]())
    assert settings.agent_enabled
    app.state.metrics = Metrics()
    app.state.content_transport = httpx.MockTransport(h.content)
    app.state.genai_transport = httpx.MockTransport(h.gemini)

    async def sleep(seconds: float) -> None:
        h.sleeps.append(seconds)

    app.state.genai_sleep = sleep
    yield h
    for name in ("content_transport", "genai_transport", "genai_sleep"):
        delattr(app.state, name)


@pytest.fixture
def client(harness: Harness) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client
