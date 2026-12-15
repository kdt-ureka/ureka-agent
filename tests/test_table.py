import json

import pytest

from app import genres
from app.counting import Counts, GenreCount, PersonCount, count
from app.prompt import check_output, user_input
from app.schemas import DwellJudgmentRequest
from app.table import decide
from eval.run import build_counts, load_cases, table_matches
from tests.conftest import content_id, opened

CASES = load_cases()


def counts(opened_count=0, search=0, genre_counts=(), people=(), clicked=None) -> Counts:
    # 인물의 순서를 clickedPeople의 순서로 본다. 누르지 않은 인물(누른 횟수 0)은 자리가 없다.
    ranks = {}
    for n, c, _ in people:
        if c > 0:
            ranks[n] = len(ranks)
    return Counts(
        opened_count=opened_count,
        search_count=search,
        genres=tuple(GenreCount(f"G{i}", n, c) for i, (n, c) in enumerate(genre_counts, start=1)),
        people=tuple(
            PersonCount(f"P{i}", n, str(i), c, o, ranks.get(n)) for i, (n, c, o) in enumerate(people, start=1)
        ),
        clicked_any_person=bool(people) if clicked is None else clicked,
    )


# ---- 장르 대응표


def test_common_genres_are_the_23_names():
    assert len(genres.COMMON_GENRES) == len(set(genres.COMMON_GENRES)) == 23
    assert set(genres.TV_NAME_MAP.values()) <= set(genres.COMMON_GENRES)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("스릴러", "스릴러"),
        ("SF & 판타지", "SF"),
        ("액션 & 어드벤처", "액션"),
        ("전쟁 & 정치", "전쟁"),
        ("키즈", "어린이"),
        ("토크", "토크쇼"),
        ("드라마", None),
        ("연속극", None),
        ("Western", None),
    ],
)
def test_content_genre_name_maps_to_common_name(raw, expected):
    assert genres.to_common(raw) == expected


def test_a_work_counts_each_name_once():
    assert genres.countable_genres(["액션", "액션 & 어드벤처", "드라마", "SF"]) == ["액션", "SF"]


# ---- 세기


def test_count_builds_llm_input():
    request = DwellJudgmentRequest.model_validate(
        {
            "openedContents": [
                opened(1, "PERSON", "10"),
                opened(2, "SEARCH"),
                opened(3),
                opened(4, "PERSON", "30"),
            ],
            "clickedPeople": [{"personId": "10", "count": 2}, {"personId": "20", "count": 1}],
            "searchCount": 3,
        }
    )
    names = {
        content_id(1): ["스릴러", "드라마"],
        content_id(2): ["스릴러", "액션"],
        content_id(3): ["액션 & 어드벤처", "드라마"],
        # content_id(4)는 조회되지 않았다(404). 연 편수에는 들어가고 장르는 세지 않는다.
    }
    people = {"10": ("김가람", True), "20": ("이도윤", False)}  # 30은 content가 돌려주지 않았다
    result = count(request, names, people)
    assert result.llm_input() == {
        "openedCount": 4,
        "searchCount": 3,
        "genres": [{"key": "G1", "name": "스릴러", "count": 2}, {"key": "G2", "name": "액션", "count": 2}],
        "people": [{"key": "P1", "name": "김가람", "clickCount": 2, "openedFromPersonPage": 1}],
    }
    # 연 순서는 v0.6부터 넣는다. 이전 버전은 평가한 때와 같은 입력을 받는다. 장르를 모르는 작품은 빈 목록이다.
    assert "openedInOrder" not in json.loads(user_input("dwell-act-v0.5", result))
    assert json.loads(user_input("dwell-act-v0.6", result))["openedInOrder"] == [
        ["G1"],
        ["G1", "G2"],
        ["G2"],
        [],
    ]
    assert result.candidate("P1").person_id == "10"
    assert result.candidate("P2") is None
    assert result.clicked_any_person


def test_count_uses_only_the_most_recent_20_works():
    request = DwellJudgmentRequest.model_validate(
        {"openedContents": [opened(n) for n in range(1, 31)], "clickedPeople": [], "searchCount": 0}
    )
    names = {content_id(n): ["공포"] if n <= 10 else ["코미디"] for n in range(1, 31)}
    result = count(request, names, {})
    assert result.opened_count == 20
    assert [(g.name, g.count) for g in result.genres] == [("코미디", 20)]


# ---- 표 판정


