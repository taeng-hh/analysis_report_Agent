"""[정량 검증] 기간 계산 — 분석 Agent(수집 단계)와 같은 '기간 정책'을 독립 구현으로 다시 계산한다.

공유하는 것은 정책(규칙·상수)뿐이고 계산 코드는 따로 쓴다 (수집 단계 코드의 버그가 검증에 그대로 옮지 않게):
- 비교 기간: previous = 리포트 기간 바로 앞의 같은 길이 기간, yoy = 전년 동기 (2/29 → 전년 2/28)
- 비교 기간 시작이 활동 데이터(접속 로그) 첫날보다 앞이면 비교 없음(None) — 장기 리포트만 허용
- 장기 리포트: 기간 LONG_MIN_DAYS(14)일 이상. 56일 이하면 시작일부터 7일씩(주별), 넘으면 달력 월별 구간
- 부분 구간: 구간 일수 < 기준 일수(주 7일·해당 월 일수) × 0.7
- 운영 제안서: 제안 대상 기간(target)은 검증하지 않고, 분석 기간(period)의 실적만 검증한다

상수는 local_demo/pipeline/collectors.py 의 값과 같아야 한다 (tests/test_period_validation.py 가 어긋나면 실패).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

LONG_MIN_DAYS = 14
WEEKLY_BUCKET_MAX_DAYS = 56
PARTIAL_BUCKET_RATIO = 0.7
BASIS_LABELS = {"previous": "직전 같은 길이 기간", "yoy": "전년 동기"}

_RANGE = re.compile(r"(\d{4}-\d{2}-\d{2})\s*~\s*(\d{4}-\d{2}-\d{2})")


@dataclass(frozen=True)
class Bucket:
    """장기 리포트의 구간 1개."""
    label: str
    start: date
    end: date
    std_days: int

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    @property
    def partial(self) -> bool:
        return self.days < self.std_days * PARTIAL_BUCKET_RATIO

    @property
    def status(self) -> str:
        return f"부분 구간({self.days}일)" if self.partial else "전체"

    @property
    def text(self) -> str:
        return f"{self.start} ~ {self.end}"


@dataclass(frozen=True)
class PeriodSpec:
    """검증 기준 기간 (요청 state 에서 독립 계산)."""
    start: date
    end: date
    basis: str                                   # previous / yoy
    compare: tuple[date, date] | None            # None = 비교 기간 데이터 없음
    wanted_compare: tuple[date, date]            # 데이터 유무와 상관없이 정책상 비교 기간
    target: tuple[date, date] | None = None      # 운영 제안 대상 기간 (검증 대상 아님)
    buckets: tuple[Bucket, ...] = field(default_factory=tuple)
    unit: str | None = None                      # 주 / 월 / None(주간)

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    @property
    def mode(self) -> str:
        return "long" if self.days >= LONG_MIN_DAYS else "weekly"

    @property
    def text(self) -> str:
        return f"{self.start} ~ {self.end}"

    @property
    def compare_text(self) -> str | None:
        return f"{self.compare[0]} ~ {self.compare[1]}" if self.compare else None

    @property
    def weeks(self) -> float:
        return self.days / 7


def parse_range(text) -> tuple[date, date] | None:
    """'YYYY-MM-DD ~ YYYY-MM-DD' → (시작, 끝). 형식이 아니거나 날짜가 틀리면 None."""
    m = _RANGE.search(str(text or ""))
    if not m:
        return None
    try:
        return date.fromisoformat(m.group(1)), date.fromisoformat(m.group(2))
    except ValueError:
        return None


def minus_year(d: date) -> date:
    """전년 같은 날. 2/29 는 전년 2/28 (기존 시스템 날짜 정책)."""
    if d.month == 2 and d.day == 29:
        return date(d.year - 1, 2, 28)
    return date(d.year - 1, d.month, d.day)


def compare_period(start: date, end: date, basis: str = "previous") -> tuple[date, date]:
    """정책상 비교 기간 (데이터 유무와 무관)."""
    if basis == "yoy":
        return minus_year(start), minus_year(end)
    length = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    return prev_end - timedelta(days=length - 1), prev_end


def _next_month(d: date) -> date:
    return date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)


def split_buckets(start: date, end: date) -> tuple[str | None, tuple[Bucket, ...]]:
    """장기 리포트 구간 (주간이면 (None, ()))."""
    days = (end - start).days + 1
    if days < LONG_MIN_DAYS:
        return None, ()
    out = []
    if days <= WEEKLY_BUCKET_MAX_DAYS:
        cur, n = start, 1
        while cur <= end:
            last = min(cur + timedelta(days=6), end)
            out.append(Bucket(f"{n}주차 ({cur:%m/%d}~{last:%m/%d})", cur, last, 7))
            cur, n = last + timedelta(days=1), n + 1
        return "주", tuple(out)
    cur = start
    while cur <= end:
        nxt = _next_month(cur)
        last = min(nxt - timedelta(days=1), end)
        month_days = (nxt - date(cur.year, cur.month, 1)).days
        out.append(Bucket(f"{cur.year}년 {cur.month}월", cur, last, month_days))
        cur = last + timedelta(days=1)
    return "월", tuple(out)


def check_buckets(spec: PeriodSpec) -> list[str]:
    """구간이 기간을 빈틈·겹침 없이 덮는지 (문제 설명 목록, 정상이면 빈 목록)."""
    problems = []
    if not spec.buckets:
        return problems
    if spec.buckets[0].start != spec.start or spec.buckets[-1].end != spec.end:
        problems.append("구간이 리포트 기간의 처음·끝과 맞지 않음")
    for a, b in zip(spec.buckets, spec.buckets[1:]):
        if b.start != a.end + timedelta(days=1):
            problems.append(f"{a.label} 과 {b.label} 사이 날짜 누락 또는 중복")
    return problems


def spec_from_state(state: dict, activity_first: date | None) -> PeriodSpec:
    """state(period_start / period_end / compare_basis / target_*) → 검증 기준 기간.
    activity_first: 원본 접속 로그의 첫날 (비교 기간 데이터 유무 판단). period 가 없으면 ValueError."""
    s, e = state.get("period_start"), state.get("period_end")
    if not (s and e):
        raise ValueError("요청 state 에 period_start / period_end 가 없습니다.")
    start, end = date.fromisoformat(s), date.fromisoformat(e)
    if end < start:
        raise ValueError("분석 기간 종료일이 시작일보다 앞입니다.")
    basis = state.get("compare_basis") or "previous"
    if basis not in BASIS_LABELS:
        raise ValueError(f"지원하지 않는 비교 기준: {basis}")
    wanted = compare_period(start, end, basis)
    compare = wanted if activity_first is None or wanted[0] >= activity_first else None
    target = None
    if state.get("target_start"):
        target = (date.fromisoformat(state["target_start"]), date.fromisoformat(state.get("target_end") or state["target_start"]))
    unit, buckets = split_buckets(start, end)
    return PeriodSpec(start, end, basis, compare, wanted, target, buckets, unit)


def spec_for(start: date, end: date, basis: str = "previous", activity_first: date | None = None,
             target=None) -> PeriodSpec:
    """후속 질문 등 state 없이 기간만 있을 때."""
    st = {"period_start": start.isoformat(), "period_end": end.isoformat(), "compare_basis": basis}
    if target:
        st |= {"target_start": target[0].isoformat(), "target_end": target[1].isoformat()}
    return spec_from_state(st, activity_first)
