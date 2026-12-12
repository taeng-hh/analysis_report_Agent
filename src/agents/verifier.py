"""[3단계] 검증 + 최종본 출력 Agent  — 담당: (팀원 이름)

- verify: 초안을 검증하고 다음 경로(pass / revise / need_data) 결정
  need_data 이면 missing_data(내부/외부·항목·기간·이유)를 data_requests 로 넘겨 필요한 수집 노드만 다시 돈다
  1) Tool 사전 검사: 개인정보 패턴을 정규식으로 검출 (knowledge/verification_checklist.md [VC-05])
  1-2) 정량 검증: 원본 CSV 를 독립 재계산해 분석 결과·초안 수치와 대조 (src/validation, LLM 호출 없음)
       분석 결과 오류·검증 불가는 내부 재집계(need_data) 1회 후 운영자 검토, 원본 오류는 바로 운영자 검토
  2) RAG 조회: 검증 영역별로 기준 문서(VC + 인용된 BL 섹션)를 찾아 LLM 에 전달
  3) LLM 검증: 기준에 따라 route / feedback 결정 ([VC-06] 우선순위, [VC-07] 피드백 형식)
- human_review: 재작성 한도(MAX_REVISIONS)까지 통과 못 하면 미해결 항목을 정리해 운영자에게 넘김
- finalize: 최종 리포트 생성 (운영자 검토 필요 시 맨 위에 안내 표시)
"""
import json
import re
from typing import Literal

from pydantic import BaseModel, Field

from src.agents.analyzer import no_compare, target_of, target_text
from src.config import get_llm
from src.prompt_format import select_for_verify, to_prompt_json
from src.rag import build_context, get_section, retrieve
from src.state import ReportState
from src.validation.quantitative import merge as merge_quantitative
from src.validation.quantitative import run_for_state as run_quantitative


class DataRequestOutput(BaseModel):
    source: Literal["internal", "external"] = Field(
        description="internal=서비스 내부 지표(매출·결제·접속·착용·이벤트 등), external=외부 트렌드·시장·인기 캐릭터 자료")
    item: str = Field(description="필요한 데이터 (예: '일별 매출·활성 사용자 추이')")
    period: str = Field(default="", description="필요한 기간 (예: '2026-11-30 ~ 2026-12-06')")
    reason: str = Field(description="왜 필요한지 (어떤 결론을 내리려고)")


class VerificationOutput(BaseModel):
    passed: bool = Field(description="리포트가 기준을 모두 충족하는지")
    route: Literal["pass", "revise", "need_data"] = Field(
        description="pass=통과, revise=초안 수정 필요, need_data=데이터 부족")
    feedback: list[str] = Field(
        description="'[검사 ID] 위치 — 문제 — 수정 방법' 형식의 수정 요청 목록 (최대 10개)")
    missing_data: list[DataRequestOutput] = Field(
        default_factory=list,
        description="route=need_data 일 때만: 추가로 수집할 데이터 목록 (내부·외부 구분). 그 외에는 빈 목록")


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
LONG_INCLUDE = ["VC-09"]             # 장기 리포트(기간 14일 이상) 추가 검사 — 인용한 BL-14 도 함께 들어감


def load_guidelines(mode: str = "weekly") -> str:
    chunks, seen = [], set()
    for query in AREA_QUERIES:
        for chunk in retrieve(query, k=1, doc_id="VERIFY", exclude=seen | set(LONG_INCLUDE)):
            chunks.append(chunk)
            seen.add(chunk.section_id)
    for section_id in ALWAYS_INCLUDE + (LONG_INCLUDE if mode == "long" else []):
        chunk = get_section(section_id)
        if chunk and chunk.section_id not in seen:
            chunks.append(chunk)
            seen.add(chunk.section_id)
    # 주간 리포트 검증에는 장기 리포트 전용 기준(VC-09, BL-14)이 인용으로 따라 들어오지 않게 한다
    long_only = frozenset() if mode == "long" else frozenset(LONG_INCLUDE + ["BL-14"])
    return build_context(chunks, with_references=True, exclude_refs=long_only)


