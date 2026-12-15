import pytest

from app import mock
from app.alternatives import choose
from app.counting import Counts, GenreCount, PersonCount
from app.table import break_genre_tie, break_person_tie
from eval.run import build_counts, load_cases
from tests.conftest import HEADERS, content_id, opened

URL = "/internal/v1/dwell-judgments"


def person(n: int, clicks: int, pages: int, rank: int | None) -> PersonCount:
    return PersonCount(f"P{n}", f"인물{n}", str(n), clicks, pages, rank)


def counts(people=(), works=(), searched=()) -> Counts:
    """works: 연 순서대로 작품마다 붙은 장르 이름. searched: 검색 결과에서 연 작품의 자리(0부터)."""
    totals: dict[str, int] = {}
    from_search: dict[str, int] = {}
    for i, names in enumerate(works):
        for name in names:
            totals[name] = totals.get(name, 0) + 1
            from_search[name] = from_search.get(name, 0) + (i in searched)
    ordered = sorted(totals.items(), key=lambda pair: (-pair[1], pair[0]))
    genres = tuple(GenreCount(f"G{i}", n, c, from_search[n]) for i, (n, c) in enumerate(ordered, start=1))
    key_of = {g.name: g.key for g in genres}
    return Counts(
        opened_count=len(works),
        search_count=1,
        genres=genres,
        people=tuple(people),
        clicked_any_person=bool(people),
        opened_in_order=tuple(tuple(key_of[n] for n in names) for names in works),
    )


def names(c: Counts, keyword: str) -> list[str]:
    key = next(x.key for x in (*c.genres, *c.people) if x.name == keyword)
    return [c.candidate(k).name for k in choose(c, key)]


# ---- 자격과 개수


def test_issue_example_shows_the_second_genre():
    c = counts(works=[["스릴러"]] * 4 + [["로맨스"]] * 2)
    assert names(c, "스릴러") == ["로맨스"]


def test_one_work_or_one_click_is_not_enough():
    c = counts([person(1, 1, 0, 0)], [["스릴러"], ["스릴러"], ["스릴러"], ["로맨스"]])
    assert names(c, "스릴러") == []


@pytest.mark.parametrize(("clicks", "pages"), [(2, 0), (1, 1), (0, 2)])
def test_person_needs_clicks_plus_works_of_two(clicks, pages):
    c = counts([person(1, clicks, pages, 0 if clicks else None)], [["스릴러"]] * 3)
    assert names(c, "스릴러") == ["인물1"]


def test_people_come_before_genres_and_at_most_two():
    c = counts([person(1, 3, 0, 0), person(2, 2, 0, 1)], [["스릴러"]] * 4 + [["로맨스"]] * 3)
    assert names(c, "인물1") == ["인물2", "스릴러"]
    c = counts([person(1, 4, 0, 0), person(2, 3, 0, 1), person(3, 2, 0, 2)], [["스릴러"]] * 4)
    assert names(c, "인물1") == ["인물2", "인물3"]


def test_the_keyword_is_never_an_alternative():
    c = counts([person(1, 3, 0, 0)], [["스릴러"]] * 3)
    assert names(c, "인물1") == ["스릴러"]
    assert names(c, "스릴러") == ["인물1"]


# ---- 동점


def test_genre_tie_prefers_search_then_recent():
    works = [["스릴러"]] * 4 + [["로맨스"]] * 2 + [["코미디"]] * 2
    assert names(counts(works=works, searched={4}), "스릴러") == ["로맨스", "코미디"]
    assert names(counts(works=works), "스릴러") == ["코미디", "로맨스"]


def test_genres_on_the_same_works_are_both_dropped():
    c = counts(works=[["스릴러"]] * 4 + [["애니메이션", "가족"]] * 3 + [["로맨스"]] * 2)
    assert names(c, "스릴러") == ["로맨스"]


def test_person_tie_prefers_opened_works_then_recent_click():
    people = [person(1, 5, 0, 0), person(2, 2, 0, 1), person(3, 1, 1, 2)]
    assert names(counts(people), "인물1") == ["인물3", "인물2"]
    people = [person(1, 5, 0, 0), person(2, 2, 0, 2), person(3, 2, 0, 1)]
    assert names(counts(people), "인물1") == ["인물3", "인물2"]


def test_people_never_clicked_and_equal_are_both_dropped():
    c = counts([person(1, 5, 0, 0), person(2, 0, 2, None), person(3, 0, 2, None)], [["스릴러"]] * 4)
    assert names(c, "인물1") == ["스릴러"]


