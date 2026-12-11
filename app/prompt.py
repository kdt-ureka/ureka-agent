"""판단 프롬프트와 출력 검사.

프롬프트 본문은 app/prompts/에 버전별 파일로 둔다. 본문을 고치면 새 버전 파일을 만들고 PROMPT_VERSION을 바꾼다.
"""

from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal

from app.counting import Counts
from app.table import Verdict

PROMPT_VERSION = "dwell-act-v0.4"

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


@cache
def system_prompt() -> str:
    return (Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.txt").read_text(encoding="utf-8")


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
