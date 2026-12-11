"""chat과 주고받는 판단 요청의 형식 (INT-AGENT-001, ureka-docs `api/체류시간_agent_계약_초안.md`).

응답은 필드를 생략하는 규칙이 있어(NONE이면 keyword 없음, Gemini를 부르지 않았으면 execution 없음)
모델로 두지 않고 app/judge.py가 dict로 만든다.
"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, model_validator

# 개수의 상한은 계약의 임시값이다.
MAX_OPENED_CONTENTS = 50
MAX_CLICKED_PEOPLE = 20

ContentId = Annotated[
    str,
    StringConstraints(
        strict=True,
        to_lower=True,
        pattern=r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
    ),
]
# content의 인물 ID는 양의 정수를 글자로 적은 값이다(INT-CONTENT-006은 0, 음수, 소수, UUID를 400으로 거절한다).
PersonId = Annotated[str, StringConstraints(strict=True, pattern=r"^[1-9][0-9]{0,17}$")]


class OpenedContent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    contentId: ContentId
    source: Literal["SEARCH", "PERSON", "OTHER"]
    personId: PersonId | None = None

    @model_validator(mode="after")
    def person_id_matches_source(self) -> Self:
        if self.source == "PERSON" and self.personId is None:
            raise ValueError("personId is required when source is PERSON")
        if self.source != "PERSON" and self.personId is not None:
            raise ValueError("personId must be null unless source is PERSON")
        return self


class ClickedPerson(BaseModel):
    model_config = ConfigDict(extra="ignore")

    personId: PersonId
    count: StrictInt = Field(ge=1)


class DwellJudgmentRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    openedContents: list[OpenedContent] = Field(max_length=MAX_OPENED_CONTENTS)
    clickedPeople: list[ClickedPerson] = Field(max_length=MAX_CLICKED_PEOPLE)
    searchCount: StrictInt = Field(ge=0)

    @model_validator(mode="after")
    def ids_are_unique(self) -> Self:
        # 계약: 같은 작품은 한 번만 보낸다. 같은 인물도 한 줄로 보낸다(횟수는 count에 담는다).
        content_ids = [item.contentId for item in self.openedContents]
        if len(set(content_ids)) != len(content_ids):
            raise ValueError("openedContents must not repeat a contentId")
        person_ids = [item.personId for item in self.clickedPeople]
        if len(set(person_ids)) != len(person_ids):
            raise ValueError("clickedPeople must not repeat a personId")
        return self
