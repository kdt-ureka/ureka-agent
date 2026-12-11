"""오류 응답. 형식은 chat과 같다: {"error": {code, message, details}, "meta": {requestId}}."""

import re
import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException

MESSAGES = {
    "COMMON_INVALID_INPUT": "입력값을 확인해 주세요",
    "AUTH_UNAUTHORIZED": "인증 정보를 확인해 주세요",
    "COMMON_NOT_FOUND": "찾을 수 없습니다",
    "COMMON_METHOD_NOT_ALLOWED": "지원하지 않는 요청입니다.",
    "INTERNAL_ERROR": "일시적인 오류가 발생했습니다",
}
REQUEST_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")


class DomainError(Exception):
    def __init__(self, status: int, code: str, details: list[dict] | None = None) -> None:
        self.status, self.code, self.details = status, code, details or []
        super().__init__(code)


def error_response(request: Request, error: DomainError) -> JSONResponse:
    return JSONResponse(
        {
            "error": {"code": error.code, "message": MESSAGES[error.code], "details": error.details},
            "meta": {"requestId": getattr(request.state, "request_id", None)},
        },
        status_code=error.status,
    )


async def domain_error(request: Request, exc: DomainError) -> JSONResponse:
    return error_response(request, exc)


async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    # 입력값은 응답에 되돌려 주지 않는다. 어느 필드인지만 알린다.
    details = [
        {"field": ".".join(str(part) for part in item["loc"][1:]), "reason": MESSAGES["COMMON_INVALID_INPUT"]}
        for item in exc.errors()
    ]
    return error_response(request, DomainError(400, "COMMON_INVALID_INPUT", details))


async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
    code = {404: "COMMON_NOT_FOUND", 405: "COMMON_METHOD_NOT_ALLOWED", 401: "AUTH_UNAUTHORIZED"}.get(
        exc.status_code, "INTERNAL_ERROR"
    )
    response = error_response(request, DomainError(exc.status_code, code))
    if exc.headers and "Allow" in exc.headers:
        response.headers["Allow"] = exc.headers["Allow"]
    return response


def register_errors(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, domain_error)
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(HTTPException, http_error)

    @app.middleware("http")
    async def request_id(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        supplied = request.headers.get("X-Request-Id", "")
        request.state.request_id = supplied if REQUEST_ID.fullmatch(supplied) else str(uuid.uuid4())
        try:
            response = await call_next(request)
        except Exception:
            response = error_response(request, DomainError(500, "INTERNAL_ERROR"))
        response.headers["X-Request-Id"] = request.state.request_id
        return response
