"""[1단계 대체] 파일 기반 수집 노드 — DB·수집 LLM 없이 local_demo/data 의 CSV 를 읽는다.

- collect_internal: 사용자 단위 원본(CSV) → 개인정보 없는 '집계 통계'만 반환 (README 팀 규칙)
- collect_external: 외부 트렌드 CSV → 출처 없는 행·리포트 기간 이후 게시 자료 제외, 신선도·등급 표시 후 반환

리포트 기간: state 의 period_start / period_end (YYYY-MM-DD). 없으면 DEFAULT_PERIOD.
비교 기간: state 의 compare_basis — previous(기본, 직전 같은 길이 기간) / yoy(전년 동기).
리포트 모드: 기간이 LONG_MIN_DAYS 이상이면 long(장기) — 주별·월별 구간 추이(trend)를 함께 집계한다 ([BL-14]).
사용자 요청("이번주", "지난주", "12월 한 달")을 기간으로 바꾸는 규칙은 plan_period() 참고.
"""
import os
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

import pandas as pd

DATA = Path(__file__).resolve().parent.parent / "data"
DEFAULT_PERIOD = (date(2026, 11, 30), date(2026, 12, 6))  # 기간 미지정 시 (CLI 기본값)
MIN_CELL = 5  # [VC-05-3] 최소 집계 인원
# 장기 리포트 모드 ([BL-14] — ⚠️ 예시값, 팀 확정 필요)
LONG_MIN_DAYS = 14            # 기간이 이 일수 이상이면 장기 모드
WEEKLY_BUCKET_MAX_DAYS = 56   # 장기 모드에서 이 일수(8주) 이하면 주별 구간, 넘으면 월별 구간
PARTIAL_BUCKET_RATIO = 0.7    # 구간 일수가 기준 일수(주 7일·해당 월 일수)의 이 비율 미만이면 '부분 구간'
CONFIRM_RATIO = 0.5           # 잘린 기간이 요청 기간의 이 비율 미만이면 바로 만들지 않고 확인받기
COMPARE_BASIS_LABEL = {"previous": "직전 같은 길이 기간", "yoy": "전년 동기"}


# ── 리포트 기간 ──────────────────────────────────────────────────────────────
class PeriodError(ValueError):
    """요청 기간으로 리포트를 만들 수 없음 (메시지는 사용자 안내 문구)."""


def today() -> date:
    """오늘 날짜. 시연·시험용으로 DEMO_TODAY=YYYY-MM-DD 로 바꿀 수 있다."""
    value = os.getenv("DEMO_TODAY")
    return date.fromisoformat(value) if value else date.today()


@lru_cache(maxsize=1)
def data_range() -> tuple[date, date]:
    """활동 데이터(접속 로그)가 있는 첫날·마지막 날."""
    days = _read("sessions.csv")["login_at"].str[:10]
    return date.fromisoformat(days.min()), date.fromisoformat(days.max())


def _minus_year(d: date) -> date:
    try:
        return d.replace(year=d.year - 1)
    except ValueError:  # 2/29 → 전년 2/28
        return d.replace(year=d.year - 1, day=28)


def compare_of(period: tuple[date, date], basis: str = "previous") -> tuple[date, date]:
    """비교 기간. previous = 리포트 기간 바로 앞의 같은 길이 기간, yoy = 전년 동기."""
    if basis == "yoy":
        return _minus_year(period[0]), _minus_year(period[1])
    length = (period[1] - period[0]).days + 1
    end = period[0] - timedelta(days=1)
    return end - timedelta(days=length - 1), end


def available_compare(period: tuple[date, date], basis: str = "previous") -> tuple[date, date] | None:
    """비교 기간 데이터가 다 있으면 비교 기간, 없으면 None (비교 기간을 0으로 집계하면 거짓 증감이 생기므로).
    비교 없이 만들 수 있는 건 장기 리포트뿐 — 주간은 plan_period 가 막는다."""
    compare = compare_of(period, basis)
    return compare if compare[0] >= data_range()[0] else None


def resolve_period(state) -> tuple[tuple[date, date], tuple[date, date] | None]:
    """state 의 리포트 기간과 비교 기간 (비교 기준은 state 의 compare_basis, 기본 previous).
    비교 기간 데이터가 없으면 비교 기간은 None (장기 리포트의 '비교 없음' 모드)."""
    start, end = state.get("period_start"), state.get("period_end")
    period = (date.fromisoformat(start), date.fromisoformat(end)) if start and end else DEFAULT_PERIOD
    return period, available_compare(period, state.get("compare_basis") or "previous")


def report_mode(period: tuple[date, date]) -> str:
    """기간 길이로 리포트 모드 결정: LONG_MIN_DAYS 이상이면 long(장기), 아니면 weekly(주간)."""
    return "long" if (period[1] - period[0]).days + 1 >= LONG_MIN_DAYS else "weekly"


def buckets_of(period: tuple[date, date]) -> tuple[str | None, list[tuple[str, date, date, int]]]:
    """장기 모드의 구간 나누기 → (단위, [(이름, 시작, 끝, 기준 일수)]). 주간 모드면 (None, []).
    WEEKLY_BUCKET_MAX_DAYS 이하면 시작일부터 7일씩(주별), 넘으면 달력 월별. 기준 일수는 '부분 구간' 판단용."""
    if report_mode(period) != "long":
        return None, []
    start, end = period
    out = []
    if (end - start).days + 1 <= WEEKLY_BUCKET_MAX_DAYS:
        s, i = start, 1
        while s <= end:
            e = min(s + timedelta(days=6), end)
            out.append((f"{i}주차 ({s:%m/%d}~{e:%m/%d})", s, e, 7))
            s, i = e + timedelta(days=1), i + 1
        return "주", out
    s = start
    while s <= end:
        nxt = date(s.year + (s.month == 12), s.month % 12 + 1, 1)
        e = min(nxt - timedelta(days=1), end)
        out.append((f"{s.year}년 {s.month}월", s, e, (nxt - date(s.year, s.month, 1)).days))
        s = e + timedelta(days=1)
    return "월", out


