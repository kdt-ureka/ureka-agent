"""코드가 센 값으로 상황 구분표(이슈 121)의 어느 줄인지 정한다.

표가 행동과 후보를 하나로 정하면 LLM을 부르지 않고 표의 답을 쓴다(2026-12-11 결정, v04-base 평가 근거).
LLM은 표가 정하지 않은 경우에만 부른다. 숫자 기준은 임시값이며 사용성 테스트 뒤에 다시 본다.

판정은 아래쪽의 규칙 목록(RULES)을 위에서부터 적용해서 정한다. 목록의 순서가 곧 우선순위다.

| 상황 | 조건 | 행동 |
| ① | 한 인물에 대한 관심의 세기(누른 횟수 + 그 인물 화면에서 연 작품 수)가 2 이상이다 | 인물로 추천 |
| ② | 작품을 3편 이상 열었고, 한 장르가 그 절반 이상이며 2위보다 많다 | 장르로 추천 |
| ③ | ①과 ②가 모두 맞다 | 인물로 추천 |
| ④ | 3편 이상 열었지만 절반을 넘는 장르가 없다 | 개입하지 않기 |
| ⑤ | 연 작품이 2편 이하이고 누른 인물이 없다 | 개입하지 않기 |
| ⑥ | 검색은 3번 이상인데 연 작품이 1편 이하다 | 개입하지 않기 |

표가 정하지 않은 경우(이 파일이 정한 목록. 사용자 확인 전):
1. ①과 ⑥이 함께 맞다(인물은 좁혀졌는데 검색만 반복했다) → 두 줄의 행동이 다르다.
2. 2편 이하를 열었고 인물을 눌렀지만 ①과 ⑥의 어느 조건에도 맞지 않는다.

①·③에서 조건에 맞는 인물이 여러 명이면 LLM을 부르지 않고 아래 순서로 한 명을 정한다
(2026-12-14 결정, ureka-docs#206).
1. 관심의 세기가 가장 큰 인물
2. 인물 화면에서 작품을 더 많이 연 인물
3. 더 최근에 누른 인물(`clickedPeople`의 앞). 1·2가 같으면 누른 횟수도 같으므로 이 순서로 비교할 수 있다
4. 그래도 하나로 정해지지 않으면(누르지 않고 인물 화면에서만 연 인물끼리 같다) 개입하지 않는다

3편 이상 열었고 절반 이상인 장르가 있지만 1위가 둘 이상이면 LLM을 부르지 않고 아래 순서로 하나를 정한다
(2026-12-13 결정).
1. 검색 결과에서 들어간 작품이 더 많은 장르
2. 더 최근에 연 작품의 장르. 그 작품에 남은 장르가 모두 붙어 있으면 그 앞의 작품을 본다
3. 그래도 하나로 정해지지 않으면 개입하지 않는다(④)
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from app.counting import Counts

# 프롬프트(dwell-act-v0.5)의 "관심의 세기" 기준과 같은 값이어야 한다. 다르면 프롬프트대로 낸 답을 출력 검사가 버린다.
PERSON_MIN_INTEREST = 2
GENRE_MIN_OPENED = 3
FEW_OPENED_MAX = 2
SEARCH_ONLY_MIN_SEARCHES = 3
SEARCH_ONLY_MAX_OPENED = 1


@dataclass(frozen=True)
class Verdict:
    # 표가 행동을 정했는가. 거짓이면 LLM의 판단을 받아들인다.
    determined: bool
    # 표의 줄 번호(1~6). 표가 정하지 않았으면 None. ⑤와 ⑥이 함께 맞으면 ⑥을 적는다(행동은 같다).
    situation: int | None = None
    action: Literal["RECOMMEND", "NONE"] | None = None
    pick_type: Literal["PERSON", "GENRE"] | None = None
    # RECOMMEND일 때 표의 조건에 맞는 후보의 key. LLM의 pick은 이 가운데 하나여야 한다.
    allowed_keys: frozenset[str] = frozenset()

    @property
    def answers_alone(self) -> bool:
        """표만으로 답이 하나로 정해지는가. 참이면 LLM을 부르지 않는다.

        표가 정하지 않았으면(determined가 거짓) LLM을 부른다.
        """
        return self.determined and (self.action == "NONE" or len(self.allowed_keys) == 1)


UNDETERMINED = Verdict(determined=False)


def break_genre_tie(counts: Counts) -> str | None:
    """편수가 같은 1위 장르 가운데 하나를 정해 key를 돌려준다. 정할 근거가 없으면 None이다."""
    tied = [g for g in counts.genres if g.count == counts.genres[0].count]
    most_searched = max(g.opened_from_search for g in tied)
    left = {g.key for g in tied if g.opened_from_search == most_searched}
    for keys in reversed(counts.opened_in_order):
        if len(left) == 1:
            break
        left = left.intersection(keys) or left
    return left.pop() if len(left) == 1 else None


def break_person_tie(counts: Counts, keys: frozenset[str]) -> str | None:
    """조건에 맞는 인물 가운데 한 명을 정해 key를 돌려준다. 정할 근거가 없으면 None이다."""
    left = [p for p in counts.people if p.key in keys]
    for measure in (
        lambda p: p.click_count + p.opened_from_person_page,
        lambda p: p.opened_from_person_page,
    ):
        best = max(measure(p) for p in left)
        left = [p for p in left if measure(p) == best]
        if len(left) == 1:
            return left[0].key
    # 여기까지 같으면 누른 횟수도 같다. 누른 적이 없는 인물끼리는 최근 순서를 알 수 없다.
    if any(p.click_rank is None for p in left):
        return None
    return min(left, key=lambda p: p.click_rank).key


@dataclass(frozen=True)
class Facts:
    """규칙의 조건이 보는 값. 센 값에서 한 번만 계산한다."""

    # 관심의 세기가 기준 이상인 인물의 key
    people: frozenset[str]
    # 작품을 3편 이상 열었다
    enough_opened: bool
    # 1위 장르가 연 작품의 절반 이상이다("절반 이상"은 정수로 비교한다)
    top_is_half: bool
    # 1위 장르가 절반 이상이고 2위보다 많다(②)
    genre: bool
    # 검색은 많은데 연 작품이 거의 없다(⑥)
    search_only: bool
    # 2편 이하를 열었다
    few_opened: bool
    clicked_any_person: bool

    @classmethod
    def of(cls, counts: Counts) -> "Facts":
        top = counts.genres[0] if counts.genres else None
        second = counts.genres[1].count if len(counts.genres) > 1 else 0
        enough_opened = counts.opened_count >= GENRE_MIN_OPENED
        top_is_half = top is not None and top.count * 2 >= counts.opened_count
        return cls(
            people=frozenset(
                p.key
                for p in counts.people
                if p.click_count + p.opened_from_person_page >= PERSON_MIN_INTEREST
            ),
            enough_opened=enough_opened,
            top_is_half=top_is_half,
            genre=enough_opened and top_is_half and top.count > second,
            search_only=(
                counts.search_count >= SEARCH_ONLY_MIN_SEARCHES
                and counts.opened_count <= SEARCH_ONLY_MAX_OPENED
            ),
            few_opened=counts.opened_count <= FEW_OPENED_MAX,
            clicked_any_person=counts.clicked_any_person,
        )


# ---- 규칙의 결과. 판정을 하나로 정하지 못하면 개입하지 않기를 돌려준다.


def leave_to_llm(counts: Counts, facts: Facts) -> Verdict:
    return UNDETERMINED


def recommend_person(counts: Counts, facts: Facts) -> Verdict:
    situation = 3 if facts.genre else 1
    picked = break_person_tie(counts, facts.people)
    if picked is None:
        return Verdict(True, situation, "NONE")
    return Verdict(True, situation, "RECOMMEND", "PERSON", frozenset({picked}))


def recommend_top_genre(counts: Counts, facts: Facts) -> Verdict:
    return Verdict(True, 2, "RECOMMEND", "GENRE", frozenset({counts.genres[0].key}))


def recommend_tied_genre(counts: Counts, facts: Facts) -> Verdict:
    picked = break_genre_tie(counts) if facts.top_is_half else None
    if picked is None:
        return Verdict(True, 4, "NONE")
    return Verdict(True, 2, "RECOMMEND", "GENRE", frozenset({picked}))


def none(situation: int) -> Callable[[Counts, Facts], Verdict]:
    return lambda counts, facts: Verdict(True, situation, "NONE")


@dataclass(frozen=True)
class Rule:
    name: str
    applies: Callable[[Facts], bool]
    verdict: Callable[[Counts, Facts], Verdict]


# 위에서부터 차례로 보고, 처음으로 조건이 맞는 규칙의 결과를 쓴다. 순서가 곧 우선순위다.
# 규칙을 더할 때는 알맞은 자리에 한 줄을 넣고, tests/test_table.py와 eval/cases.json에 예시를 더한다.
RULES: tuple[Rule, ...] = (
    Rule(
        "①과 ⑥: 인물은 있지만 검색만 많이 했다 → LLM",
        lambda f: bool(f.people) and f.search_only,
        leave_to_llm,
    ),
    Rule("①·③: 인물로 추천(동점이면 인물 순서)", lambda f: bool(f.people), recommend_person),
    Rule("②: 한 장르가 뚜렷하다", lambda f: f.genre, recommend_top_genre),
    Rule(
        "②·④: 3편 이상, 1위 장르가 둘 이상이거나 절반 미만", lambda f: f.enough_opened, recommend_tied_genre
    ),
    Rule("⑥: 검색은 많은데 연 작품이 1편 이하", lambda f: f.search_only, none(6)),
    Rule(
        "⑤: 2편 이하를 열었고 누른 인물이 없다", lambda f: f.few_opened and not f.clicked_any_person, none(5)
    ),
)


def decide(counts: Counts) -> Verdict:
    """RULES를 위에서부터 적용한다. 맞는 규칙이 없으면 LLM이 판단한다."""
    facts = Facts.of(counts)
    for rule in RULES:
        if rule.applies(facts):
            return rule.verdict(counts, facts)
    return UNDETERMINED
