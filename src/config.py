"""공통 설정: 환경변수와 LLM 인스턴스 (Google Gemini, GEMINI_API_KEY 사용)."""
import os

from dotenv import load_dotenv
from langchain_core.language_models.chat_models import BaseChatModel

load_dotenv()

LLM_MODEL = os.getenv("LLM_MODEL", "gemini-3.5-flash-lite")
MAX_REVISIONS = int(os.getenv("MAX_REVISIONS", "3"))
DATABASE_URL = os.getenv("DATABASE_URL", "")


def get_llm(**kwargs) -> BaseChatModel:
    from langchain_google_genai import ChatGoogleGenerativeAI
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError(".env 에 GEMINI_API_KEY 를 설정하세요 (.env.example 참고)")
    return ChatGoogleGenerativeAI(model=LLM_MODEL, api_key=api_key, **kwargs)
