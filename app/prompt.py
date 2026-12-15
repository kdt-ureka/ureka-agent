"""판단 프롬프트와 출력 검사.

프롬프트 본문은 app/prompts/에 버전별 파일로 둔다. 본문을 고치면 새 버전 파일을 만들고 PROMPT_VERSION을 바꾼다.
버전마다 무엇이 바뀌었고 어떤 평가로 채택했는지는 app/prompts/README.md(버전 대장)에 적는다.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal

from app.counting import Counts
from app.table import Verdict

# 서비스가 쓰는 버전. 평가는 다른 버전도 이름으로 골라 돌릴 수 있다(prompt_text).
PROMPT_VERSION = "dwell-act-v0.5"

PROMPTS_DIR = Path(__file__).parent / "prompts"
_VERSION_NAME = re.compile(r"dwell-act-v\d+(\.\d+)*")

# Gemini responseSchema. 형식만 좁히고, 값의 검사는 check_output이 한다.
OUTPUT_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "situation": {"type": "INTEGER"},
        "action": {"type": "STRING", "enum": ["RECOMMEND", "NONE"]},
        "pick": {"type": "STRING", "nullable": True},
    },
    "required": ["situation", "action", "pick"],
    "propertyOrdering": ["situation", "action", "pick"],
}


def prompt_path(version: str) -> Path:
    """버전 이름에 해당하는 파일. 이름이 규칙에 맞지 않거나 파일이 없으면 ValueError다."""
    if not _VERSION_NAME.fullmatch(version):
        raise ValueError(f"프롬프트 버전 이름이 규칙에 맞지 않는다: {version}")
    path = PROMPTS_DIR / f"{version}.txt"
    if not path.is_file():
        raise ValueError(f"프롬프트 파일이 없다: {path.name}")
    return path


@cache
def prompt_text(version: str) -> str:
    return prompt_path(version).read_text(encoding="utf-8")


def prompt_sha256(version: str) -> str:
    """평가 기록에 남기는 파일 해시. 같은 이름의 파일이 바뀌었는지 나중에 확인할 수 있다."""
    return hashlib.sha256(prompt_path(version).read_bytes()).hexdigest()


def available_versions() -> list[str]:
    return sorted(p.stem for p in PROMPTS_DIR.glob("*.txt") if _VERSION_NAME.fullmatch(p.stem))


# 연 순서를 넣기 전의 버전. 평가한 때와 같은 입력을 받아야 하므로 순서를 넣지 않는다.
_WITHOUT_ORDER = frozenset({"dwell-act-v0.4", "dwell-act-v0.5"})


# 장르마다 검색 결과에서 연 편수(openedFromSearch)를 넣는 버전. 장르 동점 규칙을 프롬프트가 맡는다.
_WITH_SEARCH_COUNT = frozenset({"dwell-act-v0.7"})


def user_input(version: str, counts: Counts) -> str:
    """LLM에 넣는 방문 기록. 버전마다 받는 칸이 다르다."""
    data = counts.llm_input()
    if version in _WITH_SEARCH_COUNT:
        searched = {g.key: g.opened_from_search for g in counts.genres}
        for genre in data["genres"]:
            genre["openedFromSearch"] = searched[genre["key"]]
    if version not in _WITHOUT_ORDER:
        data["openedInOrder"] = counts.opened_in_order
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def system_prompt() -> str:
    return prompt_text(PROMPT_VERSION)


@dataclass(frozen=True)
class Judgment:
    situation: int
    action: Literal["RECOMMEND", "NONE"]
    pick: str | None


def check_output(output: object, counts: Counts, verdict: Verdict) -> Judgment | None:
    """LLM 출력을 검사한다. 하나라도 어기면 None이다(INVALID_OUTPUT으로 개입하지 않는다).

    1. JSON 객체이고 세 필드가 모두 있다.
    2. situation이 1~6의 정수다.
    3. action이 RECOMMEND 또는 NONE이다.
    4. RECOMMEND이면 pick이 입력의 key 중 하나다. NONE이면 pick이 null이다.
    5. 표가 분명히 답하는 경우에는 action이 표와 같아야 하고, pick이 표의 조건에 맞는 후보여야 한다.
    6. 표가 정하지 않은 경우에는 5번을 적용하지 않는다.
    """
    if not isinstance(output, dict) or not {"situation", "action", "pick"} <= output.keys():
        return None
    situation, action, pick = output["situation"], output["action"], output["pick"]
    if type(situation) is not int or not 1 <= situation <= 6:
        return None
    if action == "RECOMMEND":
        if not isinstance(pick, str) or counts.candidate(pick) is None:
            return None
    elif action == "NONE":
        if pick is not None:
            return None
    else:
        return None
    if verdict.determined:
        if action != verdict.action:
            return None
        if action == "RECOMMEND" and pick not in verdict.allowed_keys:
            return None
    return Judgment(situation, action, pick)
