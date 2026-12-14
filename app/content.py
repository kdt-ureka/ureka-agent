"""content 조회.

- 열어 본 작품의 장르: 공개 상세 `GET /api/content/v1/contents/{contentId}` (API-CONTENT-002)의 data.content.genreNames.
  한 편에 한 번씩 동시에 부른다.
- 누른 인물의 이름: 내부 `GET /internal/v1/people` (INT-CONTENT-006). 한 번에 20명까지.

하나라도 실패하면 ContentFailed다(계약: content 조회가 실패하면 개입하지 않는다).
다만 작품 상세의 404는 실패로 보지 않고 그 작품의 장르를 세지 않는다(삭제되었거나 숨겨진 작품).
"""

import asyncio

import httpx
from fastapi import FastAPI

from app.config import Settings

PEOPLE_BATCH = 20


class ContentFailed(Exception):
    pass


async def lookup(
    app: FastAPI,
    settings: Settings,
    content_ids: list[str],
    person_ids: list[str],
    timeout_seconds: float,
    request_id: str,
) -> tuple[dict[str, list[str]], dict[str, tuple[str, bool]]]:
    """(contentId → genreNames, personId → (이름, keywordEligible))을 돌려준다."""
    if not content_ids and not person_ids:
        return {}, {}
    if not settings.content_base_url or timeout_seconds <= 0:
        raise ContentFailed
    batches = [person_ids[i : i + PEOPLE_BATCH] for i in range(0, len(person_ids), PEOPLE_BATCH)]
    try:
        async with asyncio.timeout(timeout_seconds):
            async with httpx.AsyncClient(
                base_url=settings.content_base_url,
                transport=getattr(app.state, "content_transport", None),
                headers={"X-Request-Id": request_id},
                timeout=timeout_seconds,
            ) as client:
                details, people = await asyncio.gather(
                    asyncio.gather(*(_genre_names(client, content_id) for content_id in content_ids)),
                    asyncio.gather(*(_people(client, settings, batch) for batch in batches)),
                )
    except (httpx.HTTPError, TimeoutError, KeyError, TypeError, ValueError, AttributeError):
        raise ContentFailed from None
    genre_names = {cid: names for cid, names in zip(content_ids, details, strict=True) if names is not None}
    return genre_names, {pid: value for batch in people for pid, value in batch.items()}


async def _genre_names(client: httpx.AsyncClient, content_id: str) -> list[str] | None:
    response = await client.get(f"/api/content/v1/contents/{content_id}")
    if response.status_code == 404:
        return None
    response.raise_for_status()
    names = response.json()["data"]["content"]["genreNames"]
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ValueError("genreNames must be a list of strings")
    return names


async def _people(
    client: httpx.AsyncClient, settings: Settings, person_ids: list[str]
) -> dict[str, tuple[str, bool]]:
    response = await client.get(
        "/internal/v1/people",
        params={"personIds": ",".join(person_ids)},
        headers={"X-Internal-Token": settings.internal_service_token.get_secret_value()},
    )
    response.raise_for_status()
    found: dict[str, tuple[str, bool]] = {}
    for item in response.json()["items"]:
        person_id, name, eligible = item["personId"], item["name"], item["keywordEligible"]
        if not isinstance(person_id, str) or not isinstance(name, str) or not isinstance(eligible, bool):
            raise ValueError("unexpected people item")
        # 요청하지 않은 ID가 오면 쓰지 않는다.
        if person_id in person_ids:
            found[person_id] = (name, eligible)
    return found