VERIFY_INSTRUCTIONS = """당신은 서비스 운영 리포트 검증자입니다.
아래 [검증 가이드라인]의 모든 검사 항목(VC-xx-n)으로 [초안]을 검사하세요.

규칙:
- 원본은 [분석 결과]입니다. 원본에 없는 수치·사실은 인정하지 마세요.
- [분석 결과]의 표(columns/rows)에는 초안에 언급된 행만 담았습니다. 빠진 행을 데이터 부족으로 판단하지 마세요.
- route 는 가이드라인의 '판정 경로 결정 규칙'(VC-06) 우선순위로 정하세요.
- feedback 은 '피드백 작성 형식'(VC-07)대로 '[검사 ID] 위치 — 문제 — 수정 방법' 한 줄씩, 최대 10개.
- 개인정보 원문, 시스템 접속 정보는 feedback 에 다시 적지 마세요.
- 모든 항목을 통과했을 때만 passed=true, route="pass" 로 하세요.
- route="need_data" 이면 missing_data 에 필요한 데이터를 한 건씩 적으세요.
  source 는 내부 지표면 "internal", 외부 트렌드·시장 자료면 "external" (둘 다 필요하면 각각).
  item(어떤 데이터)·period(기간)·reason(왜)을 구체적으로 적으세요 ([VC-06] need_data 피드백 규칙).
- [추가 수집 이력]에 '수집 불가'로 기록된 데이터는 다시 요청하지 마세요.
  대신 초안이 그 데이터가 없다는 한계를 명시하도록 revise 로 판정하세요.
- route 가 need_data 가 아니면 missing_data 는 빈 목록으로 두세요.
"""
# 장기 리포트(report_mode=long)일 때 VERIFY_INSTRUCTIONS 뒤에 붙는 규칙
LONG_INSTRUCTIONS = """- 이 리포트는 기간 14일 이상의 장기 리포트입니다. [VC-09] 항목을 함께 검사하고,
  섹션 순서는 [VC-04-2] 대신 [VC-09-5]([BL-14] 장기 형식)로 검사하세요.
  구간 수치·추이 판정의 원본은 [분석 결과]의 trend 입니다.
"""
# 비교 없는 장기 리포트(비교 기간 데이터 없음, 분석 결과 compare_period=null)일 때 추가로 붙는 규칙
PLAN_INSTRUCTIONS = """- 이 리포트는 {target} 운영 제안서입니다 ([VC-04-7]). 분석 결과는 제안 대상 기간 직전 기간의 실적이고,
  제안 대상 기간({target}) 데이터는 없습니다 — 그 기간 데이터가 없다고 반려하거나 need_data 로 요청하지 마세요.
  대신 ① 운영 제안이 제안 대상 기간에 실행할 행동으로 쓰였는지, ② 제안 대상 기간의 실적·수치를 예측하거나 지어내지 않았는지([VC-01-6]),
  ③ 분석 수치가 분석 기간 실적으로 쓰였는지 검사하세요. 맨 위 '제안 대상'·'분석 기간' 줄은 코드가 쓴 것이니 검사하지 마세요.
"""

NO_COMPARE_INSTRUCTIONS = """- 이 리포트는 비교 기간 데이터가 없는 장기 리포트입니다 (보유 데이터 이전 기간이라 비교 기간을 만들 수 없음).
  비교 기간 값 병기·증감 부호([VC-02-11]), 매출 변화 분해([VC-02-5]), 비교 기준 상승/하락 판정([VC-02-3])은 검사하지 마세요.
  대신 ① 초안에 비교 기간 대비 증감·비교 수치를 지어내지 않았는지([VC-01-6]),
  ② 판단·제안이 기간 안 구간 추이(trend)와 기간 수준 지표·교차분석에 근거하는지([VC-02-4]),
  ③ 주의사항에 비교 기간 데이터가 없다는 한계가 적혀 있는지 검사하세요.
  비교 기간·전년 동기 데이터는 need_data 로 요청하지 마세요 (수집 불가).
"""


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[0-9A-Za-z가-힣]+", text) if len(t) >= 2}


def _already_unavailable(req: dict, log: list[dict]) -> bool:
    """같은 종류(source)에서 이미 '수집 불가'로 기록된 요청과 거의 같은 요청인지 (단어 절반 이상 겹침)."""
    words = _tokens(req.get("item", ""))
    for done in log:
        if done.get("source") == req.get("source") and done.get("status") == "수집 불가":
            prev = _tokens(done.get("item", ""))
            if words and prev and len(words & prev) / min(len(words), len(prev)) >= 0.5:
                return True
    return False


def _format_request_log(log: list[dict]) -> str:
    if not log:
        return "없음"
    return "\n".join(f"- [{r.get('source')}] {r.get('item')} → {r.get('status')}"
                     + (f" ({r['detail']})" if r.get("detail") else "") for r in log)


