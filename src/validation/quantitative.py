"""[정량 검증] A(원본 CSV 독립 재계산) ↔ B(analysis JSON) ↔ C(리포트 초안) 대조 + 기존 검증 Agent 연결.

- A 가 기준이다. B·C 가 서로 같아도 A 와 다르면 실패 (분석 단계 계산 오류).
- 판정(QuantResult.status):
    pass           — 필수 지표를 포함해 대조한 수치가 모두 일치
    draft_error    — 초안만 틀림 (분석 결과는 맞음) → 기존 revise 경로
    analysis_error — analysis JSON 이 원본과 다름 → 기존 need_data(내부 재집계) 1회, 같은 오류가 반복되면 운영자 검토
    unverifiable   — 원본 완전성을 확인할 수 없어 필수 지표를 검증 못 함 → need_data 1회 후 운영자 검토
    source_error   — 원본 CSV 손상·누락 또는 검증 실행 오류 → 운영자 검토 (통과 처리 금지)
- LLM 을 호출하지 않는다. 피드백·요약에는 5명 미만 실제 값, 사용자 ID 를 넣지 않는다.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from decimal import Decimal

from src.validation.extractors import (METRIC_NAMES, UNIT_FAMILY, Claim, analysis_claims, analysis_period_info,
                                       markdown_claims, parse_observed, period_lines, unit_norm)
from src.validation.period import BASIS_LABELS, check_buckets, parse_range, spec_from_state
from src.validation.reference import POLICY_VERSION, SourceDataError, build_reference, load_source

logger = logging.getLogger(__name__)

MAX_QUANT_FEEDBACK = 6    # 검증 피드백 10개 제한 안에서 정량 검증 몫
RECOLLECT_ITEM = "기본 집계 재계산(개인정보 제외) — 정량 검증 불일치"


@dataclass
class Finding:
    source: str          # analysis / draft / answer / reference
    kind: str            # mismatch / unit / privacy / rank / period / missing / unverifiable / future_actual / data
    key: str
    location: str
    feedback: str        # [VC-07] 형식 한 줄 (개인정보·소수 인원 실제 값 없음)
    claim: Claim | None = None


@dataclass
class QuantResult:
    status: str                              # pass / draft_error / analysis_error / unverifiable / source_error
    findings: list[Finding] = field(default_factory=list)
    checked: int = 0
    matched: int = 0
    unverifiable: int = 0
    snapshot: dict | None = None
    data_version: str | None = None
    note: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "pass"

    def feedback(self) -> list[str]:
        """중복 없이 최대 MAX_QUANT_FEEDBACK 줄."""
        lines, seen = [], set()
        for f in self.findings:
            if f.feedback not in seen:
                seen.add(f.feedback)
                lines.append(f.feedback)
        if len(lines) > MAX_QUANT_FEEDBACK:
            rest = len(lines) - (MAX_QUANT_FEEDBACK - 1)
            lines = lines[:MAX_QUANT_FEEDBACK - 1] + [
                f"[VC-01-1] 정량 검증 — 그 밖의 수치 문제 {rest}건 — 분석 결과(원본 재계산과 일치하는 값)를 그대로 인용"]
        return lines

    def summary(self) -> dict:
        """verification['quantitative'] 에 남길 요약 (값 없이 위치·종류만 + 공개용 기준값)."""
        return {"status": self.status, "checked": self.checked, "matched": self.matched,
                "failed": len([f for f in self.findings if f.kind not in ("unverifiable",)]),
                "unverifiable": self.unverifiable, "policy_version": POLICY_VERSION,
                "data_version": self.data_version, "note": self.note,
                "findings": [{"source": f.source, "kind": f.kind, "key": f.key, "location": f.location}
                             for f in self.findings][:30],
                "reference": self.snapshot}


# ── 값 비교 ─────────────────────────────────────────────────────────────────
def _fmt(value: Decimal, unit: str, signed: bool = False) -> str:
    if unit in ("%", "%p"):
        q = value.quantize(Decimal("0.1"))
        text = f"{q:+.1f}" if signed else f"{q:.1f}"
        return text.replace("-", "−") + unit
    q = int(value.quantize(Decimal(1)))
    return (f"{q:+,}" if signed else f"{q:,}") + unit


fmt_value = _fmt  # 공개 이름 (후속 답변 확인 값 표시용)


def _label(claim: Claim) -> str:
    key = claim.key
    period = ("비교 기간 " if ".previous." in f".{key}." or key.startswith("previous.") else
              "증감 " if key.startswith("delta.") else "주 평균 " if key.startswith("week_avg.") else "")
    return f"{METRIC_NAMES.get(claim.metric, claim.metric)}{'(' + period.strip() + ')' if period else ''}"


def _within(observed: Decimal, decimals: int, scale: int, cands: list[Decimal]) -> bool:
    """표시 정밀도 안에서 후보값(정확값·정책 반올림값) 중 하나와 일치하는지.
    소수 d 자리 표기는 ±0.5×10^-d, 만·천·억 단위 정수 표기는 그 단위 미만 차이(반올림·버림)까지 인정."""
    if scale > 1 and decimals == 0:
        tol = Decimal(scale)
        return any(abs(observed - c) < tol for c in cands)
    tol = Decimal(5) * Decimal(10) ** (-(decimals + 1)) * scale + Decimal("1e-9")
    return any(abs(observed - c) <= tol for c in cands)


def _expected_entry(snapshot: dict, key: str) -> dict | None:
    if key.startswith("bucket:"):
        period, metric = key[len("bucket:"):].rsplit(".", 1)
        for b in snapshot.get("buckets", []):
            if b["period"] == period:
                if b.get("complete") is False:
                    return {"status": "unknown", "unit": ""}
                if metric == "days":
                    return {"status": "ok", "value": str(b["days"]), "unit": "일"}
                return b.get(metric)
        return {"status": "missing_bucket"}
    return snapshot.get("values", {}).get(key)


def compare_claim(claim: Claim, snapshot: dict) -> tuple[str, Finding | None]:
    """Claim 1건 → (결과, Finding). 결과: match / fail / unverifiable / skip."""
    src = claim.source
    where = f"정량 검증 · {claim.location}"
    if claim.kind == "rank":
        return _compare_rank(claim, snapshot, where)
    if claim.kind == "top_items":
        return _compare_top_item(claim, snapshot, where)
    if claim.kind == "bucket_status":
        exp = _expected_entry(snapshot, claim.key.replace(".status", ".days"))
        period = claim.key[len("bucket:"):].rsplit(".", 1)[0]
        b = next((x for x in snapshot.get("buckets", []) if x["period"] == period), None)
        if not b:
            return "fail", Finding(src, "period", claim.key, claim.location,
                                   f"[VC-09-1] {where} — 구간 기간({period})이 기간 정책상 구간과 다름 — 구간 나누기 재계산", claim)
        if str(claim.raw) != b["status"]:
            return "fail", Finding(src, "mismatch", claim.key, claim.location,
                                   f"[VC-09-4] {where} — 구간 상태 '{claim.raw}' 가 원본 기준 '{b['status']}' 와 다름 — 부분 구간 여부 수정", claim)
        return "match", None
    exp = _expected_entry(snapshot, claim.key)
    if exp is None:
        return "skip", None  # 기준값을 만들지 않는 항목 (예: 원본에 없는 상품 유형) — 검증 수로 세지 않음
    if exp.get("status") == "missing_bucket":
        return "fail", Finding(src, "period", claim.key, claim.location,
                               f"[VC-09-1] {where} — 기간 정책에 없는 구간 — 구간 나누기(주별 7일·월별 달력) 재확인", claim)
    obs = parse_observed(claim.raw, claim.sign_known)
    name = _label(claim)
    status = exp.get("status")
    exp_unit = exp.get("unit") or ""
    if status == "unknown":
        return "unverifiable", Finding(src, "unverifiable", claim.key, claim.location,
                                       f"[VC-01-8] {where} — {name}: 원본 데이터가 기간 전체를 덮지 않아 검증 불가 — 데이터 확인 필요", claim)
    if obs.kind in ("unreadable", "empty"):
        if src == "analysis" and claim.raw is None and status in ("no_compare",):
            return "match", None
        return "fail", Finding(src, "mismatch", claim.key, claim.location,
                               f"[VC-01-1] {where} — {name} 표기를 수치로 읽을 수 없음 — 숫자와 단위로 표기", claim)
    # 단위: 표기 단위(또는 선언 단위)가 지표 단위와 다른 계열이면 오류 (숫자가 같아도 불일치)
    seen_unit = obs.unit or unit_norm(claim.unit) or unit_norm(claim.declared_unit)
    if obs.kind == "number" and seen_unit and exp_unit and UNIT_FAMILY.get(seen_unit, seen_unit) != UNIT_FAMILY.get(exp_unit, exp_unit):
        return "fail", Finding(src, "unit", claim.key, claim.location,
                               f"[VC-02-9] {where} — {name} 단위 오류('{seen_unit}') — {exp_unit} 단위로 표기", claim)
    if status == "masked":
        if obs.kind in ("masked", "na"):
            return "match", None
        # 실제 값은 절대 적지 않는다 ([VC-05-3])
        return "fail", Finding(src, "privacy", claim.key, claim.location,
                               f"[VC-05-3] {where} — 5명 미만 집단의 {name}이(가) 숫자로 표기됨 — '5명 미만' 또는 '비공개(5명 미만)'으로 표기", claim)
    if status in ("na", "no_compare"):
        if obs.kind in ("na", "no_compare", "masked"):
            return "match", None
        why = "비교 기간 데이터가 없어" if status == "no_compare" else "분모가 0이라"
        return "fail", Finding(src, "mismatch", claim.key, claim.location,
                               f"[VC-01-6] {where} — {why} 계산할 수 없는 {name}에 수치가 있음 — '비교 불가'로 표기하거나 삭제", claim)
    # status == ok
    cands = [Decimal(exp["value"])] + [Decimal(a) for a in exp.get("alts", [])]
    expected_text = _fmt(cands[0], exp_unit, signed=claim.key.startswith("delta."))
    if obs.kind != "number":
        return "fail", Finding(src, "mismatch", claim.key, claim.location,
                               f"[VC-01-1] {where} — {name}이(가) '{claim.raw}'로 표기됐지만 원본 기준 값은 {expected_text} — 수치로 표기", claim)
    value = obs.value
    if not obs.sign_known:
        value = abs(value)
        cands = [abs(c) for c in cands]
    if _within(value, obs.decimals, obs.scale, cands):
        return "match", None
    kind = "analysis" if src == "analysis" else "draft"
    msg = ("분석 결과 계산값이 원본 CSV 독립 재계산 값과 다름(분석 단계 오류)" if kind == "analysis"
           else "원본 CSV 독립 재계산 값과 다름")
    return "fail", Finding(src, "mismatch", claim.key, claim.location,
                           f"[{'VC-09-1' if claim.key.startswith('bucket:') else 'VC-01-1'}] {where} — {name} {msg} — 원본 기준 {expected_text}", claim)


def _compare_rank(claim: Claim, snapshot: dict, where: str):
    scope = claim.key.split(".", 1)[1]
    ranking = snapshot.get("ranking_all" if scope == "all" else "ranking_paid", [])
    name = claim.extra.get("name") or claim.item_id
    if not ranking:
        return "unverifiable", Finding(claim.source, "unverifiable", claim.key, claim.location,
                                       f"[VC-01-8] {where} — 인기 순위를 원본으로 확인할 수 없음 — 데이터 확인 필요", claim)
    if claim.rank is None:
        return "fail", Finding(claim.source, "rank", claim.key, claim.location,
                               f"[VC-01-1] {where} — 순위 표기를 읽을 수 없음 — 숫자 순위로 표기", claim)
    pos = next((i for i, r in enumerate(ranking, 1) if r["item_id"] == claim.item_id), None)
    if pos is None:
        if scope == "paid" and any(r["item_id"] == claim.item_id for r in snapshot.get("ranking_all", [])):
            return "fail", Finding(claim.source, "rank", claim.key, claim.location,
                                   f"[VC-01-1] {where} — 기본 지급(무료) 아이템 '{name}'이(가) 인기 순위에 포함됨 — 유료·이벤트 아이템 기준 순위로 수정 (BL-05-5)", claim)
        return "fail", Finding(claim.source, "rank", claim.key, claim.location,
                               f"[VC-01-4] {where} — 순위 아이템 '{name}'을(를) 원본 아이템 목록에서 찾을 수 없음 — 원본 아이템명으로 표기", claim)
    group = ranking[pos - 1]["group"]
    positions = [i for i, r in enumerate(ranking, 1) if r["group"] == group]
    if claim.rank in positions:
        return "match", None
    expect = f"{positions[0]}위" if len(positions) == 1 else f"{positions[0]}~{positions[-1]}위(동점)"
    return "fail", Finding(claim.source, "rank", claim.key, claim.location,
                           f"[VC-01-1] {where} — '{name}' {claim.rank}위 표기, 원본 기준 {expect} — 착용 사용자 수→착용 횟수 기준 순위로 수정 (BL-04-5)", claim)


def _compare_top_item(claim: Claim, snapshot: dict, where: str):
    period = claim.key[len("bucket:"):].rsplit(".", 1)[0]
    b = next((x for x in snapshot.get("buckets", []) if x["period"] == period), None)
    if not b or b.get("complete") is False:
        return "unverifiable", Finding(claim.source, "unverifiable", claim.key, claim.location,
                                       f"[VC-01-8] 정량 검증 · {claim.location} — 구간 상위 아이템 확인 불가", claim)
    top = b.get("top_items", {})
    if claim.item_id not in top:
        return "fail", Finding(claim.source, "rank", claim.key, claim.location,
                               f"[VC-09-1] {where} — 구간 착용 상위 아이템이 원본 기준 상위 3개와 다름 — 구간 상위 아이템 재계산", claim)
    exp = top[claim.item_id]
    obs = parse_observed(claim.raw)
    if exp["status"] == "masked":
        return ("match", None) if obs.kind == "masked" else ("fail", Finding(
            claim.source, "privacy", claim.key, claim.location,
            f"[VC-05-3] {where} — 5명 미만 착용 인원이 숫자로 표기됨 — '5명 미만'으로 표기", claim))
    if obs.kind == "number" and obs.value == Decimal(exp["value"]):
        return "match", None
    return "fail", Finding(claim.source, "mismatch", claim.key, claim.location,
                           f"[VC-09-1] {where} — 구간 상위 아이템 착용 사용자 수가 원본과 다름 — 원본 기준 {int(Decimal(exp['value'])):,}명", claim)


# ── 기간 검사 ───────────────────────────────────────────────────────────────
def _period_findings(snapshot: dict, analysis: dict | None, draft: str | None) -> list[Finding]:
    out = []
    if analysis:
        info = analysis_period_info(analysis)
        if info.get("period") is not None and info["period"].replace(" ", "") != snapshot["period"].replace(" ", ""):
            out.append(Finding("analysis", "period", "period", "analysis.period",
                               f"[VC-01-3] 정량 검증 · analysis.period — 분석 기간이 요청 기간({snapshot['period']})과 다름 — 요청 기간으로 다시 집계"))
        if info.get("has_compare_key"):
            got, want = info.get("compare_period"), snapshot.get("compare_period")
            if (got or None) != (want or None) and (got or "").replace(" ", "") != (want or "").replace(" ", ""):
                want_text = want or "없음(비교 기간 데이터 없음)"
                out.append(Finding("analysis", "period", "compare_period", "analysis.compare_period",
                                   f"[VC-01-3] 정량 검증 · analysis.compare_period — 비교 기간이 기간 정책({BASIS_LABELS.get(snapshot['compare_basis'])}) 기준 {want_text} 와 다름 — 비교 기간 재계산"))
        basis = str(info.get("compare_basis") or "")
        if snapshot.get("compare_period") and basis:
            wrong = ("전년" in basis and snapshot["compare_basis"] != "yoy") or ("직전" in basis and snapshot["compare_basis"] == "yoy")
            if wrong:
                out.append(Finding("analysis", "period", "compare_basis", "analysis.compare_basis",
                                   f"[VC-01-3] 정량 검증 · analysis.compare_basis — 비교 기준이 요청({BASIS_LABELS[snapshot['compare_basis']]})과 다름 — 비교 기준 수정"))
        mode = info.get("report_mode")
        if mode and mode != snapshot["mode"]:
            out.append(Finding("analysis", "period", "report_mode", "analysis.report_mode",
                               f"[VC-01-3] 정량 검증 · analysis.report_mode — 리포트 유형({mode})이 기간 길이 기준({snapshot['mode']})과 다름 — 리포트 모드 재확인"))
        # 장기: 구간 목록이 정책과 같은지 (누락·중복·임의 변경)
        trend = (analysis.get("trend") or (analysis.get("internal") or {}).get("trend")) if snapshot["mode"] == "long" else None
        if snapshot["mode"] == "long":
            want = [b["period"] for b in snapshot.get("buckets", [])]
            got = [str(r.get("기간")) for r in (trend or {}).get("구간", [])] if isinstance(trend, dict) else []
            if got != want:
                out.append(Finding("analysis", "period", "buckets", "analysis.trend.구간",
                                   f"[VC-09-1] 정량 검증 · analysis.trend.구간 — 장기 리포트 구간({len(got)}개)이 기간 정책상 구간({len(want)}개, {snapshot.get('bucket_unit')}별)과 다름 — 구간 재계산"))
    if draft:
        for n, kind, ranges in period_lines(draft):
            want = {"제안대상": [snapshot.get("target_period")],
                    "분석기간": [snapshot["period"], snapshot.get("compare_period")],
                    "기간": [snapshot["period"], snapshot.get("compare_period")]}[kind]
            want = [w for w in want if w]
            for r in ranges:
                if r in want:
                    continue
                fix = f"{' / '.join(want)} 로 표기" if want else "요청에 없는 기간이므로 이 줄 삭제"
                out.append(Finding("draft", "period", "period_line", f"초안 {n}행",
                                   f"[VC-01-3] 정량 검증 · 초안 {n}행 — 기간 표기 '{r}' 가 원본 기준 기간과 다름 — {fix}"))
    return out


def _future_actual(draft: str, snapshot: dict) -> list[Finding]:
    """운영 제안서: 제안 대상 기간의 수치를 이미 일어난 실적처럼 쓴 문장 ([VC-01-6])."""
    import re
    target = snapshot.get("target_period")
    if not target:
        return []
    t = parse_range(target)
    marks = [target, f"{t[0]:%m/%d}~{t[1]:%m/%d}", f"{t[0].month}/{t[0].day}~{t[1].month}/{t[1].day}", "제안 대상 기간"]
    out = []
    for n, line in enumerate(draft.splitlines(), 1):
        if line.lstrip().startswith(("제안 대상:", "분석 기간:")):
            continue
        for sent in re.split(r"(?<=[.!?])\s+", line):
            if any(m in sent for m in marks) and re.search(r"\d[\d,]*\s*(?:원|명|건|%)", sent) \
                    and re.search(r"기록했|달성했|발생했|증가했|감소했|상승했|하락했|였습니다|었습니다", sent) \
                    and not re.search(r"목표|예상|예측|전망|기대|계획|권장", sent):
                out.append(Finding("draft", "future_actual", "target_period", f"초안 {n}행",
                                   f"[VC-01-6] 정량 검증 · 초안 {n}행 — 제안 대상 기간({target})의 수치를 실제 실적처럼 서술 — 목표·예상치로 명시하거나 삭제"))
                break
    return out


# ── 대조 실행 ───────────────────────────────────────────────────────────────
def extraction_context(snapshot: dict) -> dict:
    return {"period": snapshot["period"], "compare_period": snapshot.get("compare_period"), "mode": snapshot["mode"],
            "buckets": [{"period": b["period"], "label": b["label"]} for b in snapshot.get("buckets", [])],
            "item_names": {it["name"]: it["item_id"] for it in snapshot.get("items", [])}}


def check_claims(claims: list[Claim], snapshot: dict) -> tuple[int, int, int, list[Finding]]:
    """(대조 수, 일치 수, 검증 불가 수, findings)."""
    checked = matched = unverifiable = 0
    findings = []
    for c in claims:
        outcome, f = compare_claim(c, snapshot)
        if outcome == "skip":
            continue
        checked += 1
        matched += outcome == "match"
        unverifiable += outcome == "unverifiable"
        if f:
            findings.append(f)
    return checked, matched, unverifiable, findings


def evaluate(snapshot: dict, analysis: dict | None, draft: str | None, data_version: str | None = None) -> QuantResult:
    """기준값(A) ↔ analysis(B) ↔ 초안(C). 필수 지표 누락·추출 0건은 통과시키지 않는다."""
    ctx = extraction_context(snapshot)
    findings = _period_findings(snapshot, analysis, draft)
    a_claims = analysis_claims(analysis, snapshot.get("items", [])) if analysis is not None else []
    d_claims = markdown_claims(draft, ctx, "draft") if draft is not None else []
    checked = matched = unver = 0
    for claims in (a_claims, d_claims):
        c, m, u, f = check_claims(claims, snapshot)
        checked, matched, unver = checked + c, matched + m, unver + u
        findings += f
    if draft is not None:
        findings += _future_actual(draft, snapshot)
    # 필수 지표: 총매출(이번 기간), 비교 기간이 있으면 비교 기간 값 또는 증감률 ([BL-11] 매출/결제 분석)
    if analysis is not None and not a_claims:
        findings.append(Finding("analysis", "missing", "analysis", "analysis",
                                "[VC-01-8] 정량 검증 · analysis — 분석 결과에서 검증할 정량 지표를 찾지 못함 — 분석 결과(revenue.table 등) 확인"))
    if draft is not None:
        keys = {c.key for c in d_claims}
        if "current.revenue" not in keys:
            findings.append(Finding("draft", "missing", "current.revenue", "매출/결제 분석",
                                    "[VC-01-1] 정량 검증 · 매출/결제 분석 — 이번 기간 총매출 수치를 찾지 못해 대조 불가 — '총매출(원): N원' 형식으로 명시"))
        if snapshot.get("compare_period") and not ({"previous.revenue", "delta.revenue"} & keys):
            findings.append(Finding("draft", "missing", "delta.revenue", "매출/결제 분석",
                                    "[VC-01-1] 정량 검증 · 매출/결제 분석 — 비교 기간 총매출 또는 매출 증감률을 찾지 못해 대조 불가 — '(전주 N원, +x.x%)' 형식으로 병기"))
    required_unknown = any(snapshot["values"].get(k, {}).get("status") == "unknown" for k in ("current.revenue", "current.active_users"))
    status = _status(findings, required_unknown)
    return QuantResult(status, findings, checked, matched, unver, snapshot, data_version or snapshot.get("data_version"))


def _status(findings: list[Finding], required_unknown: bool) -> str:
    hard = [f for f in findings if f.kind != "unverifiable"]
    if any(f.source == "analysis" for f in hard):
        return "analysis_error"
    if required_unknown or (findings and not hard):
        return "unverifiable" if not hard else "draft_error"
    return "draft_error" if hard else "pass"


def run_for_state(state: dict, loader=load_source) -> QuantResult:
    """검증 Agent 용: state → 독립 재계산 → 대조. 어떤 예외도 '통과'로 바꾸지 않고 source_error 로 돌려준다."""
    try:
        src = loader()
    except SourceDataError as e:
        return QuantResult("source_error", [Finding("reference", "data", e.code, "원본 CSV",
                                                    f"[VC-01-8] 정량 검증 · 원본 CSV — {e} — 원본 데이터 확인 후 재실행 (운영자 확인 필요)")],
                           note=f"원본 오류: {e.code}")
    except Exception as e:  # noqa: BLE001 — 검증 실패를 통과로 처리하지 않기 위해 모두 잡는다
        logger.exception("정량 검증 원본 로드 실패")
        return QuantResult("source_error", [Finding("reference", "data", "load", "원본 CSV",
                                                    "[VC-01-8] 정량 검증 · 원본 CSV — 원본 로드 중 오류 — 운영자 확인 필요")],
                           note=f"원본 로드 오류: {type(e).__name__}")
    try:
        st = dict(state)
        if not (st.get("period_start") and st.get("period_end")):
            # 기간 없이 실행된 그래프(main.py) — 분석 결과의 기간을 요청 기간으로 본다 (기준값은 그대로 독립 계산)
            rng = parse_range(analysis_period_info(st.get("analysis") or {}).get("period"))
            if not rng:
                return QuantResult("source_error", [Finding("reference", "period", "period", "요청",
                                                            "[VC-01-3] 정량 검증 · 요청 — 분석 기간을 확인할 수 없음 — 기간을 지정해 다시 생성")],
                                   note="기간 없음")
            st |= {"period_start": rng[0].isoformat(), "period_end": rng[1].isoformat()}
        spec = spec_from_state(st, src.activity_first)
        problems = check_buckets(spec)
        if problems:
            raise ValueError("; ".join(problems))
        ref = build_reference(spec, src)
        return evaluate(ref.snapshot, st.get("analysis"), st.get("draft"), src.version)
    except Exception as e:  # noqa: BLE001
        logger.exception("정량 검증 실행 실패")
        return QuantResult("source_error", [Finding("reference", "data", "run", "정량 검증",
                                                    "[VC-01-8] 정량 검증 — 검증 실행 중 오류 — 운영자 확인 필요 (통과 처리하지 않음)")],
                           note=f"실행 오류: {type(e).__name__}")


# ── 기존 검증 결과와 통합 ─────────────────────────────────────────────────────
def _recollect_request(state: dict) -> dict:
    period = f"{state.get('period_start', '')} ~ {state.get('period_end', '')}".strip(" ~")
    return {"source": "internal", "item": RECOLLECT_ITEM, "period": period,
            "reason": "원본 CSV 독립 재계산 결과와 분석 결과(JSON) 수치 불일치 — 집계 재실행"}


def _already_recollected(state: dict, data_version: str | None) -> bool:
    """같은 원본 버전에서 이미 정량 검증 재집계를 한 번 했는지 (무한 재작성 방지)."""
    done = any(r.get("item") == RECOLLECT_ITEM for r in state.get("request_log", []) or [])
    prev = (state.get("verification") or {}).get("quantitative") or {}
    same_data = prev.get("data_version") in (None, data_version)
    return done and same_data


def merge(result: dict, quant: QuantResult, state: dict, lead: int = 0) -> dict:
    """기존 RAG·LLM 검증 결과(result)에 정량 검증 결과를 합친다.
    - 정량 통과: 기존 결과 유지
    - 정량 실패: passed=False, route 는 pass 로 남지 않게
    - 분석 오류·검증 불가: 같은 원본에서 처음이면 내부 재집계(need_data), 반복이면 운영자 검토
    - 원본 오류: 운영자 검토 (needs_human_review)
    lead: result['feedback'] 앞쪽의 개인정보 경고 줄 수 (그 뒤에 정량 피드백을 넣는다)"""
    result = dict(result)
    result["quantitative"] = quant.summary()
    if quant.ok:
        return _consistent(result)
    feedback = list(result.get("feedback", []))
    qfb = [f for f in quant.feedback() if f not in feedback]
    merged = feedback[:lead] + qfb + feedback[lead:]
    seen, deduped = set(), []
    for f in merged:
        if f not in seen:
            seen.add(f)
            deduped.append(f)
    result["feedback"] = deduped[:10]
    result["passed"] = False
    missing = list(result.get("missing_data", []))
    if quant.status == "source_error":
        result["needs_human_review"] = True
        if result.get("route") == "pass":
            result["route"] = "revise"
    elif quant.status in ("analysis_error", "unverifiable"):
        if _already_recollected(state, quant.data_version):
            result["needs_human_review"] = True  # 같은 잘못된 분석 결과로 재작성 반복 금지
            if result.get("route") == "pass":
                result["route"] = "revise"
        else:
            req = _recollect_request(state)
            if not any(r.get("item") == req["item"] for r in missing):
                missing.append(req)
            result["route"] = "need_data"
    elif result.get("route") == "pass":
        result["route"] = "revise"
    result["missing_data"] = missing if result.get("route") == "need_data" else []
    return _consistent(result)


def _consistent(result: dict) -> dict:
    """passed 와 route 가 모순되지 않게 (passed=False 인데 route=pass 로 최종 통과하는 일 방지)."""
    if not result.get("passed") and result.get("route") == "pass":
        result["route"] = "revise"
    if result.get("route") != "pass":
        result["passed"] = False
    if result.get("route") != "need_data":
        result["missing_data"] = []
    return result