def test_order_agrees_with_the_tie_rules_of_the_table():
    """첫 추천의 동점 규칙과 버튼의 순서가 갈라지지 않는지 평가 예시 전체로 확인한다."""
    checked = 0
    cases = load_cases()
    for case in cases["tableClear"] + cases["tableOpen"]:
        c = build_counts(case["input"])
        people = frozenset(p.key for p in c.people if p.click_count + p.opened_from_person_page >= 2)
        if len(people) > 1 and (best := break_person_tie(c, people)) is not None:
            assert choose(c, "none")[0] == best
            checked += 1
        tied = [g for g in c.genres if g.count == c.genres[0].count]
        if not people and len(tied) > 1 and tied[0].count >= 2 and (best := break_genre_tie(c)) is not None:
            assert choose(c, "none")[0] == best
            checked += 1
    assert checked >= 5


# ---- 응답


BODY = {
    "openedContents": [opened(n) for n in range(1, 7)],
    "clickedPeople": [{"personId": "123", "count": 3}, {"personId": "456", "count": 2}],
    "searchCount": 1,
}


def fill(harness) -> None:
    harness.genres = {content_id(n): ["스릴러"] for n in range(1, 5)} | {
        content_id(n): ["로맨스"] for n in (5, 6)
    }
    harness.people = {"123": ("김가람", True), "456": ("이도윤", True)}


def test_response_has_alternatives_only_when_switched_on(client, harness, configure):
    fill(harness)
    assert "alternatives" not in client.post(URL, json=BODY, headers=HEADERS).json()
    configure(alternatives_enabled=True)
    body = client.post(URL, json=BODY, headers=HEADERS).json()
    assert body["keyword"] == {"type": "PERSON", "name": "김가람", "personId": "123"}
    assert body["alternatives"] == [
        {"type": "PERSON", "name": "이도윤", "personId": "456"},
        {"type": "GENRE", "name": "스릴러"},
    ]
    assert not harness.gemini_calls


def test_ineligible_people_are_not_alternatives(client, harness, configure):
    configure(alternatives_enabled=True)
    fill(harness)
    harness.people["456"] = ("이도윤", False)
    body = client.post(URL, json=BODY, headers=HEADERS).json()
    assert [item["name"] for item in body["alternatives"]] == ["스릴러", "로맨스"]


def test_field_is_omitted_without_candidates_and_for_none(client, harness, configure):
    configure(alternatives_enabled=True)
    harness.genres = {content_id(n): ["스릴러"] for n in (1, 2, 3)}
    three = {"openedContents": [opened(n) for n in (1, 2, 3)], "clickedPeople": [], "searchCount": 0}
    body = client.post(URL, json=three, headers=HEADERS).json()
    assert body["action"] == "RECOMMEND" and "alternatives" not in body
    body = client.post(URL, json=three | {"openedContents": []}, headers=HEADERS).json()
    assert body["action"] == "NONE" and "alternatives" not in body


def test_llm_recommendation_also_gets_alternatives(client, harness, configure):
    configure(alternatives_enabled=True)
    fill(harness)
    harness.gemini_replies = [(200, {"situation": 1, "action": "RECOMMEND", "pick": "P2"})]
    searched = BODY | {"openedContents": [], "searchCount": 4}
    body = client.post(URL, json=searched, headers=HEADERS).json()
    assert len(harness.gemini_calls) == 1
    assert body["keyword"]["name"] == "이도윤"
    assert [item["name"] for item in body["alternatives"]] == ["김가람"]


def test_names_are_not_logged(client, harness, configure, caplog):
    configure(alternatives_enabled=True)
    fill(harness)
    with caplog.at_level("INFO", logger="agent.judgment"):
        client.post(URL, json=BODY, headers=HEADERS)
    assert '"alternativeTypes": ["PERSON", "GENRE"]' in caplog.text
    assert "이도윤" not in caplog.text and "스릴러" not in caplog.text


def test_mock_mode(client, harness, configure):
    configure(mock_mode=True, alternatives_enabled=True)
    body = client.post(URL, json=BODY, headers=HEADERS).json()
    assert body["alternatives"] == [{"type": "GENRE", "name": mock.MOCK_GENRE_NAME}]
    configure(mock_mode=True)
    assert "alternatives" not in client.post(URL, json=BODY, headers=HEADERS).json()