@pytest.mark.parametrize("case", CASES["tableClear"], ids=lambda case: case["id"])
def test_table_answers_clear_cases(case):
    built = build_counts(case["input"])
    assert table_matches(built, decide(built), case["expected"])


@pytest.mark.parametrize("case", CASES["tableOpen"], ids=lambda case: case["id"])
def test_table_leaves_open_cases_to_the_llm(case):
    assert not decide(build_counts(case["input"])).determined


def test_tie_counts_works_opened_from_search_first_then_the_latest_work():
    request = DwellJudgmentRequest.model_validate(
        {
            "openedContents": [opened(1, "SEARCH"), opened(2, "SEARCH"), opened(3), opened(4)],
            "clickedPeople": [],
            "searchCount": 1,
        }
    )
    names = {content_id(n): ["스릴러"] if n <= 2 else ["범죄"] for n in range(1, 5)}
    result = count(request, names, {})
    assert [(g.name, g.count, g.opened_from_search) for g in result.genres] == [
        ("범죄", 2, 0),
        ("스릴러", 2, 2),
    ]
    verdict = decide(result)
    assert [result.candidate(key).name for key in verdict.allowed_keys] == ["스릴러"]


def test_tie_without_any_evidence_is_none():
    # 두 장르가 늘 같은 작품에 붙어 있으면 어느 쪽인지 정할 근거가 없다.
    verdict = decide(counts(4, genre_counts=[("SF", 2), ("판타지", 2)]))
    assert (verdict.situation, verdict.action) == (4, "NONE")


def test_below_half_is_spread():
    verdict = decide(counts(5, genre_counts=[("SF", 2), ("판타지", 1)]))
    assert (verdict.situation, verdict.action) == (4, "NONE")


def test_ineligible_click_keeps_few_records_undecided():
    # 누른 인물이 있지만 후보가 아니다. ⑤의 "누른 인물이 없다"에 맞지 않는다.
    assert not decide(counts(2, clicked=True)).determined
    assert decide(counts(2, clicked=False)).situation == 5


@pytest.mark.parametrize(
    ("clicks", "opened_from_page", "matches"),
    [(2, 0, True), (1, 1, True), (0, 2, True), (1, 0, False), (0, 1, False)],
)
def test_person_matches_when_clicks_and_opened_works_add_up_to_two(clicks, opened_from_page, matches):
    # 프롬프트의 "관심의 세기가 2 이상"과 같은 기준이다.
    verdict = decide(counts(2, people=[("김가람", clicks, opened_from_page)]))
    assert (verdict.action == "RECOMMEND") is matches


def test_two_people_with_one_opened_work_each_do_not_force_a_person():
    # 예전 기준에서는 표가 인물 추천을 정해서, 프롬프트대로 낸 "개입하지 않기"를 출력 검사가 버렸다.
    weak = counts(2, people=[("김가람", 0, 1), ("이도윤", 0, 1)], clicked=False)
    verdict = decide(weak)
    assert (verdict.situation, verdict.action) == (5, "NONE")


# ---- 출력 검사


PERSON = counts(1, people=[("김가람", 2, 0), ("이도윤", 1, 0)], genre_counts=[("액션", 1)])
GENRE = counts(4, genre_counts=[("스릴러", 3), ("범죄", 1)])
OPEN = counts(2, genre_counts=[("SF", 1), ("판타지", 1)], clicked=True)


@pytest.mark.parametrize(
    "output",
    [
        None,
        [],
        "RECOMMEND",
        {"situation": 1, "action": "RECOMMEND"},
        {"situation": 0, "action": "RECOMMEND", "pick": "P1"},
        {"situation": 7, "action": "RECOMMEND", "pick": "P1"},
        {"situation": "1", "action": "RECOMMEND", "pick": "P1"},
        {"situation": True, "action": "RECOMMEND", "pick": "P1"},
        {"situation": 1.0, "action": "RECOMMEND", "pick": "P1"},
        {"situation": 1, "action": "ASK", "pick": "P1"},
        {"situation": 1, "action": "RECOMMEND", "pick": None},
        {"situation": 1, "action": "RECOMMEND", "pick": "P9"},
        {"situation": 1, "action": "RECOMMEND", "pick": "김가람"},
        {"situation": 1, "action": "RECOMMEND", "pick": 1},
        # 표가 답하는 경우: 표와 다른 행동, 조건에 맞지 않는 인물, 인물 대신 장르
        {"situation": 5, "action": "NONE", "pick": None},
        {"situation": 1, "action": "RECOMMEND", "pick": "P2"},
        {"situation": 2, "action": "RECOMMEND", "pick": "G1"},
    ],
)
def test_invalid_outputs_are_rejected(output):
    assert check_output(output, PERSON, decide(PERSON)) is None