def verify(state: ReportState) -> dict:
    draft = state.get("draft", "")
    analysis = state.get("analysis", {})
    revision_count = state.get("revision_count", 0) + 1

    # 1) Tool 사전 검사
    source_pii = detect_pii(json.dumps(state.get("internal_data", {}), ensure_ascii=False))
    if source_pii:
        # 원본 자체에 개인정보 → 수집 단계 문제 ([VC-05] 처리 규칙)
        request = {"source": "internal", "item": "개인정보 제외 집계 통계 재수집", "period": "",
                   "reason": "수집 데이터(internal_data)에 개인정보 패턴 검출"}
        return {
            "verification": {
                "passed": False,
                "route": "need_data",
                "feedback": ["[VC-05] 수집 데이터(internal_data) — 개인정보 포함 — 집계 통계로 재수집 필요"],
                "missing_data": [request],
            },
            "data_requests": [request],
            "revision_count": revision_count,
        }
    draft_pii = detect_pii(draft)

    # 1-2) 정량 검증: 원본 CSV 독립 재계산(A) ↔ analysis(B) ↔ 초안(C) — Python 만, LLM 호출 없음 (src/validation)
    #      실패해도 아래 RAG·LLM 의미 검증은 그대로 수행하고, 결과는 마지막에 합친다
    quant = run_quantitative(state)

    # 2) RAG 조회 + 3) LLM 검증
    # 토큰 절감: 초안에 언급된 표 행만 + 표 압축 + 공백 제거 (src/prompt_format.py)
    selected, note = select_for_verify(analysis, draft)
    request_log = state.get("request_log", [])
    mode = state.get("report_mode", "weekly")
    target = target_text(target_of(state))
    instructions = (VERIFY_INSTRUCTIONS + (LONG_INSTRUCTIONS if mode == "long" else "")
                    + (NO_COMPARE_INSTRUCTIONS if no_compare(analysis) else "")
                    + (PLAN_INSTRUCTIONS.format(target=target) if target else ""))
    llm = get_llm().with_structured_output(VerificationOutput)
    result = llm.invoke(
        f"{instructions}\n\n[검증 가이드라인]\n{load_guidelines(mode)}\n\n"
        f"[요청]\n{state.get('request', '')}\n\n"
        f"[분석 결과] ({note})\n{to_prompt_json(selected)}\n\n"
        f"[추가 수집 이력]\n{_format_request_log(request_log)}\n\n"
        f"[초안]\n{draft}"
    ).model_dump()

    # need_data 정리: 이미 '수집 불가'로 끝난 요청은 다시 보내지 않는다 (같은 요청 무한 반복 방지)
    if result["route"] == "need_data":
        fresh = [r for r in result["missing_data"] if not _already_unavailable(r, request_log)]
        dropped = len(result["missing_data"]) - len(fresh)
        result["missing_data"] = fresh
        if not fresh and dropped:
            result["route"] = "revise"
            result["feedback"] = (["[VC-01-8] 데이터 한계 — 요청한 데이터가 이미 '수집 불가'로 확인됨 — "
                                   "해당 분석은 데이터 부족으로 판단 불가하다고 명시"] + result["feedback"])[:10]
    else:
        result["missing_data"] = []

    # Tool 검출 결과는 LLM 판단보다 우선 ([VC-06] 우선순위 2)
    if draft_pii:
        result["feedback"] = (draft_pii + result["feedback"])[:10]
        result["passed"] = False
        if result["route"] == "pass":
            result["route"] = "revise"

    # 정량 검증 결과 통합 (개인정보 경고 다음 순서로 피드백, passed·route·missing_data 를 서로 맞춤)
    result = merge_quantitative(result, quant, state, lead=len(draft_pii))

    return {"verification": result, "data_requests": result["missing_data"], "revision_count": revision_count}


def human_review(state: ReportState) -> dict:
    """반려 후 재작성을 MAX_REVISIONS 번 해도 통과 못 한 초안 → 운영자에게 넘길 미해결 항목 정리."""
    v = state.get("verification", {})
    reasons = list(v.get("feedback", []))
    for r in v.get("missing_data", []):
        reasons.append(f"[데이터 부족] [{r.get('source')}] {r.get('item')} — {r.get('reason', '')}")
    return {"needs_human_review": True,
            "review_reasons": reasons or ["검증 미통과 (세부 피드백 없음)"]}


def review_notice(state: ReportState) -> str:
    """운영자 검토가 필요할 때 리포트 맨 위에 붙일 안내 (필요 없으면 빈 문자열)."""
    if not state.get("needs_human_review"):
        return ""
    items = "\n".join(f"> - {r}" for r in state.get("review_reasons", []))
    return (f"> ⚠️ **운영자 검토 필요** — 검증을 {state.get('revision_count', 0)}회 반복했지만 통과하지 못했습니다. "
            "아래 미해결 항목을 확인한 뒤 배포 여부를 결정하세요.\n>\n"
            f"{items}\n\n")


def finalize(state: ReportState) -> dict:
    # TODO: 최종 포맷 정리, 파일 저장(outputs/), 사람 승인(interrupt) 등
    # TODO: 운영자 검토 필요 시 [VC-06] 규칙대로 위반 문장 삭제 + 주의사항에 '검증 미완료 항목' 기재
    return {"final_report": review_notice(state) + state.get("draft", "")}
