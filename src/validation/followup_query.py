"""[후속 질문] 답변 생성 '전' 단계 — 질문 이해 · 기간 해석 · 정량 데이터 사전 조회 · 지표 기준(RAG) 조회 (LLM 호출 없음).

흐름 (local_demo/chat_app.py handle_followup):
1) plan_question  : 질문 유형(metric_lookup / metric_definition / comparison / interpretation / recommendation /
                    report_summary, 복합 가능)과 요청 지표를 규칙으로 판단. 지표가 없는 생략형("그럼 지난주는?")은
                    직전 조회 문맥의 지표를 이어받는다
2) resolve_period : 질문이 가리키는 기간. '이번 주·지난달·최근 7일·N월·날짜'는 오늘(today(), DEMO_TODAY) 기준 달력 기간
                    (기존 parse_period_text 재사용), '이번 기간·분석 기간·기존 리포트'는 리포트 기간, '비교 기간'은 리포트
                    비교 기간, '리포트의 N주차'는 리포트 구간, '그 기간·해당 기간·그럼'은 직전 조회 기간
3) lookup         : 기존 독립 재계산(get_snapshot → build_reference)과 세션 캐시로 기준값을 가져온다. 데이터 제공 범위
                    (sessions.csv 기준) 밖은 0 으로 채우지 않고 부분 집계·조회 불가로 구분
4) definitions    : 지표 정의·공식은 기존 RAG(src/rag.py retrieve)로 knowledge/baseline.md 의 관련 행만 골라 쓴다
5) facts / direct_answer : 확인된 값만 사람이 읽는 줄로 — LLM 근거 블록 또는 단순 사실형 질문의 Python 직접 답변
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from src.rag import load_chunks, retrieve
from src.validation.extractors import METRIC_NAMES
from src.validation.followup import FollowupContext, _rank_lines, get_snapshot
from src.validation.quantitative import fmt_value
from src.validation.reference import data_version, delta_entry, load_source

# ── 1) 질문 이해 ────────────────────────────────────────────────────────────
# 지표 이름·동의어 → 독립 계산기 지표 키 (긴 표현 먼저). 프로젝트에서 다른 지표인 것은 합치지 않는다
# (예: 결제 완료 금액 ≠ 총매출, 결제 건수 ≠ 결제 사용자 수, 착용 사용자 ≠ 활성 사용자)
_METRIC_TERMS = sorted([
    ("결제사용자당평균매출", "arppu"), ("결제사용자1인당평균매출", "arppu"), ("1인당평균결제액", "arppu"), ("arppu", "arppu"),
    ("결제완료금액", "gross_revenue"), ("결제금액", "gross_revenue"),
    ("패키지매출", "package_revenue"),
    ("총매출", "revenue"), ("순매출", "revenue"), ("매출액", "revenue"), ("매출", "revenue"),
    ("환불금액", "refund_amount"), ("환불액", "refund_amount"), ("환불건수", "refund_count"), ("환불건", "refund_count"),
    ("결제건수", "payment_count"), ("결제횟수", "payment_count"), ("구매건수", "payment_count"),
    ("결제전환율", "conversion_pct"), ("구매전환율", "conversion_pct"), ("전환율", "conversion_pct"),
    ("결제사용자", "paying_users"), ("결제유저", "paying_users"), ("결제인원", "paying_users"), ("결제자", "paying_users"),
    ("구매자", "paying_users"),
    ("활성사용자", "active_users"), ("활성유저", "active_users"), ("접속사용자", "active_users"), ("접속자", "active_users"),
    ("유료아이템순위", "ranking"), ("인기아이템", "ranking"), ("인기순위", "ranking"), ("인기top", "ranking"),
    ("가장인기", "ranking"), ("착용순위", "ranking"), ("인기있는아이템", "ranking"), ("인기템", "ranking"),
    ("신규사용자", "new_users"), ("신규유저", "new_users"), ("신규가입", "new_users"),
    ("상위1인", "top1_share_pct"),
], key=lambda t: -len(t[0]))
# 정의 질문에서만 쓰는 개념 (수치 조회 대상 아님)
_CONCEPT_TERMS = sorted([
    ("증감률", "delta"), ("증가율", "delta"), ("감소율", "delta"), ("변화율", "delta"),
    ("트렌드적중", "trend_hit"), ("트렌드미반영", "trend_miss"), ("미반영", "trend_miss"), ("트렌드공백", "trend_gap"),
    ("내부단독인기", "internal_only"), ("신규아이템", "new_item"), ("비인기", "unpopular"), ("표본부족", "sample"),
    ("착용사용자", "wear_users"), ("착용횟수", "wear_count"), ("매출비중", "share"), ("상품별", "share"),
], key=lambda t: -len(t[0]))
SUPPORTED = {"revenue", "gross_revenue", "refund_amount", "refund_count", "payment_count", "paying_users",
             "active_users", "arppu", "conversion_pct", "package_revenue", "top1_share_pct", "ranking"}
UNSUPPORTED_NAMES = {"new_users": "신규 사용자 수"}

_DEF = re.compile(r"정의|뜻|의미|이란|란\s*(?:무엇|뭐|\?|$)|무엇인가|어떻게\s*(?:계산|산출|산정|집계|구해|구하|정해|선정|판정|나와|매겨)"
                  r"|계산\s*(?:공식|방법|식|법|하는\s*법)|공식|산식|어떤\s*기준|무슨\s*기준|기준(?:이|은|으로)\s*(?:뭐|무엇|어떻게)"
                  r"|포함(?:되|돼|해|하)|들어가|차이(?:가|는|점)?\s*(?:뭐|무엇)")
_WHAT = re.compile(r"(?:이|가|은|는)\s*(?:뭐|무엇)(?:야|예요|에요|이야|인가요|지|니)?\s*[?？]?\s*$")
_STRONG_LOOKUP = re.compile(r"얼마|몇\s*(?:명|건|회|원|%|퍼센트|위|개)?")
_LOOKUP = re.compile(r"알려|보여|조회|확인|수치|어땠|어때|나왔|기록|궁금|\?|？")
_CMP = re.compile(r"대비|보다|비교|증가|감소|늘었|줄었|올랐|떨어|상승|하락|차이|증감|변화|성장")
_WHY = re.compile(r"이유|원인|왜|때문|요인")
_REC = re.compile(r"추천|제안|전략|어떻게\s*하면|해야|개선|방안|아이디어|근거")
_SUM = re.compile(r"요약|정리해|핵심|한\s*줄|세\s*줄|두\s*줄")
_CLAUSE = re.compile(r"(?<=[가-힣])(?:하고|이고|고)\s+|,|，|그리고|또한|\.\s")
_CONTINUE = re.compile(r"그\s*기간|해당\s*기간|같은\s*기간|그\s*때|그\s*주|그\s*달|그\s*날|그럼|그러면|거기|방금|앞의\s*기간"
                       r"|(?:수|액|율|건수|매출|ARPPU|arppu)도\s*(?:알려|보여|얼마|궁금|\?|$)")


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text.lower())


def _find_terms(text: str, terms) -> list[str]:
    """긴 표현부터 찾고, 찾은 부분은 지워서 '결제 사용자당 평균 매출'이 '결제 사용자'·'매출'로 또 잡히지 않게 한다."""
    t, found = _compact(text), []
    for term, key in terms:
        if term in t:
            t = t.replace(term, "\u0000")
            if key not in found:
                found.append(key)
    if terms is _METRIC_TERMS:
        if "환불" in t and not {"refund_amount", "refund_count"} & set(found):
            found += ["refund_amount", "refund_count"]
        if re.search(r"(?<!\d)\d{1,2}(?:위|등)|top\d*", t) and "ranking" not in found:
            found.append("ranking")  # '1위 아이템', 'TOP3' — 인기 순위
    return found


@dataclass
class QuestionPlan:
    types: list[str]                         # metric_lookup / metric_definition / comparison / interpretation / recommendation / report_summary
    metrics: list[str] = field(default_factory=list)   # 조회할 지표 키 (SUPPORTED + 지원 안 하는 키)
    concepts: list[str] = field(default_factory=list)  # 정의·공식을 찾을 대상
    items: list[str] = field(default_factory=list)     # 아이템 ID (착용 사용자 수 조회)
    inherited: bool = False                  # 직전 조회 문맥의 지표를 이어받음

    @property
    def wants_numbers(self) -> bool:
        return bool({"metric_lookup", "comparison"} & set(self.types)) and bool(self.metrics or self.items)

    @property
    def wants_definition(self) -> bool:
        return "metric_definition" in self.types

    @property
    def unsupported(self) -> list[str]:
        return [m for m in self.metrics if m not in SUPPORTED]

    @property
    def direct(self) -> bool:
        """단순 사실형 질문 — 근거 값을 Python 이 직접 답한다 (답변 LLM 호출 없음)."""
        return self.wants_numbers and set(self.types) <= {"metric_lookup", "comparison"} and not self.unsupported


def plan_question(question: str, previous: dict | None = None, names: dict | None = None,
                  llm_metrics: list[str] | None = None) -> QuestionPlan:
    """질문 → QuestionPlan (규칙 기반). previous: 직전 조회 문맥 {'metrics', 'types', ...}.
    llm_metrics: 의도 분류 LLM 이 함께 뽑은 지표 — 규칙이 지표를 못 찾았을 때만 보조로 쓴다."""
    types: list[str] = []
    metrics, concepts, items = [], [], []
    t = _compact(question)
    for clause in [c for c in _CLAUSE.split(question) if c and c.strip()]:
        m = _find_terms(clause, _METRIC_TERMS)
        c = _find_terms(clause, _CONCEPT_TERMS)
        item_ids = [i for n, i in (names or {}).items() if _compact(n) in _compact(clause)]
        what = (_WHAT.search(clause) and (m or c) and "ranking" not in m and not item_ids
                and not _WHY.search(clause) and not _REC.search(clause)
                and not re.search(r"이번|지난|저번|최근|올해|작년|\d+\s*(?:월|일|주)|기간|리포트", clause))
        is_def = bool(_DEF.search(clause) or what) and not _STRONG_LOOKUP.search(clause)
        if is_def:
            types.append("metric_definition")
            concepts += [x for x in dict.fromkeys(m + c) if x not in concepts]
            continue
        if _WHY.search(clause):
            types.append("interpretation")
        if _REC.search(clause):
            types.append("recommendation")
        if _SUM.search(clause):
            types.append("report_summary")
        if m or item_ids:
            if _CMP.search(clause) and not _WHY.search(clause):
                types.append("comparison")
            elif not ({"interpretation", "recommendation", "report_summary"} & set(types)) or _STRONG_LOOKUP.search(clause):
                types.append("metric_lookup")
            elif _WHY.search(clause):
                types.append("comparison")  # 원인 질문의 근거: 이번·비교 기간 값과 증감
        elif _CMP.search(clause) and re.search(r"비교|대비", clause):
            types.append("comparison")  # '작년 같은 기간과 비교해줘' — 지표는 문맥·기본 지표
        metrics += [x for x in m if x not in metrics]
        items += [x for x in item_ids if x not in items]
    inherited = False
    if not metrics and not items and not concepts and previous and previous.get("metrics"):
        # 생략형 '그럼 지난주는?', '작년이랑 비교하면?' — 직전 조회 지표를 이어받는다
        if not ({"interpretation", "recommendation", "report_summary", "metric_definition"} & set(types)):
            metrics, items, inherited = list(previous["metrics"]), list(previous.get("items", [])), True
            kept = [x for x in previous.get("types", []) if x in ("metric_lookup", "comparison")]
            types = [x for x in types if x == "comparison"] or kept or ["metric_lookup"]
    if not metrics and not items and llm_metrics and not types:
        metrics = [m for m in llm_metrics if m in SUPPORTED]
        types = ["metric_lookup"] if metrics else types
    if "comparison" in types and not metrics and not items:
        metrics = ["revenue", "paying_users", "arppu", "conversion_pct"]  # 비교할 지표를 말하지 않으면 핵심 지표
    if "comparison" in types and "metric_lookup" in types:
        types.remove("metric_lookup")  # 비교 답변에 이번 기간 값이 들어 있음
    if not types and (metrics or items):
        types = ["metric_lookup"]
    if not types and re.search(r"리포트|보고서", t):
        types = ["report_summary"] if _SUM.search(question) else []
    return QuestionPlan(list(dict.fromkeys(types)), metrics, concepts, items, inherited)


def question_kind(question: str) -> str:
    """기존 호환용 분류: definition / numeric / other."""
    plan = plan_question(question)
    if plan.wants_definition and not plan.wants_numbers:
        return "definition"
    return "numeric" if plan.wants_numbers or {"comparison"} & set(plan.types) else "other"


# ── 2) 기간 해석 ────────────────────────────────────────────────────────────
@dataclass
class PeriodRef:
    kind: str                                # report / report_compare / bucket / explicit / context / base / none
    period: tuple[date, date] | None
    label: str
    basis: str = "previous"
    bucket: int | None = None                # 리포트 구간 번호 (1부터)
    compare: tuple[date, date] | None = None  # '지난주보다'처럼 비교 대상 기간을 직접 말했을 때
    compare_label: str = ""
    default: bool = False                     # 질문에 기간 표현이 없어 리포트·기본 기간을 쓴 경우


_REPORT_REF = re.compile(r"(?:기존|이전|아까|위|그|생성한|만든|작성한|현재|이번)?\s*(?:\d{1,2}월\s*)?(?:리포트|보고서)|이번\s*기간|분석\s*기간|리포트\s*기간")
_YOY = re.compile(r"작년\s*(?:같은\s*기간|동기)|전년\s*동기|(?:작년|전년|지난\s*해)\s*(?:대비|과|와|이랑|하고|랑)\s*(?:비교)?")
_CMP_HINT = re.compile(r"(지지난주|지난주|저번주|지난달|저번달|전월)(?:보다|대비|에비해|와비교|과비교|랑비교|이랑비교|하고비교)")
_BUCKET = re.compile(r"(?<![월\d])(\d)주차|(첫|두|세|네|다섯)\s*번째\s*(?:주|구간)")
_ORD = {"첫": 1, "두": 2, "세": 3, "네": 4, "다섯": 5}
_NOT_DATE = re.compile(r"\d+[.]\d+\s*(?=배|%|퍼센트|점|명|원|건|회|만|천|억|위)")  # 수치 표기 ('1.5배', '10.4%')


_LABEL = {"이번주": "이번 주", "지난주": "지난주", "지지난주": "지지난주", "다음주": "다음 주"}


def _fmt_range(p) -> str:
    return f"{p[0]} ~ {p[1]}"


def _month_range(d: date) -> tuple[date, date]:
    nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return d.replace(day=1), nxt - timedelta(days=1)


def resolve_period(question: str, now: date, parse, report: dict | None = None, previous: dict | None = None,
                   base: tuple[date, date] | None = None, llm_period: tuple | None = None) -> PeriodRef:
    """질문이 가리키는 기간. parse: 기존 날짜 해석 함수(parse_period_text(text, now)).
    report: {'period', 'compare', 'basis', 'mode'} / previous: 직전 조회 문맥 / base: 리포트가 없을 때 기본 기간."""
    t = _compact(question)
    rep_period = report.get("period") if report else None
    rep_basis = (report or {}).get("basis", "previous")
    basis = "yoy" if _YOY.search(question) else None
    # 리포트 구간: '리포트의 2주차', (장기 리포트가 있을 때) '2주차'. 'N월 M주차'는 달력 주
    b = _BUCKET.search(t)
    if b and report and (re.search(r"리포트|보고서|구간", t) or report.get("mode") == "long"):
        n = int(b.group(1)) if b.group(1) else _ORD[b.group(2)]
        return PeriodRef("bucket", rep_period, f"기존 리포트 {n}주차 구간", rep_basis, bucket=n)
    if report and re.search(r"비교\s*기간", question) and not _YOY.search(question):
        return PeriodRef("report_compare", report.get("compare"), "기존 리포트 비교 기간", rep_basis)
    if report and _REPORT_REF.search(question):
        return PeriodRef("report", rep_period, "기존 리포트 분석 기간", basis or rep_basis)
    # '지난주보다', '지난달 대비' — 비교 대상 기간을 직접 말함: 현재 기간은 그 다음 달력 기간(또는 함께 말한 기간)
    hint = _CMP_HINT.search(t)
    rest = question
    compare, compare_label = None, ""
    if hint:
        word = hint.group(1)
        rest = re.sub(r"(지지난\s*주|지난\s*주|저번\s*주|지난\s*달|저번\s*달|전월)\s*(?:보다|대비|에\s*비해|(?:와|과|랑|이랑|하고)\s*비교)",
                      " ", question)
        if word != "전월":
            p = parse(word, now)
            compare, compare_label = (p[0], p[1]), p[2]
    if basis == "yoy":
        rest = _YOY.sub(" ", rest)
    # 올해 / (비교 표현이 아닌) 작년
    if re.search(r"올해|금년", rest):
        return PeriodRef("explicit", (date(now.year, 1, 1), date(now.year, 12, 31)), "올해", basis or "previous",
                         compare=compare, compare_label=compare_label)
    if re.search(r"작년|지난\s*해|전년", rest):
        return PeriodRef("explicit", (date(now.year - 1, 1, 1), date(now.year - 1, 12, 31)), "작년", "previous",
                         compare=compare, compare_label=compare_label)
    parsed = parse(_NOT_DATE.sub(" ", rest), now)
    if parsed:
        ref = PeriodRef("explicit", (parsed[0], parsed[1]), _LABEL.get(parsed[2], parsed[2]), basis or "previous",
                        compare=compare, compare_label=compare_label)
    elif hint:
        word = hint.group(1)
        if word in ("지난주", "저번주", "지지난주"):
            cur = parse("이번주", now)
            cur = (cur[0], cur[1], "이번 주")
        elif word in ("지난달", "저번달"):
            cur = parse("이번달", now)
        else:
            cur = None
        ref = (PeriodRef("explicit", (cur[0], cur[1]), cur[2], "previous", compare=compare, compare_label=compare_label)
               if cur else None)
    else:
        ref = None
    if ref is None:
        if previous and previous.get("period") and _CONTINUE.search(rest):
            ref = PeriodRef("context", tuple(previous["period"]), previous.get("label", "직전 조회 기간"),
                            basis or previous.get("basis", "previous"), bucket=previous.get("bucket"))
            if previous.get("kind") in ("report", "report_compare", "bucket"):
                ref.kind = previous["kind"]
        elif llm_period and llm_period[0]:
            s, e = llm_period[0], llm_period[1] or llm_period[0]
            ref = PeriodRef("explicit", (min(s, e), max(s, e)), "요청 기간", basis or "previous")
        elif report:
            ref = PeriodRef("report", rep_period, "기존 리포트 분석 기간", basis or rep_basis, default=not basis)
        elif base:
            ref = PeriodRef("base", base, "데이터가 있는 가장 최근 주", basis or "previous", default=not basis)
        else:
            ref = PeriodRef("none", None, "")
    if hint and hint.group(1) == "전월" and ref.period:
        prev_month_end = ref.period[0].replace(day=1) - timedelta(days=1)
        ref.compare, ref.compare_label = _month_range(prev_month_end), "전월"
    return ref


# ── 3) 정량 데이터 사전 조회 ────────────────────────────────────────────────
@dataclass
class Lookup:
    ref: PeriodRef
    status: str                              # ok / partial / none / skipped / error
    period: tuple[date, date] | None = None  # 실제 집계한 기간 (데이터 제공 범위로 자른 기간)
    snapshot: dict | None = None             # 이번 기간 기준값 (공개용)
    verify_snapshot: dict | None = None      # 후속 답변 검증에 쓸 기준값 (비교 대상을 직접 말했으면 그 값으로 교체)
    notes: list[str] = field(default_factory=list)
    reused: bool = False
    computed: bool = False
    compare_entries: dict | None = None      # 직접 말한 비교 기간의 current.* 값
    compare_period: tuple[date, date] | None = None


class _NoCompute(Exception):
    pass


def _no_load():
    raise _NoCompute


def _clip(period, coverage, now):
    """요청 기간 → (집계 기간 또는 None, 안내 문구들). 데이터 범위 밖·오늘 이후는 0 으로 채우지 않는다."""
    s, e = period
    notes = []
    cov0, cov1 = coverage
    last = min(cov1, now)
    a, b = max(s, cov0), min(e, last)
    if a > b:
        return None, [f"요청하신 기간({_fmt_range(period)})은 원본 데이터가 없어 확인할 수 없습니다. "
                      f"현재 조회 가능한 데이터 기간은 {cov0} ~ {cov1} 입니다."]
    if a > s:
        notes.append(f"{s} ~ {a - timedelta(days=1)} 은(는) 데이터 제공 기간({cov0}부터) 이전이라 포함되지 않았습니다.")
    if b < e:
        missing = [f"{b + timedelta(days=1)} ~ {min(e, now)}" if b < min(e, now) else None,
                   f"{max(now + timedelta(days=1), b + timedelta(days=1))} ~ {e}" if e > now else None]
        if missing[0]:
            notes.append(f"데이터가 {cov1} 까지 제공되어 {missing[0]} 은(는) 포함되지 않았습니다.")
        if missing[1]:
            notes.append(f"{missing[1]} 은(는) 아직 지나지 않은 날짜라 포함되지 않았습니다.")
    if (a, b) != (s, e):
        notes.insert(0, f"{a} ~ {b} ({(b - a).days + 1}일) 값만 집계한 **부분 집계**입니다.")
    return (a, b), notes


def lookup(ref: PeriodRef, ctx: FollowupContext, cache: dict, coverage: tuple[date, date], now: date,
           loader=load_source, version_fn=data_version, allow_compute: bool = True) -> Lookup:
    """기존 기준값(리포트 snapshot·세션 캐시) 재사용, 없으면 원본 CSV 독립 재계산 (get_snapshot).
    allow_compute=False: 이미 있는 기준값만 쓴다 (정의 질문의 계산 예시 — 원본 전체 재계산 안 함)."""
    if not ref.period:
        return Lookup(ref, "none", notes=["기존 리포트에 비교 기간이 없습니다 (비교 기간 데이터 없음)."]
                      if ref.kind == "report_compare" else [])
    load = loader if allow_compute else _no_load
    if ref.kind in ("report", "report_compare", "bucket"):
        # 리포트 범위: 리포트 기준값(분석 기간·비교 기간·구간)을 그대로 재사용 — 비교 기간도 리포트 기준값의 previous 값
        period, notes = (tuple(ctx.period) if ref.kind != "report" else tuple(ref.period)), []
        basis = ctx.basis if ref.kind != "report" else ref.basis
    else:
        period, notes = _clip(tuple(ref.period), coverage, now)
        basis = ref.basis
        if period is None:
            return Lookup(ref, "none", notes=notes)
    try:
        snap, reused, computed = get_snapshot(ctx, period, basis, cache, load, version_fn)
        partial = ref.kind not in ("report_compare", "bucket") and period != tuple(ref.period)
        out = Lookup(ref, "partial" if partial else "ok", period, snap, snap, notes, reused, computed)
        if ref.compare:
            cperiod, cnotes = _clip(ref.compare, coverage, now)
            if cperiod is None:
                out.notes += [f"비교 대상 {ref.compare_label}: " + n for n in cnotes]
            else:
                csnap, r2, c2 = get_snapshot(ctx, cperiod, "previous", cache, load, version_fn)
                out.compare_period, out.computed = cperiod, out.computed or c2
                out.compare_entries = {k[len("current."):]: v for k, v in csnap["values"].items() if k.startswith("current.")}
                out.verify_snapshot = _with_compare(snap, out.compare_entries, cperiod,
                                                    same_length=(cperiod[1] - cperiod[0]) == (period[1] - period[0]))
                if (cperiod[1] - cperiod[0]) != (period[1] - period[0]):
                    out.notes.append(f"이번 기간({(period[1] - period[0]).days + 1}일)과 비교 기간({(cperiod[1] - cperiod[0]).days + 1}일)의 "
                                     "길이가 달라 증감률은 계산하지 않았습니다.")
        return out
    except _NoCompute:
        return Lookup(ref, "skipped")
    except Exception:  # noqa: BLE001 — 조회 실패는 답변 거절이 아니라 '확인 불가' 안내로
        return Lookup(ref, "error", notes=["원본 데이터 조회 중 오류가 나 수치를 확인하지 못했습니다."])


def _with_compare(snap: dict, entries: dict, cperiod, same_length: bool) -> dict:
    """비교 대상을 직접 말한 질문: 검증용 기준값의 비교 기간 값을 그 기간 값으로 바꾼다 (공개용 값만 복사)."""
    v = copy.deepcopy(snap)
    v["compare_period"] = _fmt_range(cperiod)
    for key in [k for k in v["values"] if k.startswith(("previous.", "delta."))]:
        v["values"].pop(key)
    for metric, entry in entries.items():
        v["values"][f"previous.{metric}"] = entry
        cur = snap["values"].get(f"current.{metric}")
        if cur and "." not in metric:
            v["values"][f"delta.{metric}"] = (delta_entry(cur, entry, pp=metric == "conversion_pct") if same_length
                                              else {"status": "unknown", "unit": "%p" if metric == "conversion_pct" else "%"})
    return v


# ── 4) 지표 정의·공식 (기존 RAG) ─────────────────────────────────────────────
# 개념 → 기준 문서 표의 행 이름(앞부분 일치) / 함께 쓸 보충 설명 줄 키워드
_DEF_ROWS = {
    "revenue": ["총매출"], "gross_revenue": ["총매출"], "refund_amount": ["총매출"], "refund_count": ["총매출", "결제 건수"],
    "payment_count": ["결제 건수"], "paying_users": ["결제 사용자"], "active_users": ["활성 사용자"],
    "arppu": ["ARPPU"], "conversion_pct": ["결제 전환율"], "delta": ["증감률"], "share": ["상품별 매출 비중"],
    "package_revenue": ["상품별 매출 비중"], "ranking": ["인기 순위", "인기 아이템"], "wear_users": ["착용 사용자 수"],
    "wear_count": ["착용 횟수"], "trend_hit": ["트렌드 적중"], "trend_miss": ["트렌드 미반영"], "trend_gap": ["트렌드 공백"],
    "internal_only": ["내부 단독 인기"], "new_item": ["신규 아이템"], "unpopular": ["비인기 아이템"], "sample": ["표본 부족"],
}
_DEF_NOTES = {"delta": ["증감률"], "ranking": ["순위는"], "revenue": ["금액은"]}
EXAMPLE_PRIORITY = ["arppu", "conversion_pct", "revenue", "paying_users", "active_users", "payment_count",
                    "refund_amount", "refund_count", "gross_revenue"]
_DEF_FORMULA = {"arppu": ("ARPPU", "revenue", "paying_users", "÷"), "conversion_pct": ("결제 전환율", "paying_users", "active_users", "÷")}


def _table_rows(text: str):
    """청크 본문의 마크다운 표 → (헤더, 행 셀) 목록."""
    header = None
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if not line.startswith("|"):
            header = None
            continue
        cells = [c.strip().replace("**", "") for c in line.strip().strip("|").split("|")]
        if i + 1 < len(lines) and re.match(r"^\|[\s:\-|]+\|?$", lines[i + 1]):
            header = cells
            continue
        if header and not re.match(r"^[\s:\-|]+$", line.strip("|")):
            yield header, cells


def _row_text(header, cells) -> tuple[str, str]:
    if cells and re.fullmatch(r"[A-Z]+-\d+-\d+", cells[0]):
        header, cells = header[1:], cells[1:]
    name = cells[0]
    parts = [f"{h}: {v}" for h, v in zip(header[1:], cells[1:]) if v and v not in ("—", "-")]
    return name, f"{name} — " + ", ".join(parts)


def definitions(concepts: list[str], question: str = "", limit: int = 8) -> tuple[list[str], list[str]]:
    """개념 → (공개 가능한 정의·공식 줄, 참고한 섹션 ID). 기존 RAG 검색(retrieve)으로 관련 섹션을 먼저 찾고,
    그 섹션에서 질문한 지표의 행만 고른다 (문서 전체·지침 원문을 프롬프트에 넣지 않음)."""
    wanted = [c for c in concepts if c in _DEF_ROWS]
    if not wanted:
        return [], []
    names = [n for c in wanted for n in _DEF_ROWS[c]]
    try:
        hits = retrieve(" ".join([question] + names), k=4, doc_id="BASELINE")
    except Exception:  # noqa: BLE001 — 기준 문서를 못 읽으면 정의 근거 없이 진행 (답변 LLM 은 '기준 없음'으로 안내)
        return [], []
    rest = [c for c in load_chunks() if c.doc_id == "BASELINE" and c not in hits]
    lines, used, seen = [], [], set()
    for chunk in hits + rest:  # 검색 순위가 높은 섹션 먼저, 못 찾은 행만 나머지 섹션에서
        if chunk.section_id in ("BL-00", "BL-99", "BL-12", "BL-13"):
            continue  # 문서 사용 규칙·변경 이력·금지 사항·역할 분리(내부 처리 방식)는 답변 근거로 쓰지 않음
        for header, cells in _table_rows(chunk.text):
            name, text = _row_text(header, cells)
            base = re.sub(r"\(.*?\)", "", name).strip()  # '결제 사용자(Paying User)' → '결제 사용자'
            if base in {x for n in names for x in (n, n + " 수")} and name not in seen and len(lines) < limit:
                seen.add(name)
                lines.append("- " + re.sub(r"\[[A-Z]+-\d+(?:-\d+)?\]\s*|⚠️.*", "", text).strip())
                used.append(chunk.section_id)
        for c in wanted:
            for key in _DEF_NOTES.get(c, []):
                for line in chunk.text.splitlines():
                    if line.startswith("- ") and key in line and line not in seen and len(lines) < limit:
                        seen.add(line)
                        lines.append("- " + re.sub(r"\*\*|\[[A-Z]+-\d+(?:-\d+)?\]\s*", "", line[2:]).strip())
                        used.append(chunk.section_id)
    return lines, list(dict.fromkeys(used))


# ── 5) 확인된 값 → 문장 ─────────────────────────────────────────────────────
_STATUS_TEXT = {"masked": "5명 미만(비공개)", "na": "비교 불가(비교 기간 값 0)", "no_compare": "비교 기간 데이터 없음",
                "unknown": "원본 데이터로 확인 불가"}


def _value(entry: dict | None, signed: bool = False) -> str:
    if not entry:
        return "확인 불가"
    if entry.get("status") == "ok":
        return fmt_value(Decimal(entry["value"]), entry.get("unit", ""), signed=signed)
    return _STATUS_TEXT.get(entry.get("status"), "확인 불가")


def _expand(metric: str, comparing: bool) -> list[str]:
    if comparing:
        return [metric]
    return {"revenue": ["revenue", "gross_revenue", "refund_amount"],
            "arppu": ["arppu", "revenue", "paying_users"],
            "conversion_pct": ["conversion_pct", "paying_users", "active_users"]}.get(metric, [metric])


def period_line(look: Lookup) -> str:
    ref = look.ref
    head = f"**{ref.label}({_fmt_range(ref.period)})** 기준입니다." if ref.period else ""
    if ref.kind == "bucket" and look.snapshot:
        b = _bucket(look)
        head = (f"**기존 리포트 {ref.bucket}번째 구간({b['period']})** 기준입니다." if b else
                f"기존 리포트({_fmt_range(ref.period)})에는 {ref.bucket}번째 구간이 없습니다.")
    return head


def _bucket(look: Lookup) -> dict | None:
    buckets = (look.snapshot or {}).get("buckets") or []
    n = look.ref.bucket or 0
    return buckets[n - 1] if 0 < n <= len(buckets) else None


def facts(plan: QuestionPlan, look: Lookup, names: dict | None = None) -> list[str]:
    """요청 지표의 확인된 값 (5명 미만은 '5명 미만', 계산 불가·확인 불가는 사유). 질문에 필요한 지표만."""
    snap = look.snapshot
    if not snap:
        return []
    values = snap["values"]
    comparing = "comparison" in plan.types
    lines: list[str] = []
    if look.ref.kind == "bucket":
        b = _bucket(look)
        if not b:
            return []
        for m in plan.metrics:
            for k in _expand(m, False):
                if k in b and isinstance(b[k], dict):
                    lines.append(f"- {METRIC_NAMES.get(k, k)}: {_value(b[k])}")
                elif k == m:
                    lines.append(f"- {METRIC_NAMES.get(k, k)}: 리포트 구간별 값에 없는 지표입니다 (구간 값: 총매출·결제 건수·결제 사용자 수·활성 사용자 수)")
        return list(dict.fromkeys(lines))
    role = "previous" if look.ref.kind == "report_compare" else "current"
    if look.compare_entries is not None:
        cmp_label = f"{look.ref.compare_label}({_fmt_range(look.compare_period)})"
        prev_of = lambda m: look.compare_entries.get(m)  # noqa: E731
        delta_of = lambda m: (look.verify_snapshot or snap)["values"].get(f"delta.{m}")  # noqa: E731
    else:
        cp = snap.get("compare_period")
        basis = "전년 동기" if snap.get("compare_basis") == "yoy" else "직전 같은 길이 기간"
        cmp_label = f"비교 기간({basis}, {cp})" if cp else "비교 기간"
        prev_of = lambda m: values.get(f"previous.{m}")  # noqa: E731
        delta_of = lambda m: values.get(f"delta.{m}")  # noqa: E731
    for m in plan.metrics:
        name = METRIC_NAMES.get(m, UNSUPPORTED_NAMES.get(m, m))
        if m not in SUPPORTED:
            lines.append(f"- {name}: 원본 데이터 독립 계산 지표가 아니라 확인된 값이 없습니다.")
            continue
        if m == "ranking":
            lines.append("- 인기 유료 아이템 순위 (착용 사용자 수 기준):")
            lines += _rank_lines(snap, 5)
            continue
        if comparing and role == "current":
            lines.append(f"- {name}: {_value(values.get(f'current.{m}'))}")
            lines.append(f"- {cmp_label} {name}: {_value(prev_of(m))}" if prev_of(m) or not look.compare_entries
                         else f"- {cmp_label} {name}: 확인 불가")
            d = delta_of(m)
            if d and d.get("status") != "unknown":
                lines.append(f"- 증감: {_value(d, signed=True)}")
            continue
        for k in _expand(m, False):
            lines.append(f"- {METRIC_NAMES.get(k, k)}: {_value(values.get(f'{role}.{k}'))}")
        if m in _DEF_FORMULA:
            lines += _formula_example(m, values, role)
    for item in plan.items:
        name = next((n for n, i in (names or {}).items() if i == item), item)
        lines.append(f"- {name} 착용 사용자 수: {_value(values.get(f'item.{item}.current.wear_users'))}, "
                     f"착용 횟수: {_value(values.get(f'item.{item}.current.wear_count'))}")
    return list(dict.fromkeys(lines))


def _formula_example(metric: str, values: dict, role: str) -> list[str]:
    """ARPPU·전환율 계산 예시 — 공개된 값으로만. 분모가 5명 미만이면 예시를 만들지 않는다 (역산 방지)."""
    label, num, den, op = _DEF_FORMULA[metric]
    a, b, r = values.get(f"{role}.{num}"), values.get(f"{role}.{den}"), values.get(f"{role}.{metric}")
    if not (a and b and r):
        return []
    if "masked" in (a.get("status"), b.get("status"), r.get("status")):
        return [f"- {METRIC_NAMES[den]}가 5명 미만이라 {label} 계산 예시는 제공하지 않습니다."]
    if a.get("status") != "ok" or b.get("status") != "ok" or r.get("status") != "ok":
        return []
    if Decimal(b["value"]) == 0:
        return [f"- {METRIC_NAMES[den]}가 0명이라 기존 산출 기준에 따라 {label}는 {_value(r)}으로 표기합니다."]
    tail = " × 100" if metric == "conversion_pct" else ""
    return [f"- 계산: {_value(a)} {op} {_value(b)}{tail} = 약 {_value(r)}"]


def direct_answer(plan: QuestionPlan, look: Lookup, names: dict | None = None, defs: list[str] | None = None) -> str:
    """단순 사실형 답변 (Python 직접 작성). 확인된 값과 기간·부분 집계 안내만 쓰고 해석은 덧붙이지 않는다."""
    parts = []
    if defs:
        parts.append("**지표 기준**\n" + "\n".join(defs))
    if look.status == "none" or not look.snapshot:
        parts.append(" ".join(look.notes) or "요청하신 기간의 데이터를 확인할 수 없습니다.")
        return "\n\n".join(parts)
    head = period_line(look)
    body = facts(plan, look, names)
    notes = "\n".join(f"- {n}" for n in look.notes)
    parts.append("\n".join(x for x in (head, notes) if x))
    if body:
        parts.append("\n".join(body))
    return "\n\n".join(parts)


def evidence(plan: QuestionPlan, look: Lookup | None, names: dict | None = None) -> str:
    """LLM 근거 블록 — 질문에 필요한 지표의 확인된 값만 (원본 행·전체 JSON 아님)."""
    if not look:
        return "(이번 질문에 필요한 추가 조회 없음)"
    if look.status in ("none", "error") or not look.snapshot:
        return "\n".join(f"- {n}" for n in look.notes) or "(조회 결과 없음)"
    lines = [f"- 조회 기간: {look.ref.label} {_fmt_range(look.ref.period)}"
             + (f" → 집계 기간 {_fmt_range(look.period)}" if look.status == "partial" else "")]
    lines += [f"- {n}" for n in look.notes]
    lines += facts(plan, look, names)
    return "\n".join(lines)


_REFUSAL_LIKE = re.compile(r"확인할\s*수\s*없|확인이\s*어렵|알\s*수\s*없|제공(?:되지|하지)\s*않|데이터가\s*없|파악할\s*수\s*없")


def refuses(answer: str) -> bool:
    return bool(_REFUSAL_LIKE.search(answer))