def latest_full_week() -> tuple[date, date]:
    """데이터로 만들 수 있는 가장 최근의 월~일 한 주 (비교 주 포함)."""
    first, last = data_range()
    end = last - timedelta(days=(last.weekday() + 1) % 7)  # last 이하의 가장 가까운 일요일
    start = end - timedelta(days=6)
    if compare_of((start, end))[0] < first:
        raise PeriodError("비교 기간까지 포함한 한 주 분량의 데이터가 없습니다.")
    return start, end


# ── 기간 표현 → 날짜 (코드 계산) ──────────────────────────────────────────────
# 자주 쓰는 기간 표현은 LLM 에 맡기지 않고 여기서 계산한다 (같은 말이면 항상 같은 기간).
# 여기서 못 알아본 표현만 챗봇 LLM 이 계산한 날짜를 쓴다.
_NUM_WORDS = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9, "열": 10}
_N = r"(\d+|한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)"


def _n(token: str) -> int:
    return int(token) if token.isdigit() else _NUM_WORDS[token]


def _month_end(y: int, m: int) -> date:
    return date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)


def _minus_months(d: date, n: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
    return date(y, m + 1, min(d.day, _month_end(y, m + 1).day))


def _recent_year(month: int, day: int, now: date) -> date:
    """연도 없이 말한 '월·일' → 오늘 이전(포함)의 가장 최근 날짜."""
    d = date(now.year, month, min(day, _month_end(now.year, month).day))
    return d if d <= now else date(now.year - 1, month, min(day, _month_end(now.year - 1, month).day))


def parse_period_text(text: str, now: date | None = None) -> tuple[date, date, str] | None:
    """사용자 문장의 기간 표현 → (시작, 끝, 알아본 표현). 못 알아보면 None (→ LLM 이 계산한 값 사용).

    우선순위: 날짜 직접 지정 > N월 M주차 > N분기 > N월(한 달) > 이번 달/다음 달/지난달 > 최근·지난 N주/N개월/N일 > 이번주/다음주/지난주
    """
    import re
    now = now or today()
    t = text.replace(" ", "")
    # '11월1일~14일' → '11월1일~11월14일' (끝 날짜에 월을 생략한 경우 시작 월로)
    t = re.sub(r"(\d{1,2})월(\d{1,2})일(~|-|부터)(\d{1,2})일", r"\1월\2일\3\1월\4일", t)
    monday = now - timedelta(days=now.weekday())

    # 1) 날짜 직접 지정: '12월 1일부터 2월 1일까지', '2026-12-01~2027-02-01', '12/1~2/1'
    #    한글은 'N월 M일'('일' 필수 — '12월 1주차'를 날짜로 오인하지 않게), 숫자는 구분자(. - /) 형식
    dates = re.findall(r"(?:(\d{4})년)?(\d{1,2})월(\d{1,2})일|(?:(\d{4})[.\-/])?(\d{1,2})[.\-/](\d{1,2})(?![\d%])", t)
    dates = [(a or d, b or e, c or f) for a, b, c, d, e, f in dates]
    if dates:
        parsed = []
        for y, m, d in dates[:2]:
            m, d = int(m), int(d)
            if not (1 <= m <= 12 and 1 <= d <= 31):
                break
            parsed.append(date(int(y), m, min(d, _month_end(int(y), m).day)) if y else (m, d))
        if parsed:
            start = parsed[0] if isinstance(parsed[0], date) else _recent_year(*parsed[0], now)
            if len(parsed) == 1:  # 날짜 하나: '~부터'면 오늘까지, 아니면 그날 하루
                return (start, now, "날짜 지정(부터 오늘까지)") if "부터" in t or "이후" in t else (start, start, "날짜 지정")
            end = parsed[1]
            if not isinstance(end, date):  # 연도 없는 끝 날짜: 시작과 같은 해, 시작보다 앞이면 다음 해
                end = date(start.year, end[0], min(end[1], _month_end(start.year, end[0]).day))
                if end < start:
                    end = date(start.year + 1, end.month, min(end.day, _month_end(start.year + 1, end.month).day))
            return start, end, "날짜 지정"

    # 2) N월 M주차 / 첫째 주 — 그 달 1일이 들어 있는 주가 1주차, 월~일
    m = re.search(r"(\d{1,2})월(\d|첫째?|둘째|셋째|세째|넷째|다섯째)째?주", t)
    if m and 1 <= int(m.group(1)) <= 12:
        nth = {"첫": 1, "첫째": 1, "둘째": 2, "셋째": 3, "세째": 3, "넷째": 4, "다섯째": 5}.get(m.group(2)) or int(m.group(2))
        first = _recent_year(int(m.group(1)), 1, now)
        start = first - timedelta(days=first.weekday()) + timedelta(weeks=nth - 1)
        return start, start + timedelta(days=6), f"{m.group(1)}월 {nth}주차"

    # 3) N분기
    m = re.search(r"(\d{4}년)?([1-4])분기", t)
    if m:
        q = int(m.group(2))
        y = int(m.group(1)[:4]) if m.group(1) else now.year if date(now.year, 3 * q - 2, 1) <= now else now.year - 1
        return date(y, 3 * q - 2, 1), _month_end(y, 3 * q), f"{q}분기"

    # 4) N월 / N월 한 달 (주차·일이 없는 경우)
    m = re.search(r"(\d{4}년)?(\d{1,2})월(?!\d)", t)
    if m and 1 <= int(m.group(2)) <= 12:
        mon = int(m.group(2))
        start = date(int(m.group(1)[:4]), mon, 1) if m.group(1) else _recent_year(mon, 1, now)
        return start, _month_end(start.year, mon), f"{mon}월 한 달"

    # 5) 이번 달 / 지난달
    if re.search(r"이번달", t):
        return now.replace(day=1), _month_end(now.year, now.month), "이번 달"
    if re.search(r"다음달", t):
        nxt = _month_end(now.year, now.month) + timedelta(days=1)
        return nxt, _month_end(nxt.year, nxt.month), "다음 달"
    if re.search(r"(지난|저번)달", t):
        prev = now.replace(day=1) - timedelta(days=1)
        return prev.replace(day=1), prev, "지난달"

    # 6) 최근·지난 N주 / N개월 / N일
    m = re.search(r"(최근|지난)" + _N + r"주", t)
    if m:
        n = _n(m.group(2))
        if m.group(1) == "최근":
            return now - timedelta(days=7 * n - 1), now, f"최근 {n}주"
        end = monday - timedelta(days=1)  # 지난주 일요일까지
        return end - timedelta(days=7 * n - 1), end, f"지난 {n}주"
    m = re.search(r"(?:최근|지난)" + _N + r"(?:개월|달)", t)
    if m:
        n = _n(m.group(1))
        return _minus_months(now, n) + timedelta(days=1), now, f"최근 {n}개월"
    m = re.search(r"최근(\d+)일", t)
    if m:
        return now - timedelta(days=int(m.group(1)) - 1), now, f"최근 {m.group(1)}일"
    if re.search(r"최근(일주일|한주)", t):
        return now - timedelta(days=6), now, "최근 일주일"

    # 7) 이번주 / 지난주 / 지지난주
    if "지지난주" in t:
        return monday - timedelta(days=14), monday - timedelta(days=8), "지지난주"
    if re.search(r"(지난|저번)주", t):
        return monday - timedelta(days=7), monday - timedelta(days=1), "지난주"
    if re.search(r"다음주|차주", t):
        return monday + timedelta(days=7), monday + timedelta(days=13), "다음주"
    if re.search(r"이번주|금주", t):
        return monday, monday + timedelta(days=6), "이번주"
    return None


# ── 운영 제안 요청: 요청 기간 = 제안 대상 기간, 분석 기간 = 그 직전 기간 ────────────────
# 예) '11월 한 달 운영 제안' → 10월 데이터를 분석해 11월 운영 제안
#     '11월 3주차 운영 제안' → 11월 2주차 데이터 분석 ('최근 2주 데이터로'라고 하면 1~2주차)
_PLAN_WORDS = r"운영\s*(제안|계획|전략|방향)|제안서|어떻게\s*운영"
_LOOKBACK = r"(?:직전|최근|지난|이전|앞)?\s*" + _N + r"\s*(주|개월|달)\s*(?:치|간|동안)?\s*(?:의)?\s*데이터"


def is_plan_request(text: str) -> bool:
    """'N월 운영 제안', '다음주 운영 계획' 처럼 앞으로 할 운영을 묻는 요청인지."""
    import re
    return bool(re.search(_PLAN_WORDS, text))


def split_lookback(text: str) -> tuple[str, tuple[int, str] | None]:
    """'최근 2주 데이터로' 같은 분석 데이터 길이 표현을 떼어 낸다 → (나머지 문장, (2, '주') 또는 None)."""
    import re
    m = re.search(_LOOKBACK, text)
    if not m:
        return text, None
    unit = "주" if m.group(2) == "주" else "개월"
    return text[:m.start()] + " " + text[m.end():], (_n(m.group(1)), unit)


_DATA_PERIOD = (r"((?:\d{4}년\s*)?\d{1,2}월(?:\s*\d{1,2}일)?(?:\s*[~\-]\s*(?:\d{1,2}월\s*)?\d{1,2}일)?"
                r"|지지난주|지난주|저번주|이번주|지난달|저번달|이번달)\s*(?:의\s*)?데이터")


def split_data_period(text: str, now: date | None = None) -> tuple[str, tuple[date, date] | None]:
    """'10월 데이터로', '지난달 데이터를 보고' 처럼 분석 데이터 기간을 직접 말한 부분을 떼어 낸다
    → (나머지 문장, (시작, 끝) 또는 None)."""
    import re
    m = re.search(_DATA_PERIOD, text)
    parsed = parse_period_text(m.group(1), now) if m else None
    if not parsed:
        return text, None
    return text[:m.start()] + " " + text[m.end():], parsed[:2]


def analysis_period_for(target: tuple[date, date], lookback: tuple[int, str] | None = None) -> tuple[date, date]:
    """제안 대상 기간 → 분석할 직전 기간.
    - lookback 이 있으면 그 길이 ('2주' = 대상 시작 전 14일, '2개월' = 대상 시작 전 달력 2개월)
    - 대상이 달력 월 단위(1일~말일)면 직전 같은 개월 수 (11월 → 10월, 1분기 → 직전 분기)
    - 그 밖(주 등)은 직전 같은 길이 기간 (11월 3주차 → 11월 2주차)"""
    start, end = target
    before = start - timedelta(days=1)
    if lookback:
        n, unit = lookback
        if unit == "주":
            return start - timedelta(days=7 * n), before
        return _minus_months(start, n), before
    if start.day == 1 and end == _month_end(end.year, end.month):
        months = (end.year - start.year) * 12 + end.month - start.month + 1
        return _minus_months(start, months), before
    return start - timedelta(days=(end - start).days + 1), before


def parse_compare_basis(text: str) -> str | None:
    """'작년 대비', '전년 동기' → yoy. 비교 기준을 말하지 않았으면 None (→ LLM 판단 사용)."""
    import re
    return "yoy" if re.search(r"작년|전년|지난\s*해", text) else None


class PeriodPlan(NamedTuple):
    """plan_period 결과."""
    start: date
    end: date
    notes: list[str]                 # 사용자에게 보여 줄 안내 (잘림·모드 등)
    mode: str                        # weekly / long
    compare_basis: str               # previous / yoy
    compare: tuple[date, date] | None  # 비교 기간 (None = 비교 기간 데이터 없음 — 장기 리포트만 가능)
    confirm: str | None              # 확인이 필요하면 물어볼 문구 (None 이면 바로 진행)


def plan_period(start: date | None, end: date | None, now: date | None = None,
                compare_basis: str = "previous", confirmed: bool = False) -> PeriodPlan:
    """요청 기간 → 실제 리포트 기간. 만들 수 없으면 PeriodError.

    - 기간을 말하지 않았으면: 오늘 기준 지난주(월~일, 다 끝난 가장 최근 주)
    - 오늘 이후 날짜는 오늘까지로 자름 (예: 이번주 = 이번 주 월요일 ~ 오늘)
    - 데이터 마지막 날 이후는 데이터 마지막 날까지로 자름
    - 데이터 첫날 이전은 데이터 첫날부터로 자름
    - 비교 기간(compare_basis: 직전 같은 길이 / 전년 동기)의 데이터: 주간 리포트는 필수.
      장기 리포트(LONG_MIN_DAYS 이상)는 없어도 만든다 — 비교 없이 기간 안 구간 추이로 판단 (compare=None)
    - 잘린 기간이 요청의 CONFIRM_RATIO 미만이면 confirm 에 확인 문구 (confirmed=True 면 생략)
    - 기간이 LONG_MIN_DAYS 이상이면 장기 모드 (구간별 추이 포함)
    """
    now = now or today()
    first, last = data_range()
    notes = []
    if not start and not end:
        this_monday = now - timedelta(days=now.weekday())
        start, end = this_monday - timedelta(days=7), this_monday - timedelta(days=1)
        notes.append(f"기간을 말하지 않아 오늘({now}) 기준 지난주로 작성합니다.")
    start, end = start or end, end or start
    if start > end:
        start, end = end, start
    requested = (start, end)
    if end > now:
        end = now
        notes.append(f"오늘({now}) 이후는 아직 데이터가 없어 오늘까지로 집계합니다.")
    if end > last:
        end = last
        notes.append(f"데이터가 {last} 까지만 있어 {last} 까지로 집계합니다.")
    if start < first:
        start = first
        notes.append(f"데이터가 {first} 부터 있어 {first} 부터로 집계합니다.")

    suggest = ""
    try:
        w = latest_full_week()
        suggest = f"\n\n만들 수 있는 가장 최근 주간 리포트는 **{w[0]} ~ {w[1]}** 입니다. 이 기간으로 만들어 드릴까요?"
    except PeriodError:
        pass
    available = (f"현재 데이터 기간: **{first} ~ {last}** (주간 리포트는 비교 기간 데이터가 필요해 그 이후 구간만 가능, "
                 f"{LONG_MIN_DAYS}일 이상 장기 리포트는 비교 없이도 가능)")
    asked = f"**{requested[0]} ~ {requested[1]}**"
    if start > end:
        raise PeriodError(f"요청하신 기간({asked})은 아직 데이터가 없어 리포트를 만들 수 없어요.\n\n{available}{suggest}")
    length = (end - start).days + 1
    mode = report_mode((start, end))
    compare = available_compare((start, end), compare_basis)
    wanted = compare_of((start, end), compare_basis)
    what = (f"전년 동기({wanted[0]} ~ {wanted[1]})" if compare_basis == "yoy"
            else f"비교할 직전 기간({wanted[0]} ~ {wanted[1]})")
    if compare is None and mode != "long":
        cut = f" 중 데이터가 있는 {start} ~ {end}" if (start, end) != requested else ""
        raise PeriodError(f"요청하신 기간({asked}){cut}은 {what} 데이터가 없어 주간 리포트를 만들 수 없어요. "
                          f"{LONG_MIN_DAYS}일 이상 기간으로 요청하시면 비교 없이 기간 안 추이로 만들 수 있어요.\n\n"
                          f"{available}{suggest}")
    if mode == "long":
        unit, buckets = buckets_of((start, end))
        notes.append(f"{length}일 기간이라 장기 리포트로 작성합니다 ({unit}별 추이 {len(buckets)}구간 포함).")
        if compare is None:
            notes.append(f"{what} 데이터가 없어 비교 없이 작성합니다 — 기간 간 증감 대신 기간 안 {unit}별 추이로 판단합니다.")
    elif length != 7:
        notes.append(f"집계 기간이 {length}일이라 비교 기간도 직전 {length}일로 맞춥니다 (판정 기준은 주간 기준).")
    if compare_basis == "yoy" and compare:
        notes.append(f"비교 기준: 전년 동기 ({compare[0]} ~ {compare[1]})")

    confirm = None
    requested_days = (requested[1] - requested[0]).days + 1
    if not confirmed and length < requested_days * CONFIRM_RATIO:
        confirm = (f"요청하신 기간은 **{requested[0]} ~ {requested[1]}** ({requested_days}일)인데, "
                   f"데이터가 있는 건 **{start} ~ {end}** ({length}일)뿐이에요. 이 기간으로 만들까요?")
    return PeriodPlan(start, end, notes, mode, compare_basis, compare, confirm)


def _read(name: str, folder: str = "internal") -> pd.DataFrame:
    return pd.read_csv(DATA / folder / name, encoding="utf-8-sig", dtype=str, keep_default_na=False)


def _in(series: pd.Series, period: tuple[date, date]) -> pd.Series:
    d = series.str[:10]
    return (d >= period[0].isoformat()) & (d <= period[1].isoformat())


MASKED = "5명 미만"  # [VC-05-3] 사람 수가 1~4명인 칸에 숫자 대신 넣는 값
NO_COMPARE = "비교 기간 데이터 없음"  # 장기 리포트 '비교 없음' 모드에서 비교 기간 값 대신 넣는 값


def _count(n: int | str) -> int | str:
    """사람 수 → 0 또는 MIN_CELL 이상이면 그대로, 1~4명이면 '5명 미만' (이미 가린 값은 그대로).
    사람 수가 들어가는 칸은 모두 수집 단계에서 이 함수를 거친다 — 이후 단계(LLM 포함)는 실제 소수 인원을 보지 못한다."""
    if not isinstance(n, int):
        return n
    return n if n == 0 or n >= MIN_CELL else MASKED


def _payment_block(pay: pd.DataFrame, sessions: pd.DataFrame, period) -> dict:
    p = pay[_in(pay["paid_at"], period)]
    done, refund = p[p.status == "완료"], p[p.status == "환불"]
    active = sessions[_in(sessions["login_at"], period)]["user_id"].nunique()
    by_user = done.groupby("user_id")["amount"].sum()
    return {
        "gross_revenue": int(done["amount"].sum()),
        "refund_amount": int(refund["amount"].sum()),
        "refund_count": int(len(refund)),
        "payment_count": int(len(done)),
        "paying_users": _count(int(done["user_id"].nunique())),
        "active_users": _count(int(active)),
        "top1_user_revenue_share_pct": round(by_user.max() / by_user.sum() * 100, 1) if len(by_user) else 0.0,
        "revenue_by_product_type": {k: int(v) for k, v in done.groupby("product_type")["amount"].sum().items()},
    }


def _trend_block(pay, sessions, logs, items, unit: str, buckets: list) -> dict:
    """장기 모드 구간별 추이. 사람 수는 5명 미만 비공개([VC-05-3]), 아이템은 유료 아이템 착용 사용자 수 상위 3개."""
    names = dict(zip(items["item_id"], items["item_name"]))
    paid = set(items.loc[items["price_krw"].astype(int) > 0, "item_id"])
    tags = dict(zip(items["item_id"], items["style_tags"].str.split(";")))
    rows = []
    for label, s, e, std_days in buckets:
        b = _payment_block(pay, sessions, (s, e))
        days = (e - s).days + 1
        revenue = b["gross_revenue"] - b["refund_amount"]  # [BL-03-1] 총매출
        w = logs[_in(logs["worn_at"], (s, e))]
        top = (w[w["item_id"].isin(paid)].groupby("item_id")["user_id"].nunique()
               .sort_values(ascending=False).head(3))
        tag_cnt = w["item_id"].map(tags).explode().value_counts()
        rows.append({
            "구간": label, "기간": f"{s} ~ {e}", "일수": days,
            "구간 상태": "전체" if days >= std_days * PARTIAL_BUCKET_RATIO else f"부분 구간({days}일)",
            "총매출(원)": revenue, "일평균 매출(원)": round(revenue / days),
            "결제 건수(건)": b["payment_count"],
            "결제 사용자 수(명)": _count(b["paying_users"]), "활성 사용자 수(명)": _count(b["active_users"]),
            "착용 상위 아이템": [f"{names.get(i, i)} ({_count(int(n))}명)" for i, n in top.items()],
            "스타일 태그 상위": [t for t in tag_cnt.index if t != "기본"][:3],
        })
    return {"단위": unit, "구간": rows}


def collect_internal(state) -> dict:
    PERIOD, COMPARE = resolve_period(state)
    users, items = _read("users.csv"), _read("items.csv")
    sessions, logs = _read("sessions.csv"), _read("outfit_logs.csv")
    pay, inv = _read("payments.csv"), _read("inventory.csv")
    pay["amount"] = pay["amount_krw"].astype(int)
    events = _read("events.csv")

    # 매출/결제 (환불은 총매출에서 차감은 analysis 단계에서 계산식대로)
    # 비교 기간 데이터가 없으면(COMPARE=None) 비교 값은 0 이 아니라 None — 0 으로 두면 거짓 증감이 생긴다
    payment_summary = {"this": _payment_block(pay, sessions, PERIOD),
                       "compare": _payment_block(pay, sessions, COMPARE) if COMPARE else None}
    pkg = pay[_in(pay["paid_at"], PERIOD) & (pay.status == "완료") & (pay.product_type == "package")]
    payment_summary["package_sales"] = {"윈터 클라우드 패키지": {"count": int(len(pkg)), "revenue": int(pkg["amount"].sum())}}

    # 장기 모드: 구간 나누기 + 구간별 아이템 착용 사용자 수 (구간 기준 급상승 판정용, LLM 에는 판정 결과만 전달)
    unit, buckets = buckets_of(PERIOD)
    wear_by_bucket = [logs[_in(logs["worn_at"], (s, e))].groupby("item_id")["user_id"].nunique().to_dict()
                      for _, s, e, _ in buckets]

    # 아이템 이용
    item_rows = []
    for _, it in items.iterrows():
        row = {"item_id": it.item_id, "name": it.item_name, "category": it.category,
               "tags": it.style_tags.split(";"), "price": int(it.price_krw), "release_date": it.release_date}
        for key, period in (("this", PERIOD), ("compare", COMPARE)):
            if period is None:
                row[f"wear_count_{key}"] = row[f"wear_users_{key}"] = None
                continue
            w = logs[(logs.item_id == it.item_id) & _in(logs["worn_at"], period)]
            row[f"wear_count_{key}"] = int(len(w))
            row[f"wear_users_{key}"] = _count(int(w["user_id"].nunique()))
        owners = inv[(inv.item_id == it.item_id) & (inv.acquired_date <= PERIOD[1].isoformat())]
        row["owners"] = _count(int(owners["user_id"].nunique()))
        rel = date.fromisoformat(it.release_date)
        if 0 <= (PERIOD[0] - rel).days <= 14 or rel >= PERIOD[0]:
            end = min(rel.toordinal() + 6, PERIOD[1].toordinal())
            w7 = logs[(logs.item_id == it.item_id) & _in(logs["worn_at"], (rel, date.fromordinal(end)))]
            row["new_item_7day_wear_users"] = _count(int(w7["user_id"].nunique()))
            row["new_item_days_observed"] = end - rel.toordinal() + 1
        if buckets:
            row["wear_users_by_bucket"] = [_count(int(b.get(it.item_id, 0))) for b in wear_by_bucket]
        item_rows.append(row)

    # 사용자 세그먼트 (가입 경과일·마지막 접속 경과일 — 단일 기준으로만 나눔, [VC-05-4])
    # 기준일 = 리포트 기간 마지막 날. 그 뒤에 가입한 사용자는 빼고,
    # 마지막 접속일은 users.csv 의 현재값이 기준일 이후면 기준일까지의 접속 로그에서 다시 구한다 (미래 값 혼입 방지)
    end_iso = PERIOD[1].isoformat()
    ref = pd.Timestamp(PERIOD[1])
    u = users[users["first_play_date"] <= end_iso].copy()
    u["tenure"] = (ref - pd.to_datetime(u["first_play_date"])).dt.days
    snapshot = u["last_login_at"].str[:10]
    last_by_log = sessions[sessions["login_at"].str[:10] <= end_iso].groupby("user_id")["login_at"].max().str[:10]
    last_login = snapshot.where(snapshot <= end_iso, u["user_id"].map(last_by_log))
    u["idle"] = (ref - pd.to_datetime(last_login)).dt.days  # 알 수 없으면 NaN → 어느 구간에도 안 들어감
    done = pay[(pay.status == "완료") & _in(pay["paid_at"], PERIOD)]
    rev_by_user = done.groupby("user_id")["amount"].sum()
    active_this = set(sessions[_in(sessions["login_at"], PERIOD)]["user_id"])
    active_prev = set(sessions[_in(sessions["login_at"], COMPARE)]["user_id"]) if COMPARE else None

    def seg(col, bins, labels, with_activity=True):
        out = []
        cut = pd.cut(u[col], bins=bins, labels=labels, right=True)
        for label in labels:
            ids = set(u.loc[cut == label, "user_id"])
            payers = ids & set(rev_by_user.index)
            row = {"segment": label, "users": _count(len(ids)), "share_pct": round(len(ids) / len(u) * 100, 1)}
            if with_activity:
                row |= {"active_users_this": _count(len(ids & active_this)),
                        "paying_users_this": _count(len(payers)),
                        "revenue_this": int(rev_by_user[list(payers)].sum()) if len(payers) >= MIN_CELL else "비공개(5명 미만)"}
            out.append(row)
        return out

    user_segments = {
        "total_registered_users": _count(int(len(u))),
        # 신규(14일 이내) 결제자는 5명 미만이라 단독 구간이면 전체-나머지로 역산됨([VC-05-5]) → 90일 이하로 합침
        "by_play_tenure": seg("tenure", [-1, 90, 365, 10_000], ["90일 이하(신규 포함)", "91~365일", "1년 초과"]),
        "new_users_within_14days": _count(int((u.tenure <= 14).sum())),
        "by_days_since_last_login": seg("idle", [-1, 6, 13, 29, 89, 10_000],
                                        ["0~6일(활성)", "7~13일(휴면 위험)", "14~29일(휴면)", "30~89일(이탈)", "90일 이상(장기 이탈)"],
                                        with_activity=False),
        "churn_risk_last_week_active_but_absent_this_week":
            _count(len(active_prev - active_this)) if active_prev is not None else NO_COMPARE,
        "returned_this_week_absent_last_week":
            _count(len((active_this - active_prev) & set(u.loc[u.tenure > 14, "user_id"])))
            if active_prev is not None else NO_COMPARE,
    }

    # 스타일 태그 점유율 (착용 횟수 기준)
    tag_map = {r["item_id"]: r["tags"] for r in item_rows}
    style = {}
    for key, period in (("this", PERIOD), ("compare", COMPARE)):
        if period is None:
            style[key] = None
            continue
        w = logs[_in(logs["worn_at"], period)]
        cnt = w["item_id"].map(tag_map).explode().value_counts()
        style[key] = {t: int(c) for t, c in cnt.items() if t not in ("기본",)}
    total_wear = {k: int(_in(logs["worn_at"], p).sum()) if p else None
                  for k, p in (("this", PERIOD), ("compare", COMPARE))}

    basis = state.get("compare_basis") or "previous"
    internal = {
        "period": f"{PERIOD[0]} ~ {PERIOD[1]}",
        "compare_period": f"{COMPARE[0]} ~ {COMPARE[1]}" if COMPARE else None,  # None = 비교 없음 (장기 리포트만)
        "report_mode": report_mode(PERIOD),
        "compare_basis": COMPARE_BASIS_LABEL.get(basis, basis) if COMPARE else f"비교 없음 ({NO_COMPARE})",
        # 장기 모드: 구간별 추이 (주간 모드면 None)
        "trend": _trend_block(pay, sessions, logs, items, unit, buckets) if buckets else None,
        "payment_summary": payment_summary,
        "outfit_usage": {"items": item_rows, "total_wear_count": total_wear, "style_tag_wear_count": style},
        "user_segments": user_segments,
        # 리포트 기간 이후에 시작하는 이벤트는 넣지 않음 (미공개 일정 노출 방지, [VC-03-2])
        "events": events[events["start_date"] <= end_iso].to_dict("records"),
    }

    # need_data 로 들어온 내부 데이터 추가 요청 처리 (이전 회차에 모은 추가 데이터는 유지)
    requests = [r for r in state.get("data_requests", []) if r.get("source") == "internal"]
    ctx = {"pay": pay, "sessions": sessions, "users": users, "logs": logs, "events": events, "items": items,
           "period": PERIOD, "compare": COMPARE}
    supplementary, log = fulfill_internal_requests(requests, ctx)
    internal["supplementary"] = state.get("internal_data", {}).get("supplementary", []) + supplementary
    return {"internal_data": internal, "request_log": log}


# ── need_data: 추가 데이터 수집 ──────────────────────────────────────────────
# 검증이 요청한 데이터(item·reason 문장)를 키워드로 아래 카탈로그에 맞춰 추가 집계한다.
# 모두 개인정보 없는 집계 통계이며, 맞는 항목이 없으면 '수집 불가'로 기록해 검증이 같은 요청을 반복하지 않게 한다.
# 실제 수집 Agent 를 붙일 때는 같은 입력(data_requests)·출력(supplementary, request_log) 형식을 지키면 된다.

def _periods(ctx) -> list[tuple[str, tuple[date, date]]]:
    """추가 집계에 쓸 기간 — 이번 기간 + (있으면) 비교 기간."""
    return [("이번 기간", ctx["period"])] + ([("비교 기간", ctx["compare"])] if ctx["compare"] else [])


def _days(start: date, end: date) -> list[str]:
    return [date.fromordinal(d).isoformat() for d in range(start.toordinal(), end.toordinal() + 1)]


def _daily_trend(ctx) -> dict:
    PERIOD, COMPARE = ctx["period"], ctx["compare"]
    pay, sessions = ctx["pay"], ctx["sessions"]
    rows = []
    # 비교 기간·이번 기간을 따로 돈다 (전년 동기 비교면 두 기간 사이가 1년 떨어져 있음)
    days = ([(d, "비교 기간") for d in _days(*COMPARE)] if COMPARE else []) + [(d, "이번 기간") for d in _days(*PERIOD)]
    for day, label in days:
        p = pay[pay["paid_at"].str[:10] == day]
        done, refund = p[p.status == "완료"], p[p.status == "환불"]
        rows.append({"날짜": day, "구분": label,
                     "총매출(원)": int(done["amount"].sum() - refund["amount"].sum()),
                     "결제 건수(건)": int(len(done)), "결제 사용자 수(명)": _count(done["user_id"].nunique()),
                     "활성 사용자 수(명)": _count(sessions[sessions["login_at"].str[:10] == day]["user_id"].nunique())})
    return {"일별 추이": rows}


def _event_performance(ctx) -> dict:
    PERIOD, COMPARE = ctx["period"], ctx["compare"]
    pay, logs = ctx["pay"], ctx["logs"]
    rows = []
    for ev in ctx["events"].to_dict("records"):
        start = max(date.fromisoformat(ev["start_date"]), (COMPARE or PERIOD)[0])
        end = min(date.fromisoformat(ev["end_date"]), PERIOD[1])
        if start > end:
            rows.append({"이벤트": ev["event_name"], "비고": "데이터 기간(비교~이번 기간) 밖 — 집계 불가"})
            continue
        targets = [t for t in ev["target_items"].split(";") if t]
        p = pay[_in(pay["paid_at"], (start, end)) & (pay.status == "완료")]
        hit = p[p["item_id"].isin(targets) | p["product_id"].isin(targets)
                | ((p.product_type == "package") & (ev["event_type"] == "패키지판매"))]
        worn = logs[_in(logs["worn_at"], (start, end)) & logs["item_id"].isin(targets)]
        rows.append({"이벤트": ev["event_name"], "유형": ev["event_type"], "집계 기간": f"{start} ~ {end}",
                     "대상 아이템": targets, "대상 매출(원)": int(hit["amount"].sum()), "대상 결제 건수(건)": int(len(hit)),
                     "대상 결제 사용자 수(명)": _count(hit["user_id"].nunique()),
                     "대상 아이템 착용 사용자 수(명)": _count(worn["user_id"].nunique())})
    return {"이벤트 기간 성과": rows}


def _refund_detail(ctx) -> dict:
    pay = ctx["pay"]
    rows = []
    for key, period in _periods(ctx):
        r = pay[_in(pay["paid_at"], period) & (pay.status == "환불")]
        for ptype, g in r.groupby("product_type"):
            rows.append({"기간": key, "상품 유형": ptype, "환불 건수(건)": int(len(g)), "환불 금액(원)": int(g["amount"].sum())})
    return {"상품 유형별 환불": rows}


def _store_os(ctx) -> dict:
    PERIOD = ctx["period"]
    pay, sessions, users = ctx["pay"], ctx["sessions"], ctx["users"]
    store = []
    for key, period in _periods(ctx):
        done = pay[_in(pay["paid_at"], period) & (pay.status == "완료")]
        for s, g in done.groupby("store"):
            store.append({"기간": key, "스토어": s, "매출(원)": int(g["amount"].sum()), "결제 건수(건)": int(len(g))})
    active = set(sessions[_in(sessions["login_at"], PERIOD)]["user_id"])
    os_rows = [{"OS": os_name or "미상", "이번 기간 활성 사용자 수(명)": _count(len(set(g["user_id"]) & active))}
               for os_name, g in users.groupby("os")]
    return {"스토어별 매출": store, "OS별 활성 사용자": os_rows}


def _session_engagement(ctx) -> dict:
    s = ctx["sessions"]
    rows = []
    for key, period in _periods(ctx):
        p = s[_in(s["login_at"], period)]
        dur = p["duration_min"].astype(int)
        users = p["user_id"].nunique()
        rows.append({"기간": key, "접속 횟수(회)": int(len(p)), "활성 사용자 수(명)": _count(users),
                     "평균 접속 시간(분)": round(float(dur.mean()), 1) if len(p) else 0,
                     "중앙값 접속 시간(분)": round(float(dur.median()), 1) if len(p) else 0,
                     "1인당 평균 접속 횟수(회)": round(len(p) / users, 2) if users else 0})
    return {"접속·이용 시간": rows}


def _demographics(ctx) -> dict:
    PERIOD, COMPARE = ctx["period"], ctx["compare"]
    pay, users = ctx["pay"], ctx["users"]
    done = pay[_in(pay["paid_at"], PERIOD) & (pay.status == "완료")]
    rev = done.groupby("user_id")["amount"].sum()
    out = {}
    for col, label in (("age_band", "연령대별"), ("region", "지역별")):
        rows = []
        for value, g in users.groupby(col):
            payers = set(g["user_id"]) & set(rev.index)
            rows.append({label[:-1]: value or "미상", "가입자 수(명)": _count(len(g)), "결제 사용자 수(명)": _count(len(payers)),
                         "매출(원)": int(rev[list(payers)].sum()) if len(payers) >= MIN_CELL else "비공개(5명 미만)"})
        out[f"{label} 결제 (이번 기간)"] = rows
    return out


def _recollect_base(ctx) -> dict:
    return {"재수집": "기본 집계를 개인정보 제외 통계로 다시 계산함 (사용자 단위 값 미포함)"}


# (키워드, 이름, 집계 함수) — 요청 문장에 키워드가 하나라도 있으면 해당 집계를 추가한다
INTERNAL_CATALOG = [
    (("일별", "일자", "날짜", "요일", "추이", "일간", "daily"), "일별 매출·결제·활성 사용자 추이", _daily_trend),
    (("이벤트", "프로모션", "배너", "패키지", "할인", "캠페인"), "이벤트 기간 대상 아이템 매출·착용", _event_performance),
    (("환불",), "상품 유형별 환불 내역", _refund_detail),
    (("스토어", "플랫폼", "OS", "iOS", "안드로이드", "채널", "마켓"), "스토어별 매출·OS별 활성 사용자", _store_os),
    (("세션", "접속 시간", "체류", "이용 시간", "플레이 시간", "접속 횟수", "참여도"), "접속 횟수·이용 시간", _session_engagement),
    (("연령", "나이", "지역", "인구통계", "데모그래픽"), "연령대·지역별 결제", _demographics),
    (("개인정보", "재집계", "재수집"), "기본 집계 재계산(개인정보 제외)", _recollect_base),
]


def fulfill_internal_requests(requests: list[dict], ctx: dict) -> tuple[list[dict], list[dict]]:
    """내부 추가 요청 → (추가 데이터 목록, 수집 이력). 같은 집계는 한 번만 계산한다."""
    supplementary, log, done = [], [], set()
    for req in requests:
        text = f"{req.get('item', '')} {req.get('reason', '')}"
        matched = [(name, fn) for keys, name, fn in INTERNAL_CATALOG if any(k in text for k in keys)]
        if not matched:
            log.append({"source": "internal", "item": req.get("item", ""), "status": "수집 불가",
                        "detail": "현재 내부 데이터로 만들 수 없는 항목. 가능한 추가 데이터: "
                                  + ", ".join(name for _, name, _ in INTERNAL_CATALOG)})
            continue
        names = []
        for name, fn in matched:
            names.append(name)
            if name not in done:
                done.add(name)
                supplementary.append({"요청": req.get("item", ""), "이유": req.get("reason", ""),
                                      "추가 데이터": name, "데이터": fn(ctx)})
        log.append({"source": "internal", "item": req.get("item", ""), "status": "수집 완료",
                    "detail": ", ".join(names)})
    return supplementary, log


def _published_date(published: str) -> date | None:
    if not published:
        return None
    return date.fromisoformat(published + ("-01" if len(published) == 7 else "-01-01" if len(published) == 4 else ""))


def _freshness(published: str, ref: date) -> str:
    p = _published_date(published)
    if not p:
        return "게시일 미상"
    days = (ref - p).days
    return "최근 30일 이내" if days <= 30 else f"지난 트렌드({days}일 경과)"


def published_by(published: str, period_end: date) -> bool:
    """리포트 기간 마지막 날까지 게시된 자료인지 (게시일 미상은 포함)."""
    p = _published_date(published)
    return p is None or p <= period_end


def collect_external(state) -> dict:
    period, _ = resolve_period(state)
    ref = period[1] + timedelta(days=1)  # 신선도 기준일 = 리포트 기간 다음 날 (그 시점에 수집했다고 봄)
    out = {"fashion_trends": [], "popular_characters": [], "excluded": []}
    for name, key in (("fashion_trends.csv", "fashion_trends"), ("popular_characters.csv", "popular_characters")):
        df = _read(name, "external")
        for r in df.to_dict("records"):
            if not r["source_name"]:
                out["excluded"].append({"item": r.get("keyword") or r.get("character_name"),
                                        "reason": "출처 없음 — 외부 데이터 출처 필수 규칙으로 제외"})
                continue
            if not published_by(r["published_date"], period[1]):
                continue  # 리포트 기간 이후 게시 자료 — 그 시점엔 없던 정보라 제외
            r["source"] = f"{r['source_name']}, {r['published_date'] or '날짜 미상'}"
            r["freshness"] = _freshness(r["published_date"], ref)
            if r["source_grade"] == "C":
                r["grade_rule"] = "C등급: 단독 근거 금지, A/B 와 교차 확인 시 보조로만 사용"
            if "match_tags" in r:
                r["match_tags"] = [t for t in r["match_tags"].split(";") if t]
            out[key].append(r)

    # need_data 로 들어온 외부 데이터 추가 요청 처리 (이전 회차에 모은 추가 데이터는 유지)
    requests = [r for r in state.get("data_requests", []) if r.get("source") == "external"]
    supplementary, log = fulfill_external_requests(requests, out)
    out["supplementary"] = state.get("external_data", {}).get("supplementary", []) + supplementary
    return {"external_data": out, "request_log": log}


# 어떤 요청에나 들어가 관련성 판단에 쓸 수 없는 단어
GENERIC_WORDS = {"트렌드", "자료", "데이터", "정보", "관련", "외부", "최근", "지표", "순위", "인기", "현황",
                 "추이", "분석", "확인", "근거", "시장", "통계", "수치", "결과", "필요"}
EXTERNAL_TEXT_FIELDS = ("keyword", "character_name", "description", "trend_type", "metric_name",
                        "survey_name", "ip_owner", "note", "match_tags")


def fulfill_external_requests(requests: list[dict], external: dict) -> tuple[list[dict], list[dict]]:
    """외부 추가 요청 → 외부 CSV(출처 있는 행)를 다시 읽어 요청 단어와 맞는 자료를 찾는다.
    데모에는 웹·API 수집이 없으므로, 맞는 자료가 없으면 '수집 불가'로 기록한다."""
    import re
    rows = [("fashion_trends", r) for r in external["fashion_trends"]] + \
           [("popular_characters", r) for r in external["popular_characters"]]
    supplementary, log = [], []
    for req in requests:
        words = {w for w in re.findall(r"[0-9A-Za-z가-힣]+", req.get("item", ""))
                 if len(w) >= 2 and w not in GENERIC_WORDS}
        need = max(1, -(-len(words) // 2))  # 요청 핵심 단어의 절반 이상(올림)이 맞아야 관련 자료로 본다
        hits = []
        for kind, r in rows:
            text = " ".join(str(r.get(f, "")) for f in EXTERNAL_TEXT_FIELDS)
            if words and sum(w in text for w in words) >= need:
                hits.append({"구분": kind, "ID": r.get("trend_id") or r.get("char_id"),
                             "항목": r.get("keyword") or r.get("character_name"),
                             "지표": f"{r.get('metric_name', '')} {r.get('metric_value', '')}".strip(),
                             "출처": r["source"], "등급": r["source_grade"], "신선도": r["freshness"]})
        if hits:
            supplementary.append({"요청": req.get("item", ""), "이유": req.get("reason", ""), "관련 외부 자료": hits})
            log.append({"source": "external", "item": req.get("item", ""), "status": "수집 완료",
                        "detail": f"외부 자료 {len(hits)}건"})
        else:
            log.append({"source": "external", "item": req.get("item", ""), "status": "수집 불가",
                        "detail": "출처 있는 외부 자료 중 해당 내용 없음 — 웹·API 외부 수집 필요"})
    return supplementary, log
