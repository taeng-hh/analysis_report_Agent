"""[2단계] 분석 + 리포트 초안 작성 Agent  — 담당: 팀장

원칙: 숫자 계산은 코드(compute_metrics), 해석·문장화는 LLM(write_draft).
검증 단계에서 'revise'로 돌아오면 verification.feedback 을 반영해 재작성합니다.

기준 문서: knowledge/baseline.md 의 작성 기준 섹션(DRAFT_SECTIONS)을 프롬프트에 항상 넣어,
검증 단계와 같은 기준으로 첫 초안부터 작성합니다 (형식 문제로 인한 revise 반복 감소).
리포트 모드(state.report_mode): weekly 는 [BL-11] 주간 형식, long(기간 14일 이상)은 [BL-14] 장기 형식.
리포트 맨 위 기간 줄은 LLM 이 아니라 코드(with_period_line)가 붙인다 — 모델·회차가 달라도 형식이 같게.
"""
import re
from functools import lru_cache

from langchain_core.prompts import ChatPromptTemplate

from src.config import get_llm
from src.prompt_format import to_prompt_json
from src.rag import build_context, get_section
from src.state import ReportState

# 초안 작성에 매번 필요한 고정 규칙 → 검색 대신 섹션 ID 로 직접 조회 (형식 우선 순서)
# 지표 정의(BL-03/04)·임계값(BL-05)은 compute_metrics 가 계산에 반영하므로 제외
DRAFT_SECTIONS = [
    "BL-11",  # 리포트 형식 기준
    "BL-09",  # 운영 제안 작성 기준
    "BL-10",  # 저작권·라이선스 주의 기준
    "BL-12",  # 금지 사항
    "BL-06",  # 내부 데이터 해석 가이드
    "BL-07",  # 외부 데이터 해석 가이드
    "BL-08",  # 교차분석 기준
]


# 장기 모드: 장기 형식·판정 기준(BL-14)을 맨 앞에 두고, 표기 규칙은 BL-11 을 그대로 따른다
DRAFT_SECTIONS_LONG = ["BL-14"] + DRAFT_SECTIONS

# 모드별 프롬프트 문구: 어떤 섹션이 구성 기준인지
FORMAT_RULE = {
    "weekly": "특히 리포트 구성·표기는 [BL-11]",
    "long": ("이 리포트는 기간 14일 이상의 장기 리포트입니다. 리포트 구성과 판정은 [BL-14], 표기 규칙은 [BL-11]을 따르고, "
             "분석 결과의 trend(구간 표·추이 판정)를 중심으로 구간별 흐름과 전환점을 쓰세요. "
             "일시 급등 구간은 일시 효과로 구분하고, 건수·금액은 주 평균으로 비교하세요. 그 밖에"),
}


@lru_cache(maxsize=2)
def load_guidelines(mode: str = "weekly") -> str:
    """baseline.md 에서 모드별 작성 기준 섹션을 읽어 프롬프트용 문자열로 반환 (모드별 프로세스당 1회)."""
    sections = DRAFT_SECTIONS_LONG if mode == "long" else DRAFT_SECTIONS
    chunks = [c for c in (get_section(s) for s in sections) if c]
    return build_context(chunks, with_references=False)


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
     "아래 [작성 기준]을 모두 지키세요. {format_rule}, "
     "운영 제안은 [BL-09] 4요소(근거·액션·기대 효과·우선순위)를 따르고, "
     "판단 근거에는 섹션 ID를 다세요.\n"
     "단, 리포트 맨 위의 기간 줄(리포트 기간·비교 기간)은 코드가 붙이므로 쓰지 말고 첫 섹션 제목(## 1.)부터 시작하세요.\n"
     "{extra_rule}\n"
     "[작성 기준]\n{guidelines}"),
    ("human",
     "요청: {request}\n\n분석 결과(JSON, 표는 columns/rows 형식):\n{analysis}\n\n"
     "이전 검증 피드백(있으면 반영):\n{feedback}"),
])


_DATE_RANGE = re.compile(r"\d{4}-\d{2}-\d{2}\s*~\s*\d{4}-\d{2}-\d{2}")
_PERIOD_LABEL = re.compile(r"^[\s>*_`-]*(기간|비교|비교 기준|비교 기간|제안 대상|제안 대상 기간|분석 기간)\s*[*_`]*\s*[:：]")  # '기간:', '**비교:**' 같은 줄

# 비교 없는 장기 리포트(비교 기간 데이터 없음)일 때 초안 프롬프트에 붙이는 규칙
NO_COMPARE_RULE = (
    "이 리포트는 비교 기간 데이터가 없는 장기 리포트입니다 (분석 결과 compare_period 가 null). "
    "비교 기간 대비 증감·비교 기간 값 병기·전기 대비 상승/하락 판정은 쓰지 말고(분석 결과에 '비교 기간 데이터 없음'으로 표시됨), "
    "기간 안 구간 추이(trend: 흐름·전환점·일시 급등)와 기간 전체 수준 지표·교차분석을 근거로 판단해 "
    "다음 기간 운영 제안을 쓰세요. 주의사항에 '비교 기간 데이터 없음 — 기간 안 구간 추이로만 판단'을 적으세요.\n")


# 운영 제안 요청(제안 대상 기간이 있음)일 때 초안 프롬프트에 붙이는 규칙
PLAN_RULE = (
    "이 리포트는 {target} 운영 제안서입니다. 분석 결과의 기간({period})은 제안 대상 기간 직전의 실적이고, "
    "제안 대상 기간({target})의 데이터는 아직 없습니다(분석에 쓰지 않음). "
    "분석 섹션은 분석 기간 실적으로 쓰고, 운영 제안 섹션 제목은 '{target} 운영 제안'으로 하며 "
    "모든 제안은 제안 대상 기간에 실행할 행동으로 쓰세요. 제안 대상 기간의 실적·수치를 예측하거나 지어내지 마세요. "
    "요약의 최우선 제안도 제안 대상 기간 기준으로 쓰세요.\n")


