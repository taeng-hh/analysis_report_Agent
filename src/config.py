"""공통 설정: 환경변수와 LLM 인스턴스 (Google Gemini, GEMINI_API_KEY 사용).

LLM 장애 대비:
  기본 모델(LLM_MODEL) 재시도(SDK 지수 백오프, LLM_RETRIES회)
  → 그래도 실패했고 그 원인이 503(서버 과부하·일시 불가)일 때만 예비 모델(FALLBACK_MODEL)로 전환
  그 밖의 오류(400 잘못된 요청, 401/403 인증, 404 모델 없음, 429 한도 초과, 타임아웃 등)는 예비 모델로 넘기지 않고 그대로 실패.
  FALLBACK_MODEL 을 비우면 예비 모델 없이 기본 모델만 사용.
"""
import logging
import os

from dotenv import load_dotenv
from langchain_core.runnables import Runnable

load_dotenv()

LLM_MODEL = os.getenv("LLM_MODEL", "gemini-3.5-flash-lite")
FALLBACK_MODEL = os.getenv("FALLBACK_MODEL", "gemini-3-flash-preview")
LLM_RETRIES = int(os.getenv("LLM_RETRIES", "3"))         # 모델별 최대 시도 횟수 (SDK 내부 지수 백오프)
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "180"))     # 호출 1회 타임아웃 초 (무한 대기 방지)
MAX_REVISIONS = int(os.getenv("MAX_REVISIONS", "3"))
DATABASE_URL = os.getenv("DATABASE_URL", "")

logger = logging.getLogger(__name__)


def is_503(e: BaseException | None) -> bool:
    """503(Service Unavailable) 오류인지. langchain 이 감싼 예외도 원인(__cause__)까지 따라가 확인한다.
    Gemini 는 503 을 GoogleAPIError(ServerError) 로 던지고 .code 에 503 을 담는다."""
    for _ in range(5):
        if e is None:
            return False
        if 503 in (getattr(e, "code", None), getattr(e, "status_code", None)):
            return True
        e = e.__cause__ or e.__context__
    return False


class FallbackOn503(Runnable):
    """기본 모델이 503 으로 실패했을 때만 예비 모델로 다시 호출한다.
    `PROMPT | llm` 체인과 `llm.with_structured_output(Schema)` 둘 다 지원."""

    def __init__(self, primary: Runnable, fallback: Runnable, fallback_model: str):
        self.primary, self.fallback, self.fallback_model = primary, fallback, fallback_model

    def with_structured_output(self, schema, **kwargs):
        return FallbackOn503(self.primary.with_structured_output(schema, **kwargs),
                             self.fallback.with_structured_output(schema, **kwargs), self.fallback_model)

    def invoke(self, input, config=None, **kwargs):
        try:
            return self.primary.invoke(input, config, **kwargs)
        except Exception as e:
            if not is_503(e):
                raise
            logger.warning("기본 모델 503 → 예비 모델 %s 로 전환", self.fallback_model)
            return self.fallback.invoke(input, config, **kwargs)


def get_llm(**kwargs) -> Runnable:
    """기본 모델 (+ 503 일 때만 예비 모델). `PROMPT | get_llm()` 과 `.with_structured_output()` 둘 다 사용 가능."""
    from langchain_google_genai import ChatGoogleGenerativeAI
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError(".env 에 GEMINI_API_KEY 를 설정하세요 (.env.example 참고)")

    def make(model: str) -> ChatGoogleGenerativeAI:
        return ChatGoogleGenerativeAI(model=model, api_key=api_key, timeout=LLM_TIMEOUT,
                                      max_retries=LLM_RETRIES, **kwargs)

    primary = make(LLM_MODEL)
    if not FALLBACK_MODEL or FALLBACK_MODEL == LLM_MODEL:
        return primary
    return FallbackOn503(primary, make(FALLBACK_MODEL), FALLBACK_MODEL)
