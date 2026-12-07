"""[3단계] 검증 + 최종본 출력 Agent  — 담당: (팀원 이름)

- verify: 초안을 검증하고 다음 경로(pass / revise / need_data) 결정
- finalize: 최종 리포트 생성
"""
from typing import Literal

from pydantic import BaseModel, Field

from src.config import get_llm
from src.state import ReportState


class VerificationOutput(BaseModel):
    passed: bool = Field(description="리포트가 기준을 모두 충족하는지")
    route: Literal["pass", "revise", "need_data"] = Field(
        description="pass=통과, revise=초안 수정 필요, need_data=데이터 부족")
    feedback: list[str] = Field(description="구체적인 수정 요청 목록")


VERIFY_INSTRUCTIONS = """다음 기준으로 리포트 초안을 검증하세요.
1. 리포트의 숫자가 분석 결과(JSON)와 일치하는가
2. 외부 트렌드/캐릭터 주장마다 출처가 있는가
3. 운영 제안이 데이터에 근거하고 실행 가능한가
4. 저작권/라이선스 주의사항이 포함되어 있는가
"""


def verify(state: ReportState) -> dict:
    # TODO: 숫자 일치 여부는 코드로 먼저 체크하고, LLM 검증은 보조로 사용 권장
    llm = get_llm().with_structured_output(VerificationOutput)
    result = llm.invoke(
        f"{VERIFY_INSTRUCTIONS}\n\n[분석 결과]\n{state.get('analysis')}\n\n"
        f"[초안]\n{state.get('draft')}"
    )
    return {
        "verification": result.model_dump(),
        "revision_count": state.get("revision_count", 0) + 1,
    }


def finalize(state: ReportState) -> dict:
    # TODO: 최종 포맷 정리, 파일 저장(outputs/), 사람 승인(interrupt) 등
    return {"final_report": state.get("draft", "")}
