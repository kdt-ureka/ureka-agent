# 합성 평가 예시

`cases.json`에 예시가 두 묶음으로 있다. 입력은 코드가 센 값이고, 인물 이름은 지어낸 값이다.

| 묶음 | 내용 | 채점 |
|---|---|---|
| `tableClear` | 상황 구분표가 분명히 답하는 경우 | 정답이 하나다. LLM의 출력이 검사를 통과하고 정답과 같은지 센다 |
| `tableOpen` | 표가 정하지 않은 경우 | 정답이 없다. LLM의 출력을 적어 두고 사람이 본다 |

```sh
# Gemini를 부르지 않는다. 표 판정(app/table.py)이 예시의 정답과 같은지만 본다
python -m eval.run --dry-run

# 예시마다 Gemini를 한 번 부른다(유료 호출). GEMINI_API_KEY는 .env에서 읽는다
python -m eval.run
```

- 분당 한도를 recommend와 함께 쓴다. 추천 시험과 겹치지 않게 돌린다.
- 결과는 `eval/results/`에 남는다. Git에 넣지 않는다.
- `tableClear`의 정답과 표 판정이 같은지는 `tests/test_table.py`가 늘 확인한다.
- 이 폴더는 서버 이미지에 들어가지 않는다.
