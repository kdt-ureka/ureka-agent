import logging
from collections.abc import Awaitable, Callable
from secrets import compare_digest
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.responses import Response

from app import judge as judgment
from app.config import Settings, get_settings
from app.errors import MESSAGES, DomainError, error_response, register_errors
from app.limits import DailyCallLimit
from app.observability import Metrics, install_observability
from app.schemas import DwellJudgmentRequest

SettingsDep = Annotated[Settings, Depends(get_settings)]
# 계약의 상한(작품 50개, 인물 20명)을 채운 요청은 10KB에 못 미친다.
MAX_BODY_BYTES = 64 * 1024

logging.getLogger("agent").setLevel(logging.INFO)
if not logging.getLogger("agent").handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logging.getLogger("agent").addHandler(_handler)
    logging.getLogger("agent").propagate = False

app = FastAPI(title="Ureka Agent", version="0.1.0")
app.state.metrics = Metrics()
app.state.call_limit = DailyCallLimit(get_settings().gemini_daily_call_limit)
register_errors(app)
install_observability(app)


@app.middleware("http")
async def api_docs_visibility(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if (
        request.url.path.rstrip("/") in {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}
        and not get_settings().api_docs_enabled
    ):
        return error_response(request, DomainError(404, "COMMON_NOT_FOUND"))
    return await call_next(request)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
async def readyz() -> dict[str, str]:
    """앱 자신의 상태만 본다. Gemini와 content의 상태는 보지 않는다(계약).

    AGENT_ENABLED가 꺼져 있거나 Gemini 키가 없어도 정상이다.
    """
    return {"status": "ok"}


@app.get("/internal/bootstrap")
def bootstrap(settings: SettingsDep) -> dict[str, str]:
    """실행 정보. chat과 같은 고정 값이다. 인증은 없고 외부 Ingress에 노출하지 않는다."""
    return {
        "service": settings.service_name,
        "status": "local-implementation",
        "businessFeatures": "must-local",
    }


async def internal_auth(
    settings: SettingsDep, x_internal_token: Annotated[str | None, Header()] = None
) -> None:
    expected = settings.internal_service_token.get_secret_value()
    if (
        not expected
        or not x_internal_token
        or not compare_digest(x_internal_token.encode(), expected.encode())
    ):
        raise DomainError(401, "AUTH_UNAUTHORIZED")


@app.post("/internal/v1/dwell-judgments", dependencies=[Depends(internal_auth)])
async def dwell_judgments(request: Request, settings: SettingsDep) -> JSONResponse:
    """INT-AGENT-001. 체류시간 Agent의 개입 여부와 키워드 판단.

    본문은 인증을 통과한 뒤에 읽는다(인증 실패가 형식 오류보다 먼저다).
    요청 형식은 app/schemas.py의 DwellJudgmentRequest다.
    """
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise DomainError(400, "COMMON_INVALID_INPUT")
    try:
        body = DwellJudgmentRequest.model_validate_json(raw)
    except ValidationError as exc:
        # 입력값은 응답에 되돌려 주지 않는다. 어느 필드인지만 알린다.
        details = [
            {"field": ".".join(str(part) for part in item["loc"]), "reason": MESSAGES["COMMON_INVALID_INPUT"]}
            for item in exc.errors()
        ]
        raise DomainError(400, "COMMON_INVALID_INPUT", details) from None
    return JSONResponse(await judgment.judge(app, settings, body, request.state.request_id))


def contract_openapi() -> dict:
    if app.openapi_schema is None:
        document = get_openapi(title=app.title, version=app.version, routes=app.routes)
        for methods in document["paths"].values():
            for operation in methods.values():
                if isinstance(operation, dict) and "responses" in operation:
                    operation["responses"].pop("422", None)
        app.openapi_schema = document
    return app.openapi_schema


app.openapi = contract_openapi
