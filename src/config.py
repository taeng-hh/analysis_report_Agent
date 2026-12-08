"""공통 설정: 환경변수와 LLM 인스턴스."""
import os

from dotenv import load_dotenv
from langchain_anthropic import ChatAnthropic

load_dotenv()

LLM_MODEL = os.getenv("LLM_MODEL", "claude-sonnet-5-5")
MAX_REVISIONS = int(os.getenv("MAX_REVISIONS", "3"))
DATABASE_URL = os.getenv("DATABASE_URL", "")


def get_llm(**kwargs) -> ChatAnthropic:
    return ChatAnthropic(model=LLM_MODEL, **kwargs)
