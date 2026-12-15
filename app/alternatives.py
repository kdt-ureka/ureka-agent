"""다른 관심사 버튼의 후보(alternatives)를 정한다(2026-12-14 결정, ureka-docs#204).

첫 추천의 키워드 말고, 이번 방문에서 관심을 보인 다른 장르나 인물을 최대 2개까지 순서대로 고른다.
코드만으로 정한다. LLM이 키워드를 고른 경우에도 후보는 여기서 정한다.

- 인물: 관심의 세기(누른 횟수 + 그 인물 화면에서 연 작품 수)가 2 이상
- 장르: 연 작품이 2편 이상
- 인물을 장르보다 앞에 둔다. 같은 종류 안에서는 값이 큰 쪽이 앞이다
- 값이 같을 때의 순서는 첫 추천의 동점 규칙(app/table.py)과 같다
- 그 순서로도 앞뒤를 정할 수 없는 후보는 모두 뺀다. 첫 추천은 그대로 한다
"""

from collections import Counter

from app.counting import Counts, GenreCount, PersonCount
from app.table import PERSON_MIN_INTEREST

GENRE_MIN_WORKS = 2
MAX_ALTERNATIVES = 2


def person_order(person: PersonCount) -> tuple:
    """작을수록 앞이다. 관심의 세기 → 인물 화면에서 연 작품 수 → 최근에 누른 순서(click_rank)."""
    interest = person.click_count + person.opened_from_person_page
    # 앞의 두 값이 같으면 누른 횟수도 같다. 그래서 누르지 않은 인물(None)은 누르지 않은 인물끼리만 비교한다.
    rank = -1 if person.click_rank is None else person.click_rank
    return (-interest, -person.opened_from_person_page, rank)


def genre_order(genre: GenreCount, counts: Counts) -> tuple:
    """작을수록 앞이다. 연 작품 수 → 검색 결과에서 연 작품 수 → 최근에 연 작품의 장르.

    최근 순서는 마지막에 연 작품부터 그 장르가 붙었는지를 차례로 비교한다. 모든 작품에 똑같이 붙은 장르끼리만 같아진다.
    """
    recency = tuple(genre.key not in keys for keys in reversed(counts.opened_in_order))
    return (-genre.count, -genre.opened_from_search, recency)


def in_order(orders: dict[str, tuple]) -> list[str]:
    """순서대로 놓은 key. 순서가 같은 후보가 둘 이상이면 그 후보를 모두 뺀다."""
    same = Counter(orders.values())
    return sorted((key for key, order in orders.items() if same[order] == 1), key=orders.__getitem__)


def choose(counts: Counts, keyword_key: str) -> list[str]:
    """버튼으로 보여 줄 후보의 key. 첫 추천의 키워드는 빼고 비교한다."""
    people = {
        p.key: person_order(p)
        for p in counts.people
        if p.key != keyword_key and p.click_count + p.opened_from_person_page >= PERSON_MIN_INTEREST
    }
    genres = {
        g.key: genre_order(g, counts)
        for g in counts.genres
        if g.key != keyword_key and g.count >= GENRE_MIN_WORKS
    }
    return (in_order(people) + in_order(genres))[:MAX_ALTERNATIVES]
