"""content의 장르 이름을 recommend가 지원하는 23개 장르 이름으로 바꾸는 대응표.

대응표는 이 서비스가 갖는다(2026-12-11 결정). chat은 받은 장르 키워드를 바꾸지 않고 쓴다.

- 23개 이름: ureka-recommend `app/genres.py`의 COMMON_GENRES (a80a1c8, 2026-12-09)
- content의 이름: 작품 상세(API-CONTENT-002)의 genreNames. ureka-content `ContentRepository.GENRE_NAMES_KO`의
  27개 이름이다(2510bcc, 2026-12-11). 상세 응답에는 TMDB 장르 번호가 없어서 이름으로 대응한다.

임시 규칙(2026-12-11, 사용자 확인 전):
- 장르 편수는 genreNames로 센다. genreIds(화면 선택지)는 쓰지 않는다.
- TV에서 둘을 묶은 장르는 앞의 이름 하나로 센다("SF & 판타지" → SF). 둘 다에 세면 TV 작품만 본 방문에서
  두 장르가 늘 같은 수가 되어 "2위보다 많다"를 채울 수 없다.
- 대응표에 없는 이름(content가 한국어 이름을 모르는 장르)은 세지 않는다.
"""

COMMON_GENRES = (
    "SF",
    "TV 영화",
    "가족",
    "공포",
    "다큐멘터리",
    "드라마",
    "로맨스",
    "모험",
    "미스터리",
    "범죄",
    "서부",
    "스릴러",
    "애니메이션",
    "액션",
    "역사",
    "음악",
    "전쟁",
    "코미디",
    "판타지",
    "리얼리티",
    "토크쇼",
    "뉴스",
    "어린이",
)

# content에만 있는 이름 → 23개 이름. 이름이 같은 장르(영화 장르 19개, 뉴스, 리얼리티)는 적지 않는다.
TV_NAME_MAP = {
    "액션 & 어드벤처": "액션",  # 임시: 묶인 장르는 앞의 이름
    "SF & 판타지": "SF",  # 임시: 묶인 장르는 앞의 이름
    "전쟁 & 정치": "전쟁",  # 임시: 묶인 장르는 앞의 이름
    "연속극": "드라마",  # recommend가 TV 10766을 드라마로 본다
    "키즈": "어린이",
    "토크": "토크쇼",
}

# 장르 기준에서 빼는 이름. 전체 작품의 45.4%가 드라마여서 아무 작품이나 열어도 1위가 되기 쉽다(이슈 121).
EXCLUDED_GENRES = frozenset({"드라마"})


def to_common(content_genre_name: str) -> str | None:
    """content의 장르 이름 하나를 23개 이름으로 바꾼다. 셀 수 없는 이름이면 None."""
    name = TV_NAME_MAP.get(content_genre_name, content_genre_name)
    if name not in COMMON_GENRES or name in EXCLUDED_GENRES:
        return None
    return name


def countable_genres(content_genre_names: list[str]) -> list[str]:
    """작품 하나의 genreNames에서 셀 장르 이름. 한 작품 안에서 같은 이름은 한 번만 센다."""
    seen: list[str] = []
    for raw in content_genre_names:
        name = to_common(raw)
        if name is not None and name not in seen:
            seen.append(name)
    return seen
