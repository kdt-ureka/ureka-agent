"""Gemini 생성(generateContent) 호출.

ureka-recommend `app/genai.py`(a80a1c8)의 방식을 따른다: temperature 0, JSON 스키마 고정 출력, thinking 최소,
재시도는 일시적인 통신 오류(429·5xx·시간 초과·연결 오류)만, 남은 마감 안에서만.
형식 오류와 인증·요청 오류는 다시 부르지 않는다.
"""

import asyncio
import json
import math
import time
from collections.abc import Callable

import httpx
from fastapi import FastAPI

from app.config import Settings

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_DELAY = 1.0
BASE_URL = "https://generativelanguage.googleapis.com"


class GenAIError(Exception):
    """reason은 판단 응답의 reasonCode다. metrics는 Gemini를 한 번도 부르지 않았으면 None이다."""

    def __init__(self, reason: str, metrics: dict | None) -> None:
        self.reason, self.metrics = reason, metrics
        super().__init__(reason)


def retry_delay(attempt: int, base: float, retry_after: str | None) -> float:
    """재시도 전 대기 시간. 제공자의 Retry-After(초)는 줄이지 않고 그대로 쓴다. 없으면 두 배씩 늘리되 1초까지만.

    Retry-After가 남은 마감보다 길면 generate_json이 기다리지 않고 끝낸다(알려 준 시간 전에 다시 부르지 않는다).
    """
    if retry_after is not None:
        try:
            seconds = float(retry_after)
        except ValueError:
            seconds = -1.0
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
    return min(base * 2 ** (attempt - 1), MAX_RETRY_DELAY)


async def generate_json(
    app: FastAPI,
    settings: Settings,
    system: str,
    user: str,
    schema: dict,
    deadline: float,
    acquire_call: Callable[[], bool],
) -> tuple[object, dict]:
    """JSON 값 하나를 생성해 (값, 실행 기록)을 돌려준다. deadline은 time.monotonic() 기준이다.

    acquire_call은 Gemini를 부르기 직전마다 불린다. False를 돌려주면 부르지 않는다(하루 호출 상한).
    실패하면 GenAIError다.
    """
    key = settings.gemini_api_key.get_secret_value()
    if not key or not settings.generation_model:
        raise GenAIError("LLM_FAILED", None)
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseSchema": schema,
            "thinkingConfig": {"thinkingLevel": "minimal"},
        },
    }
    sleep = getattr(app.state, "genai_sleep", asyncio.sleep)
    started = time.monotonic()
    metrics: dict = {"attempts": 0}
    reason = "LLM_FAILED"

    def failed(code: str) -> GenAIError:
        if metrics["attempts"] == 0:
            return GenAIError(code, None)
        metrics["latencyMs"] = round((time.monotonic() - started) * 1000)
        return GenAIError(code, metrics)

    async with httpx.AsyncClient(
        base_url=BASE_URL,
        transport=getattr(app.state, "genai_transport", None),
        headers={"x-goog-api-key": key},
    ) as client:
        for attempt in range(1, settings.max_attempts + 1):
            left = deadline - time.monotonic()
            if left <= 0:
                raise failed(reason)
            if not acquire_call():
                # 첫 호출이면 상한 초과다. 재시도에서 막혔으면 앞선 실패의 이유를 돌려준다.
                raise failed("CALL_LIMIT_EXCEEDED" if attempt == 1 else reason)
            metrics["attempts"] = attempt
            retry_after = None
            try:
                async with asyncio.timeout(left):
                    response = await client.post(
                        f"/v1beta/models/{settings.generation_model}:generateContent",
                        json=body,
                        timeout=left,
                    )
            except (httpx.TimeoutException, TimeoutError):
                reason = "LLM_FAILED"
            except httpx.TransportError:
                reason = "LLM_FAILED"
            else:
                if response.status_code == 200:
                    try:
                        value = parse_reply(response, metrics)
                    except GenAIError as exc:
                        raise failed(exc.reason) from None
                    metrics["latencyMs"] = round((time.monotonic() - started) * 1000)
                    return value, metrics
                if response.status_code not in RETRYABLE_STATUS:
                    # 인증·설정·요청 오류는 다시 불러도 같다.
                    raise failed("LLM_FAILED")
                reason = "LLM_RATE_LIMITED" if response.status_code == 429 else "LLM_FAILED"
                retry_after = response.headers.get("Retry-After")
            if attempt == settings.max_attempts:
                break
            delay = retry_delay(attempt, settings.retry_base_delay, retry_after)
            # 기다린 뒤 남는 시간이 없으면 기다리지 않고 끝낸다.
            if delay >= deadline - time.monotonic():
                break
            await sleep(delay)
    raise failed(reason)


def parse_reply(response: httpx.Response, metrics: dict) -> object:
    """응답에서 모델이 쓴 JSON 값을 꺼낸다.

    응답 봉투가 깨졌거나 생성이 정상으로 끝나지 않았으면 LLM_FAILED, 모델이 쓴 글이 JSON이 아니면
    INVALID_OUTPUT이다. 토큰 수는 Gemini가 돌려줬을 때만 metrics에 넣는다.
    """
    try:
        payload = response.json()
        usage = payload.get("usageMetadata") or {}
        for name, field in (("inputTokens", "promptTokenCount"), ("outputTokens", "candidatesTokenCount")):
            value = usage.get(field)
            if type(value) is int and value >= 0:
                metrics[name] = value
        candidate = payload["candidates"][0]
        if candidate.get("finishReason") not in (None, "STOP"):
            raise ValueError("generation did not finish normally")
        text = "".join(part.get("text", "") for part in candidate["content"]["parts"])
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        raise GenAIError("LLM_FAILED", None) from None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        raise GenAIError("INVALID_OUTPUT", None) from None
