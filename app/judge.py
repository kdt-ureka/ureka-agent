"""판단 한 번의 흐름: 중단 스위치 → (모의 응답) → content 조회 → 세기 → 표 판정 → Gemini 1회 → 출력 검사.

유효한 요청을 받았지만 판단을 마치지 못하면 action NONE과 reasonCode로 돌려준다(HTTP 200).
같은 방문의 중복은 chat이 막는다. 이 서비스는 이전 판단을 저장하지 않는다.
"""

import json
import logging
import time

from fastapi import FastAPI

from app import content, counting, mock, table
from app.config import Settings
from app.counting import PersonCount
from app.genai import GenAIError, generate_json
from app.prompt import OUTPUT_SCHEMA, PROMPT_VERSION, check_output, system_prompt
from app.schemas import DwellJudgmentRequest

logger = logging.getLogger("agent.judgment")

# 임시(사용자 확인 전): 내부 마감 가운데 content 조회에 쓸 수 있는 시간(초). 나머지는 Gemini 몫이다.
CONTENT_BUDGET_SECONDS = 2.0


async def judge(app: FastAPI, settings: Settings, request: DwellJudgmentRequest, request_id: str) -> dict:
    started = time.monotonic()
    deadline = started + settings.judge_timeout_seconds
    model_version = mock.MOCK_MODEL_VERSION if settings.mock_mode else settings.generation_model
    trace: dict = {}

    def respond(action: str, reason: str, keyword: dict | None = None, execution: dict | None = None) -> dict:
        body: dict = {"action": action}
        if keyword is not None:
            body["keyword"] = keyword
        body["reasonCode"] = reason
        body["metadata"] = {"promptVersion": PROMPT_VERSION, "modelVersion": model_version}
        if execution is not None:
            body["metadata"]["execution"] = execution
        app.state.metrics.judged(action, reason, keyword["type"] if keyword else None, execution)
        # 방문 기록의 내용(작품 ID, 인물 ID, 이름)은 로그에 남기지 않는다. 숫자와 판단 결과만 남긴다.
        logger.info(
            json.dumps(
                {
                    "event": "dwell_judgment",
                    "requestId": request_id,
                    "action": action,
                    "reasonCode": reason,
                    "keywordType": keyword["type"] if keyword else None,
                    "promptVersion": PROMPT_VERSION,
                    "modelVersion": model_version,
                    "totalMs": round((time.monotonic() - started) * 1000),
                    **trace,
                    **({"execution": execution} if execution else {}),
                },
                ensure_ascii=False,
            )
        )
        return body

    if not settings.agent_enabled:
        return respond("NONE", "DISABLED")

    if settings.mock_mode:
        mocked = mock.judge(request)
        return respond(mocked["action"], "JUDGED", mocked.get("keyword"))

    opened = counting.recent_opened(request)
    try:
        genre_names, people = await content.lookup(
            app,
            settings,
            [item.contentId for item in opened],
            counting.person_ids(request),
            min(CONTENT_BUDGET_SECONDS, settings.judge_timeout_seconds),
            request_id,
        )
    except content.ContentFailed:
        return respond("NONE", "CONTENT_FAILED")

    counts = counting.count(request, genre_names, people)
    verdict = table.decide(counts)
    trace.update(
        openedCount=counts.opened_count,
        searchCount=counts.search_count,
        genreCandidates=len(counts.genres),
        personCandidates=len(counts.people),
        tableDetermined=verdict.determined,
        tableSituation=verdict.situation,
        tableAction=verdict.action,
    )

    # 표가 분명히 답하는 경우에도 지금은 LLM을 부른다(부르지 않을지는 정해지지 않았다).
    try:
        output, execution = await generate_json(
            app,
            settings,
            system_prompt(),
            json.dumps(counts.llm_input(), ensure_ascii=False, separators=(",", ":")),
            OUTPUT_SCHEMA,
            deadline,
            app.state.call_limit.acquire,
        )
    except GenAIError as exc:
        return respond("NONE", exc.reason, execution=exc.metrics)

    judgment = check_output(output, counts, verdict)
    if judgment is None:
        return respond("NONE", "INVALID_OUTPUT", execution=execution)
    trace.update(llmSituation=judgment.situation)
    if judgment.action == "NONE":
        return respond("NONE", "JUDGED", execution=execution)

    # 키워드 글자는 LLM이 쓰지 않는다. 코드가 후보의 번호로 찾아서 붙인다.
    picked = counts.candidate(judgment.pick)
    if isinstance(picked, PersonCount):
        keyword = {"type": "PERSON", "name": picked.name, "personId": picked.person_id}
    else:
        keyword = {"type": "GENRE", "name": picked.name}
    return respond("RECOMMEND", "JUDGED", keyword, execution)
