# ureka-agent

Ureka 체류시간 Agent의 판단 서비스다 (Python 3.12, FastAPI, 포트 8080).

회원이 탐색 화면에 7분 머무르면 chat이 이번 방문의 기록을 이 서비스에 보낸다. 이 서비스는 "추천하기"와 "개입하지 않기" 가운데 하나를 정하고, 추천하기이면 키워드(인물 하나 또는 장르 하나)를 돌려준다. 작품은 고르지 않는다. 작품 선택과 추천 이유는 recommend가 맡는다.

계약은 ureka-docs의 `api/체류시간_agent_계약_초안.md`(이슈 kdt-ureka/ureka-docs#121)와 API 명세서의 INT-AGENT-001이다. 이 문서와 계약이 다르면 계약을 따른다.

## 엔드포인트

| 경로 | 용도 | 인증 |
|---|---|---|
| `GET /healthz` | 살아 있는지 | 없음 |
| `GET /readyz` | 요청을 받을 준비가 되었는지. 앱 자신만 본다 | 없음 |
| `GET /internal/bootstrap` | 서비스 이름과 실행 정보(고정 값) | 없음 |
| `GET /internal/v1/metrics` | 지표 | `Authorization: Bearer <AGENT_METRICS_TOKEN>` |
| `POST /internal/v1/dwell-judgments` | 판단 요청 (INT-AGENT-001) | `X-Internal-Token` |

`/internal/**`는 외부 Ingress에 노출하지 않는다.

## 판단의 순서

1. `X-Internal-Token` 확인 (틀리면 401)
2. 요청 형식 검사 (틀리면 400)
3. 중단 스위치 확인 (`AGENT_ENABLED=false`이면 `NONE`, `DISABLED`)
4. content 조회: 열어 본 작품의 장르(`GET /api/content/v1/contents/{contentId}`), 누른 인물의 이름(`GET /internal/v1/people`)
5. 코드가 값을 센다 (장르별 편수, 인물별 누른 횟수와 인물 화면에서 연 편수)
6. 센 값으로 상황 구분표의 어느 줄인지 정한다 (`app/table.py`). 1위 장르가 둘 이상이면 검색 결과에서 들어간 편수, 최근에 연 순서로 하나를 정한다. 조건에 맞는 인물이 여럿이면 관심의 세기, 인물 화면에서 연 편수, 최근에 누른 순서로 한 명을 정한다. 끝까지 같으면 개입하지 않는다
7. 표가 답을 하나로 정하지 못했을 때만 Gemini를 한 번 부른다. 입력은 센 값이고, 출력은 상황 번호·행동·후보의 번호다
8. 출력을 검사한다. 표가 분명히 답하는 경우에는 표와 같아야 한다
9. 키워드 글자는 코드가 후보의 번호로 찾아서 붙인다
10. 추천하기이면 다른 관심사 버튼의 후보를 코드로 정해 `alternatives`에 최대 2개까지 담는다 (`app/alternatives.py`). `ALTERNATIVES_ENABLED=true`일 때만 담고, 후보가 없으면 필드를 생략한다

유효한 요청인데 판단을 마치지 못하면 200과 `action: NONE`을 돌려주고 이유를 `reasonCode`에 담는다.

| `reasonCode` | 뜻 |
|---|---|
| `JUDGED` | 판단을 마쳤다 |
| `DISABLED` | 중단 스위치가 꺼져 있다 |
| `CALL_LIMIT_EXCEEDED` | 파드의 하루 Gemini 호출 상한을 넘었다 |
| `CONTENT_FAILED` | content 조회가 실패했다 |
| `LLM_RATE_LIMITED` | Gemini가 429를 돌려줬다 |
| `LLM_FAILED` | Gemini 호출이 실패했거나 내부 마감을 넘겼다 |
| `INVALID_OUTPUT` | Gemini의 출력이 검사를 통과하지 못했다 |

## 환경변수

값은 `.env.example`을 `.env`로 복사해서 넣는다. 실제 값은 Git에 넣지 않는다.

| 이름 | 기본값 | 용도 |
|---|---|---|
| `GEMINI_API_KEY` | (없음) | Gemini 호출. 없어도 기동되고 `/readyz`는 정상이다 |
| `INTERNAL_SERVICE_TOKEN` | (없음) | chat이 보낸 `X-Internal-Token`을 확인하고, content의 내부 API를 부를 때 보낸다 |
| `AGENT_METRICS_TOKEN` | (없음) | 지표 엔드포인트의 Bearer 토큰 |
| `CONTENT_BASE_URL` | `http://content:8080` | content 주소 |
| `AGENT_ENABLED` | `false` | 중단 스위치. 꺼 둔 채로 배포하고, 확인한 뒤 켠다 |
| `MOCK_MODE` | `true` | 켜져 있으면 content와 Gemini를 부르지 않고 정해진 응답을 준다 |
| `ALTERNATIVES_ENABLED` | `false` | 다른 관심사 버튼의 후보(`alternatives`)를 응답에 담는다. 이 필드를 받는 chat이 배포되고 프런트가 준비된 뒤에 켠다. 먼저 켜면 chat이 추천을 모두 `NONE`으로 처리한다 |
| `GENERATION_MODEL` | `gemini-3.1-flash-lite` | 판단에 쓰는 모델 |
| `MAX_ATTEMPTS` | `3` (1~4) | Gemini 시도 횟수. 내부 마감 안에서만 다시 부른다 |
| `JUDGE_TIMEOUT_SECONDS` | `4.5` | 판단 한 번의 내부 마감. chat은 5초를 기다린다 |
| `GEMINI_DAILY_CALL_LIMIT` | `200` | 파드 하나가 하루(KST)에 부를 수 있는 Gemini 호출의 총 상한 |
| `API_DOCS_ENABLED` | `false` | Swagger 화면 |

`MOCK_MODE=true`의 응답: 누른 인물이 있으면 그 인물로 추천(이름은 "모의 인물"), 없고 연 작품이 3편 이상이면 장르 "스릴러"로 추천, 그 밖에는 개입하지 않기다. `ALTERNATIVES_ENABLED=true`이면 인물로 추천할 때 다른 관심사 후보로 장르 "스릴러"를 함께 준다.

## 실행과 검사

```sh
# Docker (빌드 중에 ruff check, ruff format --check, pytest를 돌린다)
docker build -t ureka-agent:local .
docker run --rm -p 8080:8080 --env-file .env ureka-agent:local

# 가상 환경
python3.12 -m venv .venv && source .venv/bin/activate
python -m pip install --require-hashes -r requirements-dev.txt
python -m ruff check .
python -m ruff format --check .
python -m pytest -q
```

의존성을 바꾸면 `pyproject.toml`을 고친 뒤 두 파일을 다시 만든다.

```sh
pip-compile --generate-hashes --output-file=requirements.txt pyproject.toml
pip-compile --constraint=requirements.txt --extra=dev --generate-hashes --output-file=requirements-dev.txt pyproject.toml
```

## 프롬프트와 평가

- 프롬프트는 `app/prompts/`에 버전별 파일로 둔다. 지금은 `dwell-act-v0.5`다(표가 정하지 않은 경우만 다룬다). 버전의 기록은 `app/prompts/README.md`에 있다. 본문을 고치면 새 버전 파일을 만든다.
- 합성 평가 예시와 실행 방법은 `eval/README.md`에 있다.
- Langfuse는 아직 붙이지 않았다. 프롬프트 버전끼리는 `eval/results/`의 결과 파일과 `python -m eval.compare`로 비교한다. 서버 이미지에는 Langfuse를 넣지 않는다.

## 임시 규칙

아래는 아직 정해지지 않아 임시로 둔 규칙이다. 코드의 주석에도 "임시"라고 적었다.

- 장르 편수는 content 상세의 `genreNames`로 센다. TV에서 둘을 묶은 장르는 앞의 이름 하나로 센다 (`app/genres.py`)
- 한 번의 판단에서 최근에 연 20편까지만 조회하고 센다 (`app/counting.py`)
- content 조회에 쓸 수 있는 시간은 2초다 (`app/judge.py`)
- 하루 호출 상한의 하루는 KST 자정에 바뀌고, 재시도한 호출도 센다 (`app/limits.py`)
- 표가 분명히 답하는 경우에도 Gemini를 부른다 (`app/judge.py`)
- "표가 정하지 않은 경우"의 목록 (`app/table.py`)