def test_none_with_a_pick_is_rejected():
    assert check_output({"situation": 4, "action": "NONE", "pick": "G1"}, OPEN, decide(OPEN)) is None


def test_table_answer_is_accepted_and_situation_is_not_compared():
    judgment = check_output({"situation": 3, "action": "RECOMMEND", "pick": "P1"}, PERSON, decide(PERSON))
    assert (judgment.action, judgment.pick) == ("RECOMMEND", "P1")
    assert check_output({"situation": 2, "action": "RECOMMEND", "pick": "G1"}, GENRE, decide(GENRE))
    assert check_output({"situation": 2, "action": "RECOMMEND", "pick": "G2"}, GENRE, decide(GENRE)) is None
    assert check_output({"situation": 4, "action": "NONE", "pick": None}, GENRE, decide(GENRE)) is None


@pytest.mark.parametrize(
    "output",
    [
        {"situation": 4, "action": "NONE", "pick": None},
        {"situation": 2, "action": "RECOMMEND", "pick": "G1"},
        {"situation": 2, "action": "RECOMMEND", "pick": "G2"},
    ],
)
def test_open_case_accepts_the_llm_judgment(output):
    assert check_output(output, OPEN, decide(OPEN)) is not None


# ---- 인물의 동점 규칙 (2026-12-14 결정, ureka-docs#206)


def picked(result: Counts) -> tuple:
    verdict = decide(result)
    names = [result.candidate(key).name for key in verdict.allowed_keys]
    return verdict.situation, verdict.action, names


def test_the_strongest_person_wins():
    assert picked(counts(1, people=[("김가람", 2, 0), ("이도윤", 3, 1)])) == (1, "RECOMMEND", ["이도윤"])


def test_equal_interest_prefers_the_person_whose_works_were_opened():
    several = counts(1, people=[("김가람", 2, 0), ("이도윤", 1, 1), ("박서하", 1, 0)])
    assert picked(several) == (1, "RECOMMEND", ["이도윤"])


def test_equal_interest_and_works_prefers_the_more_recent_click():
    # 앞에 있는 인물이 더 최근에 눌렀다.
    assert picked(counts(0, people=[("김가람", 2, 1), ("이도윤", 2, 1)])) == (1, "RECOMMEND", ["김가람"])
    assert picked(counts(0, people=[("이도윤", 2, 1), ("김가람", 2, 1)])) == (1, "RECOMMEND", ["이도윤"])


def test_people_never_clicked_and_still_tied_are_not_recommended():
    # 누르지 않고 인물 화면에서만 연 인물끼리는 최근 순서를 알 수 없다.
    tied = counts(4, genre_counts=[("범죄", 2), ("액션", 2)], people=[("김가람", 0, 2), ("이도윤", 0, 2)])
    assert picked(tied) == (1, "NONE", [])


def test_tie_break_keeps_the_situation_with_a_genre():
    both = counts(4, genre_counts=[("스릴러", 3), ("범죄", 1)], people=[("김가람", 2, 0), ("이도윤", 2, 0)])
    assert picked(both) == (3, "RECOMMEND", ["김가람"])


def test_counting_takes_the_click_order_from_the_request():
    request = DwellJudgmentRequest.model_validate(
        {
            "openedContents": [opened(1, "PERSON", "30")],
            "clickedPeople": [{"personId": "20", "count": 2}, {"personId": "10", "count": 2}],
            "searchCount": 0,
        }
    )
    people = {"10": ("김가람", True), "20": ("이도윤", True), "30": ("박서하", True)}
    result = count(request, {}, people)
    assert {p.name: p.click_rank for p in result.people} == {"이도윤": 0, "김가람": 1, "박서하": None}
    assert "clickRank" not in json.dumps(result.llm_input())


# ---- 규칙 목록


def test_every_rule_has_an_eval_case():
    # 규칙을 더하면 그 규칙이 처음으로 맞는 평가 예시도 더한다.
    from app.table import RULES, Facts

    first = []
    for case in CASES["tableClear"] + CASES["tableOpen"]:
        facts = Facts.of(build_counts(case["input"]))
        first.append(next((rule.name for rule in RULES if rule.applies(facts)), None))
    assert {rule.name for rule in RULES} <= set(first)
