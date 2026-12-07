"""[2단계] 분석 + 리포트 초안 작성 Agent  — 담당: 팀장

원칙: 숫자 계산은 코드(compute_metrics), 해석·문장화는 LLM(write_draft).
검증 단계에서 'revise'로 돌아오면 verification.feedback 을 반영해 재작성합니다.
"""
import json

from langchain_core.prompts import ChatPromptTemplate

from src.config import get_llm
from src.state import ReportState


def compute_metrics(state: ReportState) -> dict:
    """내부/외부 데이터로 지표와 교차분석 결과를 계산 (LLM 사용 X)."""
    internal = state.get("internal_data", {})
    external = state.get("external_data", {})
    # TODO: 매출 추이, 인기/비인기 아이템, 트렌드 키워드 ↔ 보유 아이템 매칭 등
    return {
        "internal": internal,
        "external": external,
        "cross_insights": [],
    }


DRAFT_PROMPT = ChatPromptTemplate.from_messages([
    ("system",
     "당신은 캐릭터 꾸미기 앱의 서비스 운영 분석가입니다. "
     "주어진 분석 결과만 근거로 운영자를 위한 마크다운 리포트를 작성하세요. "
     "숫자는 입력값을 그대로 사용하고, 외부 트렌드는 출처를 표기하세요. "
     "데이터에 없는 내용은 추측하지 마세요.\n\n"
     "구성: 1) 요약 2) 매출/결제 분석 3) 아이템(옷) 이용 분석 "
     "4) 외부 트렌드·인기 캐릭터 5) 운영 제안 6) 주의사항(저작권/라이선스 등)"),
    ("human",
     "요청: {request}\n\n분석 결과(JSON):\n{analysis}\n\n"
     "이전 검증 피드백(있으면 반영):\n{feedback}"),
])


def write_draft(analysis: dict, request: str, feedback: list[str]) -> str:
    chain = DRAFT_PROMPT | get_llm()
    result = chain.invoke({
        "request": request,
        "analysis": json.dumps(analysis, ensure_ascii=False, indent=2),
        "feedback": "\n".join(f"- {f}" for f in feedback) or "없음",
    })
    return result.content


def analyze(state: ReportState) -> dict:
    analysis = compute_metrics(state)
    feedback = state.get("verification", {}).get("feedback", [])
    draft = write_draft(analysis, state.get("request", ""), feedback)
    return {"analysis": analysis, "draft": draft}
