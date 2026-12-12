"""공통 설정: 환경변수와 LLM 인스턴스 (Google Gemini, GEMINI_API_KEY 사용).

LLM 장애 대비:
  기본 모델(LLM_MODEL) 재시도(SDK 지수 백오프, LLM_RETRIES회)
  → 그래도 실패했고 그 원인이 503(서버 과부하·일시 불가)일 때만 예비 모델(FALLBACK_MODEL)로 전환
  그 밖의 오류(400 잘못된 요청, 401/403 인증, 404 모델 없음, 429 한도 초과, 타임아웃 등)는 예비 모델로 넘기지 않고 그대로 실패.
  FALLBACK_MODEL 을 비우면 예비 모델 없이 기본 모델만 사용.
  최종 실패 시 사용자 화면에는 user_error_message(e) 의 안내 문구만 보여 주고, 원본 오류는 운영자용으로만 남긴다.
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


def _error_chain(e: BaseException | None, depth: int = 5):
    """예외와 그 원인(__cause__/__context__)을 최대 depth 단계까지 차례로 돌려준다.
    langchain 은 Gemini 오류(google.genai APIError)를 ChatGoogleGenerativeAIError 로 감싸서 던지므로 원인까지 봐야 한다."""
    for _ in range(depth):
        if e is None:
            return
        yield e
        e = e.__cause__ or e.__context__


def error_code(e: BaseException | None) -> int | None:
    """예외 체인에서 처음 발견한 HTTP 오류 코드 (.code 또는 .status_code). 없으면 None."""
    for err in _error_chain(e):
        for attr in ("code", "status_code"):
            v = getattr(err, attr, None)
            if isinstance(v, int) and not isinstance(v, bool):
                return v
    return None


def is_503(e: BaseException | None) -> bool:
    """503(Service Unavailable) 오류인지. langchain 이 감싼 예외도 원인(__cause__)까지 따라가 확인한다.
    Gemini 는 503 을 GoogleAPIError(ServerError) 로 던지고 .code 에 503 을 담는다."""
    return any(503 in (getattr(err, "code", None), getattr(err, "status_code", None)) for err in _error_chain(e))


# 사용자 화면용 안내 문구 (원본 오류 내용은 넣지 않는다 — 원본은 운영자용 상세 영역·trace 로그에만)
ERROR_MESSAGES = {
    "busy": "AI 서버가 일시적으로 혼잡해 응답을 받지 못했어요. 1~2분 뒤 다시 요청해 주세요.",
    "quota": "AI 사용 한도를 초과했어요. 잠시 뒤 다시 시도하고, 계속되면 관리자에게 API 할당량 확인을 요청해 주세요.",
    "auth": "AI 서비스 인증에 실패했어요. 관리자에게 API 키 설정 확인을 요청해 주세요.",
    "model": "설정된 AI 모델을 찾을 수 없어요. 관리자에게 모델 설정(LLM_MODEL) 확인을 요청해 주세요.",
    "timeout": "AI 응답이 너무 오래 걸려 중단했어요. 잠시 뒤 다시 시도해 주세요.",
    "other": "요청을 처리하는 중 문제가 생겼어요. 같은 문제가 반복되면 관리자에게 알려주세요.",
}


def error_kind(e: BaseException | None) -> str:
    """예외 → 안내 문구 종류 (ERROR_MESSAGES 의 키)."""
    code = error_code(e)
    chain = list(_error_chain(e))
    text = " ".join(str(err) for err in chain)
    if code == 429:
        return "quota"
    if code in (401, 403) or "API_KEY_INVALID" in text or "GEMINI_API_KEY" in text:
        return "auth"  # Gemini 는 잘못된 API 키를 400 + API_KEY_INVALID 로 돌려준다
    if code == 404:
        return "model"
    if code == 504 or any("Timeout" in type(err).__name__ or "DeadlineExceeded" in type(err).__name__
                          or isinstance(err, TimeoutError) for err in chain):
        return "timeout"
    if code in (500, 502, 503):
        return "busy"
    return "other"


def user_error_message(e: BaseException | None) -> str:
    """사용자에게 보여 줄 오류 안내 (503 혼잡 / 429 한도 / 인증 / 모델 없음 / 타임아웃 / 그 밖)."""
    return ERROR_MESSAGES[error_kind(e)]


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
