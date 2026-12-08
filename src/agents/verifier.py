"""[3단계] 검증 + 최종본 출력 Agent  — 담당: (팀원 이름)

- verify: 초안을 검증하고 다음 경로(pass / revise / need_data) 결정
  1) Tool 사전 검사: 개인정보 패턴을 정규식으로 검출 (knowledge/verification_checklist.md [VC-05])
  2) RAG 조회: 검증 영역별로 기준 문서(VC + 인용된 BL 섹션)를 찾아 LLM 에 전달
  3) LLM 검증: 기준에 따라 route / feedback 결정 ([VC-06] 우선순위, [VC-07] 피드백 형식)
- finalize: 최종 리포트 생성
"""
import json
import re
from typing import Literal

from pydantic import BaseModel, Field

from src.config import get_llm
from src.rag import build_context, get_section, retrieve
from src.state import ReportState


class VerificationOutput(BaseModel):
    passed: bool = Field(description="리포트가 기준을 모두 충족하는지")
    route: Literal["pass", "revise", "need_data"] = Field(
        description="pass=통과, revise=초안 수정 필요, need_data=데이터 부족")
    feedback: list[str] = Field(
        description="'[검사 ID] 위치 — 문제 — 수정 방법' 형식의 수정 요청 목록 (최대 10개)")


# ── 1) Tool 사전 검사: 개인정보 패턴 ([VC-05] 자동 검출 패턴) ──────────────────
# ⚠️ 내부 사용자 ID 형식은 실제 서비스 형식으로 교체 (knowledge/verification_checklist.md 와 함께 수정)
PII_PATTERNS: dict[str, re.Pattern] = {
    "이메일": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "휴대전화": re.compile(r"(?<!\d)01[016789]-?\d{3,4}-?\d{4}(?!\d)"),
    "주민등록번호": re.compile(r"(?<!\d)\d{6}-?[1-8]\d{6}(?!\d)"),
    "카드번호": re.compile(r"(?<!\d)\d{4}-?\d{4}-?\d{4}-?\d{4}(?!\d)"),
    "IP 주소": re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    "내부 사용자 ID": re.compile(r"\buser_\d+\b"),
    "SNS 계정": re.compile(r"(?<![A-Za-z0-9._%+-])@[A-Za-z0-9_.]{3,}"),
}


def _heading_at(text: str, pos: int) -> str:
    headings = re.findall(r"^#{1,6}\s+(.+)$", text[:pos], flags=re.MULTILINE)
    return headings[-1].strip() if headings else "문서 첫 부분"


def detect_pii(text: str) -> list[str]:
    """개인정보 패턴 검출 결과를 [VC-07] 형식 피드백으로 반환.
    피드백에는 검출된 원문을 적지 않는다 ([VC-05] 처리 규칙)."""
    found: dict[tuple[str, str], int] = {}
    for label, pattern in PII_PATTERNS.items():
        for m in pattern.finditer(text):
            key = (_heading_at(text, m.start()), label)
            found[key] = found.get(key, 0) + 1
    return [
        f"[VC-05-1] {where} — {label} {count}건 검출 — 삭제하거나 집계·역할명으로 대체"
        for (where, label), count in found.items()
    ]


# ── 2) RAG 조회: 검증 영역별 기준 문서 ──────────────────────────────────────
AREA_QUERIES = [
    "사실 근거 정합성 수치 일치 출처 할루시네이션 사실 추정 분리",
    "목적 논리 완결성 요청 정합 논리적 비약 단위 용어 통일",
    "보안 규정 준수 대외비 미공개 저작권 라이선스 과장 표현",
    "가독성 수신자 적합성 두괄식 요약 운영자 눈높이",
    "내부 사용자 개인정보 미포함 조건 집계 최소 인원 식별자",
]
ALWAYS_INCLUDE = ["VC-06", "VC-07"]  # 판정 경로 규칙, 피드백 형식


def load_guidelines() -> str:
    chunks, seen = [], set()
    for query in AREA_QUERIES:
        for chunk in retrieve(query, k=1, doc_id="VERIFY", exclude=seen):
            chunks.append(chunk)
            seen.add(chunk.section_id)
    for section_id in ALWAYS_INCLUDE:
        chunk = get_section(section_id)
        if chunk and chunk.section_id not in seen:
            chunks.append(chunk)
            seen.add(chunk.section_id)
    return build_context(chunks, with_references=True)


VERIFY_INSTRUCTIONS = """당신은 서비스 운영 리포트 검증자입니다.
아래 [검증 가이드라인]의 모든 검사 항목(VC-xx-n)으로 [초안]을 검사하세요.

규칙:
- 원본은 [분석 결과]입니다. 원본에 없는 수치·사실은 인정하지 마세요.
- route 는 가이드라인의 '판정 경로 결정 규칙'(VC-06) 우선순위로 정하세요.
- feedback 은 '피드백 작성 형식'(VC-07)대로 '[검사 ID] 위치 — 문제 — 수정 방법' 한 줄씩, 최대 10개.
- 개인정보 원문, 시스템 접속 정보는 feedback 에 다시 적지 마세요.
- 모든 항목을 통과했을 때만 passed=true, route="pass" 로 하세요.
"""


def verify(state: ReportState) -> dict:
    draft = state.get("draft", "")
    analysis = state.get("analysis", {})
    revision_count = state.get("revision_count", 0) + 1

    # 1) Tool 사전 검사
    source_pii = detect_pii(json.dumps(state.get("internal_data", {}), ensure_ascii=False))
    if source_pii:
        # 원본 자체에 개인정보 → 수집 단계 문제 ([VC-05] 처리 규칙)
        return {
            "verification": {
                "passed": False,
                "route": "need_data",
                "feedback": ["[VC-05] 수집 데이터(internal_data) — 개인정보 포함 — 집계 통계로 재수집 필요"],
            },
            "revision_count": revision_count,
        }
    draft_pii = detect_pii(draft)

    # 2) RAG 조회 + 3) LLM 검증
    llm = get_llm().with_structured_output(VerificationOutput)
    result = llm.invoke(
        f"{VERIFY_INSTRUCTIONS}\n\n[검증 가이드라인]\n{load_guidelines()}\n\n"
        f"[요청]\n{state.get('request', '')}\n\n"
        f"[분석 결과]\n{json.dumps(analysis, ensure_ascii=False, indent=2, default=str)}\n\n"
        f"[초안]\n{draft}"
    ).model_dump()

    # Tool 검출 결과는 LLM 판단보다 우선 ([VC-06] 우선순위 2)
    if draft_pii:
        result["feedback"] = (draft_pii + result["feedback"])[:10]
        result["passed"] = False
        if result["route"] == "pass":
            result["route"] = "revise"

    return {"verification": result, "revision_count": revision_count}


def finalize(state: ReportState) -> dict:
    # TODO: 최종 포맷 정리, 파일 저장(outputs/), 사람 승인(interrupt) 등
    # TODO: 반복 한도로 강제 pass 된 경우 [VC-06] 규칙대로 위반 문장 삭제 + 주의사항에 '검증 미완료 항목' 기재
    return {"final_report": state.get("draft", "")}
