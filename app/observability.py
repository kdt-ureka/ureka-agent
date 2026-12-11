"""지표. `GET /internal/v1/metrics` (Bearer AGENT_METRICS_TOKEN), Prometheus 글 형식.

값은 메모리에 두므로 파드가 다시 시작하면 0이 된다. 라벨은 정해진 값만 쓴다.
회원·작품·인물의 ID, 이름, 토큰, 요청 본문은 지표에 넣지 않는다.
"""

from collections import Counter
from collections.abc import Awaitable, Callable
from secrets import compare_digest
from time import monotonic
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import PlainTextResponse
from starlette.responses import Response

from app.config import get_settings
from app.errors import DomainError


class Metrics:
    def __init__(self) -> None:
        self.requests: Counter = Counter()
        self.seconds: Counter = Counter()
        self.judgments: Counter = Counter()
        self.gemini: Counter = Counter()

    def judged(self, action: str, reason: str, keyword_type: str | None, execution: dict | None) -> None:
        self.judgments[(action, reason, keyword_type or "none")] += 1
        if execution:
            self.gemini["judgments"] += 1
            self.gemini["attempts"] += execution.get("attempts", 0)
            self.gemini["latency_ms"] += execution.get("latencyMs", 0)
            self.gemini["input_tokens"] += execution.get("inputTokens", 0)
            self.gemini["output_tokens"] += execution.get("outputTokens", 0)


async def metrics_auth(authorization: Annotated[str | None, Header()] = None) -> None:
    expected = get_settings().agent_metrics_token.get_secret_value()
    if (
        not expected
        or not authorization
        or not compare_digest(authorization.encode(), f"Bearer {expected}".encode())
    ):
        raise DomainError(401, "AUTH_UNAUTHORIZED")


def install_observability(app: FastAPI) -> None:
    @app.middleware("http")
    async def measure(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        start = monotonic()
        response = await call_next(request)
        group = f"{response.status_code // 100}xx"
        app.state.metrics.requests[group] += 1
        app.state.metrics.seconds[group] += monotonic() - start
        return response

    @app.get("/internal/v1/metrics", dependencies=[Depends(metrics_auth)], include_in_schema=False)
    async def metrics() -> PlainTextResponse:
        data: Metrics = app.state.metrics
        settings = get_settings()
        lines = ["# TYPE agent_requests_total counter"]
        for group, total in sorted(data.requests.items()):
            lines.append(f'agent_requests_total{{status="{group}"}} {total}')
        # 지표 하나의 줄은 TYPE 줄 아래에 모아 둔다(Prometheus 텍스트 형식).
        lines.append("# TYPE agent_request_duration_seconds_sum counter")
        for group in sorted(data.requests):
            lines.append(f'agent_request_duration_seconds_sum{{status="{group}"}} {data.seconds[group]}')
        lines.append("# TYPE agent_judgments_total counter")
        for (action, reason, keyword_type), total in sorted(data.judgments.items()):
            lines.append(
                f'agent_judgments_total{{action="{action}",reason="{reason}",keyword="{keyword_type}"}} {total}'
            )
        lines += [
            "# TYPE agent_gemini_judgments_total counter",
            f"agent_gemini_judgments_total {data.gemini['judgments']}",
            "# TYPE agent_gemini_attempts_total counter",
            f"agent_gemini_attempts_total {data.gemini['attempts']}",
            "# TYPE agent_gemini_latency_ms_sum counter",
            f"agent_gemini_latency_ms_sum {data.gemini['latency_ms']}",
            "# TYPE agent_gemini_input_tokens_total counter",
            f"agent_gemini_input_tokens_total {data.gemini['input_tokens']}",
            "# TYPE agent_gemini_output_tokens_total counter",
            f"agent_gemini_output_tokens_total {data.gemini['output_tokens']}",
            "# TYPE agent_gemini_daily_calls_used gauge",
            f"agent_gemini_daily_calls_used {app.state.call_limit.used}",
            "# TYPE agent_gemini_daily_call_limit gauge",
            f"agent_gemini_daily_call_limit {app.state.call_limit.limit}",
            "# TYPE agent_enabled gauge",
            f"agent_enabled {int(settings.agent_enabled)}",
            "# TYPE agent_mock_mode gauge",
            f"agent_mock_mode {int(settings.mock_mode)}",
        ]
        return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")
