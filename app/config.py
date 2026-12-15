from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """환경변수 → 설정. 값은 저장소 루트 .env(커밋하지 않음)나 실행 환경에서 읽는다.

    이름은 이미지 계약(체류시간 Agent, ureka-docs#121)과 chat·recommend에서 쓰는 이름을 따른다.
    """

    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[1] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    service_name: str = "ureka-agent"

    # 시크릿 3개. 비어 있어도 기동되고 /readyz는 정상이다.
    # - 내부 토큰이 비어 있으면 판단 요청은 모두 401이다.
    # - 지표 토큰이 비어 있으면 지표 요청은 모두 401이다.
    # - Gemini 키가 비어 있으면 실제 모드의 판단은 LLM_FAILED로 개입하지 않는다.
    gemini_api_key: SecretStr = SecretStr("")
    internal_service_token: SecretStr = SecretStr("")
    agent_metrics_token: SecretStr = SecretStr("")

    content_base_url: str = "http://content:8080"

    # 중단 스위치. 꺼져 있으면 content와 Gemini를 부르지 않고 action NONE, reasonCode DISABLED를 돌려준다.
    # 꺼 둔 채로 배포하고, 확인한 뒤 켠다.
    agent_enabled: bool = False
    # 켜져 있으면 content와 Gemini를 부르지 않고 정해진 응답을 준다(app/mock.py).
    mock_mode: bool = True
    # 다른 관심사 버튼의 후보(alternatives)를 응답에 담는다(ureka-docs#204).
    # 이 필드를 모르는 chat은 응답 전체를 NONE으로 처리한다. 새 수신기를 가진 chat이 배포된 뒤에 켠다.
    alternatives_enabled: bool = False

    generation_model: str = "gemini-3.1-flash-lite"
    # Gemini 시도 횟수(첫 호출 포함). 계약의 "기본 최대 3회·설정 최대 4회". 내부 마감 안에서만 다시 부른다.
    max_attempts: int = Field(default=3, ge=1, le=4)
    retry_base_delay: float = Field(default=0.25, ge=0, le=1.0)
    # 판단 한 번의 내부 마감(초). content 조회와 Gemini 호출·재시도가 모두 이 안에 들어간다.
    # chat이 기다리는 시간은 5초(임시)다.
    judge_timeout_seconds: float = Field(default=4.5, gt=0, le=5.0, allow_inf_nan=False)
    # 파드 하나가 하루(KST)에 부를 수 있는 Gemini 호출의 총 상한. 넘으면 부르지 않고 개입하지 않는다.
    gemini_daily_call_limit: int = Field(default=200, ge=0, le=1_000_000)

    api_docs_enabled: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
