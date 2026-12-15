"""방문 기록과 content 조회 결과로 값을 센다. LLM이 숫자를 직접 세지 않게 한다(2026-12-11 결정)."""

from dataclasses import dataclass

from app.genres import countable_genres
from app.schemas import DwellJudgmentRequest

# 임시(사용자 확인 전): 한 번의 판단에서 최근에 연 20편까지만 조회하고 센다. 내부 마감 4.5초 안에 끝내기 위해서다.
CONTENT_LOOKUP_LIMIT = 20


@dataclass(frozen=True)
class GenreCount:
    key: str
    name: str
    count: int
    # 그 가운데 검색 결과에서 들어간 작품 수. 1위가 둘 이상일 때만 쓴다(app/table.py). LLM에는 넣지 않는다.
    opened_from_search: int = 0


@dataclass(frozen=True)
class PersonCount:
    key: str
    name: str
    person_id: str
    click_count: int
    opened_from_person_page: int
    # clickedPeople에서의 자리(0부터). 누르지 않은 인물은 None이다. chat은 누른 횟수가 많은 인물부터 보내고,
    # 횟수가 같으면 최근에 누른 인물을 앞에 둔다(계약). 그래서 누른 횟수가 같은 인물끼리는 작을수록 최근에 눌렀다.
    # 인물의 동점 규칙(app/table.py)만 쓴다. LLM에는 넣지 않는다.
    click_rank: int | None = None


@dataclass(frozen=True)
class Counts:
    opened_count: int
    search_count: int
    genres: tuple[GenreCount, ...]
    people: tuple[PersonCount, ...]
    # 검색 결과에서 누른 인물이 한 명이라도 있는가. 키워드가 될 수 없는 인물도 포함한다(상황 ⑤의 조건).
    clicked_any_person: bool
    # 연 순서대로(오래된 것부터) 작품마다 붙은 장르의 key. 표의 동률 규칙과 프롬프트 v0.6이 쓴다.
    opened_in_order: tuple[tuple[str, ...], ...] = ()

    def llm_input(self) -> dict:
        """LLM에 넣는 값. 작품 ID, 인물 ID, 작품 제목은 넣지 않는다."""
        return {
            "openedCount": self.opened_count,
            "searchCount": self.search_count,
            "genres": [{"key": g.key, "name": g.name, "count": g.count} for g in self.genres],
            "people": [
                {
                    "key": p.key,
                    "name": p.name,
                    "clickCount": p.click_count,
                    "openedFromPersonPage": p.opened_from_person_page,
                }
                for p in self.people
            ],
        }

    def candidate(self, key: str) -> GenreCount | PersonCount | None:
        for item in (*self.genres, *self.people):
            if item.key == key:
                return item
        return None


def recent_opened(request: DwellJudgmentRequest) -> list:
    """센 대상이 되는 작품. 연 순서대로 온 목록의 뒤쪽(최근)에서 상한까지."""
    return request.openedContents[-CONTENT_LOOKUP_LIMIT:]


def person_ids(request: DwellJudgmentRequest) -> list[str]:
    """이름을 조회할 인물 ID. 누른 인물, 그리고 인물 화면에서 작품을 연 인물. 처음 나온 순서."""
    ids: list[str] = []
    for person_id in [p.personId for p in request.clickedPeople] + [
        c.personId for c in recent_opened(request) if c.personId is not None
    ]:
        if person_id not in ids:
            ids.append(person_id)
    return ids


def count(
    request: DwellJudgmentRequest,
    genre_names: dict[str, list[str]],
    people: dict[str, tuple[str, bool]],
) -> Counts:
    """값을 센다.

    genre_names: contentId → 그 작품의 genreNames. 조회되지 않은 작품(삭제됨 등)은 없어도 된다.
    people: personId → (이름, keywordEligible). content가 돌려준 인물만 있다.
    """
    opened = recent_opened(request)

    names_in_order = [countable_genres(genre_names.get(item.contentId, [])) for item in opened]
    genre_counts: dict[str, int] = {}
    from_search: dict[str, int] = {}
    for item, names in zip(opened, names_in_order, strict=True):
        for name in names:
            genre_counts[name] = genre_counts.get(name, 0) + 1
            if item.source == "SEARCH":
                from_search[name] = from_search.get(name, 0) + 1
    # 많은 순서, 같으면 이름 순서. 순서가 정해져 있어야 같은 기록에 같은 번호가 붙는다.
    ordered = sorted(genre_counts.items(), key=lambda pair: (-pair[1], pair[0]))
    genres = tuple(
        GenreCount(f"G{i}", name, n, from_search.get(name, 0)) for i, (name, n) in enumerate(ordered, start=1)
    )
    key_of = {g.name: g.key for g in genres}

    clicks = {p.personId: p.count for p in request.clickedPeople}
    rank = {p.personId: i for i, p in enumerate(request.clickedPeople)}
    from_page: dict[str, int] = {}
    for item in opened:
        if item.personId is not None:
            from_page[item.personId] = from_page.get(item.personId, 0) + 1

    candidates: list[PersonCount] = []
    for person_id in person_ids(request):
        found = people.get(person_id)
        # content가 돌려주지 않은 인물과 keywordEligible이 false인 인물은 후보에서 뺀다(계약).
        if found is None or not found[1] or not found[0].strip():
            continue
        candidates.append(
            PersonCount(
                key=f"P{len(candidates) + 1}",
                name=found[0],
                person_id=person_id,
                click_count=clicks.get(person_id, 0),
                opened_from_person_page=from_page.get(person_id, 0),
                click_rank=rank.get(person_id),
            )
        )

    return Counts(
        opened_count=len(opened),
        search_count=request.searchCount,
        genres=genres,
        people=tuple(candidates),
        clicked_any_person=bool(request.clickedPeople),
        opened_in_order=tuple(tuple(key_of[name] for name in names) for names in names_in_order),
    )
