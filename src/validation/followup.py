"""[정량 검증] 챗봇 후속 질문 답변의 선택적 정량 검증 (LLM 호출 없음).

흐름 (local_demo/chat_app.py 의 handle_followup → checked_answer 에서 답변을 화면에 내기 전에 호출):
1) 답변에서 검증 가능한 서비스 실적 수치(지표·순위·단위)를 꺼낸다. 없으면 기준값을 만들지 않고 그대로 통과 (skipped)
   - 지표 정의·계산 방법 설명, 예시 수치, 목표·예상치, 날짜·항목 번호는 대상이 아님 (extractors 규칙)
2) 질문이 참조하는 기간: 질문에 명시한 다른 기간(날짜·N월·N주차·분기)이 있으면 그 기간, 아니면 현재 리포트 기간
3) 기준값: 같은 세션·같은 리포트·같은 기간·비교 기준·원본 데이터 버전·정책 버전이면 재사용, 아니면 원본 CSV 독립 재계산
   (세션 캐시에는 공개용 기준값 snapshot 만 저장 — 사용자별 원본 행·5명 미만 실제 값 없음)
4) 답변 수치와 기준값 대조 → 결과에 따라
   - 모두 일치: 답변 그대로
   - 5명 미만 인원이 숫자로 나옴: 그 숫자만 '5명 미만'으로 가림 (실제 값은 알리지 않음)
   - 단순 사실형 답변의 수치 오류: Python 이 계산한 확인 값으로 답변을 다시 씀
   - 해석·원인 설명이 섞인 답변의 수치 오류: 틀린 숫자를 [확인 필요]로 가리고, 확인된 수치와
     '검증되지 않은 해석' 안내를 함께 표시 (숫자만 바꿔 끼우지 않음)
   - 검증 불가(원본 범위 밖 등): 해당 수치가 검증되지 않았다고 표시
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from src.validation.extractors import METRIC_NAMES, interpretive, markdown_claims
from src.validation.period import spec_for
from src.validation.quantitative import Finding, check_claims, extraction_context, fmt_value
from src.validation.reference import POLICY_VERSION, build_reference, data_dir, data_version, load_source

DEFINITION_Q = re.compile(r"정의|뜻이|뜻은|의미가|의미는|어떻게\s?계산|계산\s?(?:방법|식|하는\s?법)|공식|산식")
NUMERIC_Q = re.compile(r"얼마|몇\s?(?:명|건|회|퍼센트|%|위|개)|수치|퍼센트|%|비율|증가율|감소율|증감|차이|순위|\d+\s?위|TOP|top|"
                       r"가장\s?인기|인기\s?(?:있는\s?)?아이템")
CACHE_LIMIT = 8
PERIOD_LABEL = {"previous": "직전 같은 길이 기간", "yoy": "전년 동기"}


def question_kind(question: str) -> str:
    """definition(지표 정의·계산법) / numeric(수치 질문) / other(그 밖).
    지표명·동의어·조회 표현·비교 표현을 함께 보는 followup_query.plan_question 규칙을 쓴다
    ('매출 알려줘', '결제 인원은?'도 numeric, '운영 제안 1번'처럼 숫자만 있는 질문은 other)."""
    from src.validation.followup_query import question_kind as _kind
    return _kind(question)


@dataclass
class FollowupContext:
    """후속 질문이 참조하는 리포트."""
    scope_id: str                         # 리포트 ID (리포트 없으면 'base')
    period: tuple[date, date]
    basis: str = "previous"
    target: tuple[date, date] | None = None
    snapshot: dict | None = None          # 리포트 생성 때 검증 Agent 가 만든 공개용 기준값 (재사용 후보)


@dataclass
class FollowupResult:
    text: str
    status: str                           # skipped / pass / corrected / flagged / unverifiable / error
    checked: int = 0
    matched: int = 0
    findings: list[Finding] = field(default_factory=list)
    reused: bool = False                  # 기존 기준값 재사용
    computed: bool = False                # 원본 독립 재계산 실행

    def log_line(self) -> str:
        return (f"status={self.status}, 대조 {self.checked}건, 일치 {self.matched}건, 문제 {len(self.findings)}건, "
                f"기준값 {'재사용' if self.reused else '재계산' if self.computed else '사용 안 함'}")


def item_names(folder=None) -> dict[str, str]:
    """아이템 이름 → ID (items.csv 만 읽음, 사용자 데이터 없음)."""
    path = (folder or data_dir()) / "items.csv"
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        return {r["item_name"]: r["item_id"] for r in csv.DictReader(f)}


def cache_key(scope_id: str, period, basis: str, target, version: str) -> str:
    t = f"{target[0]}~{target[1]}" if target else "-"
    return f"{scope_id}|{period[0]}~{period[1]}|{basis}|{t}|{version}|{POLICY_VERSION}"


def get_snapshot(ctx: FollowupContext, period, basis: str, cache: dict, loader=load_source,
                 version_fn=data_version) -> tuple[dict, bool, bool]:
    """(snapshot, 재사용 여부, 재계산 여부). 원본 버전이 바뀌었거나 기간·비교 기준·리포트가 다르면 재사용하지 않는다."""
    version = version_fn()
    scope = ctx.scope_id if (period == ctx.period and basis == ctx.basis) else f"adhoc:{ctx.scope_id}"
    key = cache_key(scope, period, basis, ctx.target if scope == ctx.scope_id else None, version)
    snap = ctx.snapshot
    if (scope == ctx.scope_id and snap and snap.get("data_version") == version
            and snap.get("policy_version") == POLICY_VERSION
            and snap.get("period") == f"{period[0]} ~ {period[1]}" and snap.get("compare_basis") == basis):
        cache[key] = snap
        return snap, True, False
    if key in cache:
        return cache[key], True, False
    src = loader()
    spec = spec_for(period[0], period[1], basis, src.activity_first, ctx.target if scope == ctx.scope_id else None)
    snap = build_reference(spec, src).snapshot
    # 다른 원본 버전의 기준값은 버리고, 개수 제한
    for k in [k for k in cache if not k.endswith(f"|{snap['data_version']}|{POLICY_VERSION}")]:
        cache.pop(k, None)
    while len(cache) >= CACHE_LIMIT:
        cache.pop(next(iter(cache)))
    cache[cache_key(scope, period, basis, ctx.target if scope == ctx.scope_id else None, snap["data_version"])] = snap
    return snap, False, True


def _fact_line(key: str, snapshot: dict) -> str | None:
    """기준값 1개를 사람이 읽는 한 줄로 (5명 미만은 '5명 미만', 계산 불가는 사유)."""
    vals = snapshot.get("values", {})
    entry = vals.get(key)
    if key.startswith("bucket:") or key.startswith("item.") or not entry:
        return None
    role, metric = key.split(".", 1) if not key.startswith("week_avg.") else ("week_avg", key.split(".", 2)[2])
    period = {"current": f"이번 기간({snapshot['period']})", "previous": f"비교 기간({snapshot.get('compare_period') or '없음'})",
              "delta": "증감", "week_avg": "주 평균"}.get(role, role)
    name = METRIC_NAMES.get(metric.split(".")[0], metric)
    st = entry.get("status")
    if st == "ok":
        value = fmt_value(Decimal(entry["value"]), entry.get("unit", ""), signed=role == "delta")
    else:
        value = {"masked": "5명 미만(비공개)", "na": "계산 불가(비교 기간 값 0)", "no_compare": "비교 기간 데이터 없음",
                 "unknown": "원본 데이터로 확인 불가"}.get(st, "확인 불가")
    return f"- {name} {period}: {value}"


def _rank_lines(snapshot: dict, upto: int) -> list[str]:
    rows = snapshot.get("ranking_paid", [])[:max(3, min(upto, 10))]
    out = []
    for i, r in enumerate(rows, 1):
        w = r["wear_users"]
        users = f"{int(Decimal(w['value'])):,}명" if w.get("status") == "ok" else "5명 미만"
        out.append(f"  {i}. {r['name']} (착용 사용자 {users})")
    return out


def _facts(claims, snapshot: dict) -> list[str]:
    lines, seen = [], set()
    rank_upto = 0
    for c in claims:
        if c.kind == "rank":
            rank_upto = max(rank_upto, c.rank or 0)
            continue
        if c.key in seen:
            continue
        seen.add(c.key)
        line = _fact_line(c.key, snapshot)
        if line:
            lines.append(line)
    if rank_upto:
        lines.append("- 인기 순위(유료 아이템, 착용 사용자 수 기준):")
        lines += _rank_lines(snapshot, rank_upto)
    return lines


def verify_answer(answer: str, question: str, ctx: FollowupContext, cache: dict, question_period=None,
                  question_basis: str | None = None, loader=load_source, version_fn=data_version,
                  names: dict | None = None, snapshot: dict | None = None) -> FollowupResult:
    """후속 답변 검증 → 화면에 낼 텍스트와 결과. 어떤 예외도 '검증 통과'로 바꾸지 않는다.
    snapshot: 답변 생성 전에 이미 조회한 기준값 (같은 질문에서 원본을 다시 읽지 않음)."""
    period = tuple(question_period) if question_period else ctx.period
    basis = question_basis or ctx.basis
    names = names if names is not None else item_names()
    pre_spec = spec_for(period[0], period[1], basis, None)
    pre_ctx = {"period": pre_spec.text, "compare_period": f"{pre_spec.wanted_compare[0]} ~ {pre_spec.wanted_compare[1]}",
               "mode": pre_spec.mode, "buckets": [{"period": b.text, "label": b.label} for b in pre_spec.buckets],
               "item_names": names}
    if not markdown_claims(answer, pre_ctx, "answer"):
        return FollowupResult(answer, "skipped")  # 검증할 실적 수치 없음 — 기준값 계산 안 함
    try:
        if snapshot is not None:
            reused, computed = True, False
        else:
            snapshot, reused, computed = get_snapshot(ctx, period, basis, cache, loader, version_fn)
        claims = markdown_claims(answer, extraction_context(snapshot), "answer")
        checked, matched, unver, findings = check_claims(claims, snapshot)
    except Exception:  # noqa: BLE001
        note = "\n\n> ⚠️ 답변의 수치를 원본 데이터로 검증하지 못했습니다. 수치는 리포트 원문으로 다시 확인해 주세요."
        return FollowupResult(answer + note, "error")
    if not checked:
        return FollowupResult(answer, "skipped", reused=reused, computed=computed)
    hard = [f for f in findings if f.kind != "unverifiable"]
    text = answer
    # 5명 미만 인원이 숫자로 나온 경우: 숫자만 가린다 (실제 값을 알려 주지 않음)
    privacy = [f for f in hard if f.kind == "privacy" and f.claim and f.claim.span]
    for f in sorted(privacy, key=lambda f: -f.claim.span[0]):
        s, e = f.claim.span
        text = text[:s] + "5명 미만" + text[e:]
    wrong = [f for f in hard if f.kind != "privacy"]
    if not wrong:
        status = "pass" if not findings else ("unverifiable" if not privacy else "corrected")
        if unver:
            text += f"\n\n> ℹ️ 답변 수치 중 {unver}건은 원본 데이터 범위 밖이라 검증하지 못했습니다."
        return FollowupResult(text, status, checked, matched, findings, reused, computed)
    head = f"기간 {snapshot['period']}" + (f", 비교 {snapshot['compare_period']}" if snapshot.get("compare_period") else "")
    facts = _facts([f.claim for f in wrong if f.claim] + [c for c in claims if c.kind == "rank"
                                                         and any(f.claim is c for f in wrong)], snapshot)
    simple = not interpretive(answer) and len(answer) <= 400
    if simple and facts:
        text = (f"원본 데이터로 다시 계산해 확인한 값으로 답변드립니다 ({head}):\n" + "\n".join(facts))
        return FollowupResult(text, "corrected", checked, matched, findings, reused, computed)
    # 해석이 섞인 답변: 틀린 숫자를 가리고, 확인된 사실과 검증되지 않은 해석을 구분
    for f in sorted([f for f in wrong if f.claim and f.claim.span], key=lambda f: -f.claim.span[0]):
        s, e = f.claim.span
        text = text[:s] + "[확인 필요]" + text[e:]
    notice = ("> ⚠️ 답변의 일부 수치가 원본 데이터 재계산 값과 달라 [확인 필요]로 가렸습니다. "
              "아래 설명은 그 수치를 바탕으로 작성되어 **검증되지 않은 해석**입니다.\n")
    if facts:
        notice += f">\n> **확인된 수치** ({head})\n" + "\n".join(f"> {line}" for line in facts) + "\n"
    return FollowupResult(notice + "\n" + text, "flagged", checked, matched, findings, reused, computed)
