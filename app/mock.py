"""MOCK_MODE의 정해진 응답. content와 Gemini를 부르지 않는다.

chat과 frontend가 dev에서 두 갈래(말풍선을 띄움, 띄우지 않음)를 모두 시험할 수 있게 요청의 모양으로 고른다.
- 누른 인물이 있으면: 첫 번째 인물로 추천. 이름은 지어낸 값이다.
- 누른 인물이 없고 연 작품이 3편 이상이면: 장르 "스릴러"로 추천.
- 그 밖에는: 개입하지 않기.

인물로 추천할 때는 다른 관심사 버튼의 후보로 장르 "스릴러" 하나를 함께 준다. 장르로 추천할 때는 후보가 없다.
ALTERNATIVES_ENABLED가 꺼져 있으면 app/judge.py가 후보를 응답에 담지 않는다.
"""

from app.schemas import DwellJudgmentRequest

MOCK_MODEL_VERSION = "mock"
MOCK_PERSON_NAME = "모의 인물"
MOCK_GENRE_NAME = "스릴러"


def judge(request: DwellJudgmentRequest) -> dict:
    if request.clickedPeople:
        return {
            "action": "RECOMMEND",
            "keyword": {
                "type": "PERSON",
                "name": MOCK_PERSON_NAME,
                "personId": request.clickedPeople[0].personId,
            },
            "alternatives": [{"type": "GENRE", "name": MOCK_GENRE_NAME}],
        }
    if len(request.openedContents) >= 3:
        return {"action": "RECOMMEND", "keyword": {"type": "GENRE", "name": MOCK_GENRE_NAME}}
    return {"action": "NONE"}
