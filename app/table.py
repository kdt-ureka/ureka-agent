"""코드가 센 값으로 상황 구분표(이슈 121)의 어느 줄인지 정한다.

표가 행동과 후보를 하나로 정하면 LLM을 부르지 않고 표의 답을 쓴다(2026-12-11 결정, v04-base 평가 근거).
LLM은 표가 정하지 않은 경우에만 부른다. 숫자 기준은 임시값이며 사용성 테스트 뒤에 다시 본다.

| 상황 | 조건 | 행동 |
| ① | 한 인물에 대한 관심의 세기(누른 횟수 + 그 인물 화면에서 연 작품 수)가 2 이상이다 | 인물로 추천 |
| ② | 작품을 3편 이상 열었고, 한 장르가 그 절반 이상이며 2위보다 많다 | 장르로 추천 |
| ③ | ①과 ②가 모두 맞다 | 인물로 추천 |
| ④ | 3편 이상 열었지만 절반을 넘는 장르가 없다 | 개입하지 않기 |
| ⑤ | 연 작품이 2편 이하이고 누른 인물이 없다 | 개입하지 않기 |
| ⑥ | 검색은 3번 이상인데 연 작품이 1편 이하다 | 개입하지 않기 |

표가 정하지 않은 경우(이 파일이 정한 목록. 사용자 확인 전):
1. ①·③에서 조건에 맞는 인물이 여러 명이다 → 인물로 추천하는 것은 표가 정하고, 누구인지는 LLM이 고른다.
2. ①과 ⑥이 함께 맞다(인물은 좁혀졌는데 검색만 반복했다) → 두 줄의 행동이 다르다.
3. 2편 이하를 열었고 인물을 눌렀지만 ①과 ⑥의 어느 조건에도 맞지 않는다.

3편 이상 열었고 절반 이상인 장르가 있지만 1위가 둘 이상이면 LLM을 부르지 않고 아래 순서로 하나를 정한다
(2026-12-13, 2026-12-14 결정).
1. 검색 결과에서 들어간 작품이 더 많은 장르
2. 더 최근에 연 작품의 장르. 그 작품에 남은 장르가 모두 붙어 있으면 그 앞의 작품을 본다
3. 그래도 남은 장르가 둘 이상이고 그 안에 애니메이션이 있으면 애니메이션
4. 그래도 하나로 정해지지 않으면 개입하지 않는다(④)
"""

from dataclasses import dataclass
from typing import Literal

from app.counting import Counts

# 프롬프트(dwell-act-v0.5)의 "관심의 세기" 기준과 같은 값이어야 한다. 다르면 프롬프트대로 낸 답을 출력 검사가 버린다.
PERSON_MIN_INTEREST = 2
GENRE_MIN_OPENED = 3
FEW_OPENED_MAX = 2
SEARCH_ONLY_MIN_SEARCHES = 3
SEARCH_ONLY_MAX_OPENED = 1
# 모든 작품에 같은 장르들이 붙어 편수와 순서로 가릴 수 없을 때 먼저 고르는 장르.
TIE_LAST_RESORT_GENRE = "애니메이션"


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

        표가 "인물로 추천"이라고 정해도 조건에 맞는 인물이 여럿이면 누구인지는 LLM이 고른다.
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
    if len(left) > 1:
        left = {g.key for g in tied if g.key in left and g.name == TIE_LAST_RESORT_GENRE}
    return left.pop() if left else None


def decide(counts: Counts) -> Verdict:
    people = frozenset(
        p.key for p in counts.people if p.click_count + p.opened_from_person_page >= PERSON_MIN_INTEREST
    )
    top = counts.genres[0] if counts.genres else None
    second = counts.genres[1].count if len(counts.genres) > 1 else 0
    enough_opened = counts.opened_count >= GENRE_MIN_OPENED
    # "절반 이상"은 정수로 비교한다.
    top_is_half = top is not None and top.count * 2 >= counts.opened_count
    genre = enough_opened and top_is_half and top.count > second
    search_only = (
        counts.search_count >= SEARCH_ONLY_MIN_SEARCHES and counts.opened_count <= SEARCH_ONLY_MAX_OPENED
    )

    if people:
        if search_only:
            return UNDETERMINED
        return Verdict(True, 3 if genre else 1, "RECOMMEND", "PERSON", people)
    if genre:
        return Verdict(True, 2, "RECOMMEND", "GENRE", frozenset({top.key}))
    if enough_opened:
        picked = break_genre_tie(counts) if top_is_half else None
        if picked is not None:
            return Verdict(True, 2, "RECOMMEND", "GENRE", frozenset({picked}))
        return Verdict(True, 4, "NONE")
    if search_only:
        return Verdict(True, 6, "NONE")
    if counts.opened_count <= FEW_OPENED_MAX and not counts.clicked_any_person:
        return Verdict(True, 5, "NONE")
    return UNDETERMINED