def target_text(target) -> str:
    """(시작, 끝) → 'YYYY-MM-DD ~ YYYY-MM-DD'. 없으면 빈 문자열."""
    return f"{target[0]} ~ {target[1]}" if target and target[0] else ""


def _period_source(analysis: dict) -> dict:
    return analysis if analysis.get("period") else analysis.get("internal", {})


def no_compare(analysis: dict) -> bool:
    """비교 없는 리포트인지 — 기간은 있는데 비교 기간이 None (장기 리포트만 가능, 수집 단계 plan_period 기준)."""
    src = _period_source(analysis)
    return bool(src.get("period")) and "compare_period" in src and src["compare_period"] is None


def period_line(analysis: dict) -> str:
    """리포트 맨 위 기간 줄 ([BL-11] 표기, 장기 리포트는 [BL-14] 비교 기준 명시까지). 코드가 작성한다.
    예: '기간: 2026-11-30 ~ 2026-12-06 (비교: 2026-11-23 ~ 2026-11-29, 직전 같은 길이 기간)'
        '기간: 2026-11-01 ~ 2026-11-30 (비교: 없음 — 비교 기간 데이터가 없어 기간 안 구간 추이로 판단)'
    기간 정보가 없으면 빈 문자열."""
    src = _period_source(analysis)
    period, compare, basis = src.get("period"), src.get("compare_period"), src.get("compare_basis")
    if not period:
        return ""
    if no_compare(analysis):
        return f"기간: {period} (비교: 없음 — 비교 기간 데이터가 없어 기간 안 구간 추이로 판단)"
    if not compare:
        return f"기간: {period}"
    return f"기간: {period} (비교: {compare}" + (f", {basis})" if basis else ")")


def with_period_line(draft: str, analysis: dict, target=None) -> str:
    """LLM 이 첫 '## ' 섹션 앞에 쓴 기간·비교 줄(날짜 범위가 있거나 '기간:'·'비교:'로 시작하는 줄)을 지우고
    코드가 만든 기간 줄을 맨 위에 붙인다. 같은 기간이면 모델·회차와 상관없이 항상 같은 형식이 된다."""
    line = period_line(analysis)
    if not line:
        return draft
    if target_text(target):  # 운영 제안서: 제안 대상 기간을 맨 위에, 분석 기간은 그 아래
        line = (f"제안 대상: {target_text(target)} 운영 제안 (아래 분석 기간 데이터 기준)\n\n"
                + line.replace("기간: ", "분석 기간: ", 1))
    lines = draft.splitlines()
    first_section = next((i for i, l in enumerate(lines) if l.startswith("## ")), 0)
    head = [l for l in lines[:first_section] if not (_DATE_RANGE.search(l) or _PERIOD_LABEL.match(l))]
    body = "\n".join(head + lines[first_section:]).lstrip("\n")
    return f"{line}\n\n{body}"


def write_draft(analysis: dict, request: str, feedback: list[str], mode: str = "weekly", target=None) -> str:
    """target: 운영 제안 대상 기간 (시작, 끝) — 운영 제안 요청일 때만. 분석 기간(analysis)은 그 직전 기간."""
    mode = mode if mode in FORMAT_RULE else "weekly"
    chain = DRAFT_PROMPT | get_llm()
    extra = NO_COMPARE_RULE if no_compare(analysis) else ""
    if target_text(target):
        extra += PLAN_RULE.format(target=target_text(target), period=_period_source(analysis).get("period", ""))
    result = chain.invoke({
        "format_rule": FORMAT_RULE[mode],
        "extra_rule": extra,
        "guidelines": load_guidelines(mode),
        "request": request,
        "analysis": to_prompt_json(analysis),  # 공백 제거 + 표 압축 (토큰 절감)
        "feedback": "\n".join(f"- {f}" for f in feedback) or "없음",
    })
    # Gemini 는 content 가 블록 목록일 수 있어 텍스트만 추출. 기간 줄은 코드가 붙인다.
    return with_period_line(result.text, analysis, target)


def target_of(state: ReportState):
    """state 의 운영 제안 대상 기간 → (시작, 끝) 또는 None."""
    return (state["target_start"], state["target_end"]) if state.get("target_start") else None


def feedback_for_draft(state: ReportState) -> list[str]:
    """검증 피드백 + 추가 수집(need_data) 결과 안내.
    수집 완료 → 추가 데이터를 반영하라고, 수집 불가 → 데이터 부족 한계를 명시하라고 알린다."""
    notes = []
    for r in state.get("request_log", []):
        if r.get("status") == "수집 완료":
            notes.append(f"[추가 데이터] {r['item']} — 분석 결과 supplementary_data 에 추가됨({r.get('detail', '')}) — 해당 부분에 반영")
        else:
            notes.append(f"[데이터 한계] {r['item']} — 수집 불가 — 이 데이터가 필요한 결론은 '데이터 부족으로 판단 불가'라고 명시")
    return state.get("verification", {}).get("feedback", []) + notes


def analyze(state: ReportState) -> dict:
    analysis = compute_metrics(state)
    draft = write_draft(analysis, state.get("request", ""), feedback_for_draft(state),
                        mode=state.get("report_mode", "weekly"), target=target_of(state))
    return {"analysis": analysis, "draft": draft}
