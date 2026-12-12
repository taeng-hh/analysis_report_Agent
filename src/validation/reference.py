"""[정량 검증] 원본 CSV → 독립 기준값 (분석 Agent 의 계산 결과·함수를 쓰지 않는다).

- 분석 Agent(local_demo/pipeline/collectors.py + metrics.py)는 pandas 로 집계한다.
  여기서는 csv 모듈로 원본 행을 직접 읽어 일자별 색인을 만들고 Decimal 로 다시 계산한다
  (같은 구현의 버그가 분석·검증에 동시에 생기지 않게).
- 공유하는 것: 원본 파일·컬럼 정의(SCHEMA), 지표 정의([BL-03]/[BL-04]), 기간 정책(period.py), 마스킹 정책([VC-05-3]).
- 결과는 '공개용 기준값(snapshot)'으로만 내보낸다: 1~4명 같은 소수 인원은 실제 값 대신 masked 상태로 바꾸고,
  사용자 ID·사용자별 행은 담지 않는다. 검증 피드백·세션 캐시·로그에는 이 snapshot 만 쓴다.
"""
from __future__ import annotations

import csv
import hashlib
import io
import os
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from src.validation.period import Bucket, PeriodSpec

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = ROOT / "local_demo" / "data" / "internal"

# 원본 파일·필수 컬럼 (포켓트윈 고정 스키마 — 한곳에서 관리)
SCHEMA: dict[str, tuple[str, ...]] = {
    "payments.csv": ("payment_id", "user_id", "amount_krw", "status", "paid_at"),
    "sessions.csv": ("user_id", "login_at"),
    "items.csv": ("item_id", "item_name", "price_krw"),
    "outfit_logs.csv": ("user_id", "item_id", "worn_at"),
}
# 있으면 쓰는 컬럼 (상품 유형별 매출, 카테고리, 신규 아이템)
OPTIONAL: dict[str, tuple[str, ...]] = {"payments.csv": ("product_type",), "items.csv": ("category", "release_date")}
STATUS_DONE, STATUS_REFUND = "완료", "환불"
VALID_STATUS = {STATUS_DONE, STATUS_REFUND}
MIN_CELL = 5                 # [VC-05-3] 최소 집계 인원
MASKED_SORT = Decimal("4.5")  # 기존 인기 순위 정책: 가린 인원(1~4명)은 4.5 로 보고 정렬
POLICY_VERSION = "qv-1"      # 지표·반올림·마스킹 정책 버전 (캐시 키에 포함)


class SourceDataError(Exception):
    """원본 데이터로 기준값을 만들 수 없음. message 에는 파일·컬럼·행 수만 (사용자 값 없음)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def data_dir() -> Path:
    """원본 내부 CSV 폴더 (환경변수 POCKETTWIN_INTERNAL_DATA_DIR 로 바꿀 수 있음, 절대경로 하드코딩 없음)."""
    configured = os.getenv("POCKETTWIN_INTERNAL_DATA_DIR")
    return Path(configured).expanduser() if configured else DEFAULT_DATA_DIR


def data_version(folder: Path | None = None) -> str:
    """원본 데이터 버전 = 검증에 쓰는 CSV 들의 SHA-256 을 합친 값 (파일이 없으면 'missing:<파일>')."""
    folder = folder or data_dir()
    h = hashlib.sha256()
    for name in SCHEMA:
        path = folder / name
        if not path.is_file():
            return f"missing:{name}"
        h.update(name.encode())
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


# ── 원본 로드 + 유효성 검사 ───────────────────────────────────────────────────
def _day(value: str, name: str, col: str, rowno: int) -> str:
    """'YYYY-MM-DD...' → 'YYYY-MM-DD'. 형식이 틀리면 SourceDataError (값은 메시지에 넣지 않음)."""
    d = (value or "")[:10]
    try:
        date.fromisoformat(d)
        if len(d) != 10:
            raise ValueError
    except ValueError:
        raise SourceDataError("bad_date", f"{name} {rowno}행 {col} 날짜 형식 오류") from None
    return d


@dataclass
class SourceData:
    """한 검증 회차에서 한 번만 읽는 원본 색인. 세션 캐시에 저장하지 않는다 (사용자 단위 값 포함)."""
    version: str
    files: list[dict]
    pay_by_day: dict[str, list[tuple[str, int, str, str]]]   # 일자 → [(상태, 금액, 사용자, 상품 유형)]
    sess_by_day: dict[str, set[str]]                          # 일자 → 접속 사용자 집합
    logs_by_day: dict[str, list[tuple[str, str]]]             # 일자 → [(사용자, 아이템)]
    items: list[dict]                                         # items.csv 순서 유지 (동점 순위 정책)
    activity_first: date | None
    activity_last: date | None


def _read_csv(folder: Path, name: str) -> tuple[list[dict], dict]:
    path = folder / name
    if not path.is_file():
        raise SourceDataError("missing_file", f"필수 원본 파일 없음: {name}")
    raw = path.read_bytes()
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    missing = [c for c in SCHEMA[name] if c not in (reader.fieldnames or [])]
    if missing:
        raise SourceDataError("missing_column", f"{name} 필수 컬럼 없음: {', '.join(missing)}")
    rows = list(reader)
    return rows, {"file": name, "rows": len(rows), "sha256": hashlib.sha256(raw).hexdigest()}


def load_source(folder: Path | None = None) -> SourceData:
    """원본 CSV 4개를 읽어 검사하고 일자별 색인을 만든다. 문제가 있으면 SourceDataError."""
    folder = folder or data_dir()
    tables, files = {}, []
    for name in SCHEMA:
        tables[name], meta = _read_csv(folder, name)
        files.append(meta)
    version = hashlib.sha256()
    for meta in files:
        version.update(meta["file"].encode())
        version.update(bytes.fromhex(meta["sha256"]))

    pay_by_day: dict[str, list] = defaultdict(list)
    seen: set[str] = set()
    for n, r in enumerate(tables["payments.csv"], 2):
        pid = r["payment_id"]
        if not pid:
            raise SourceDataError("bad_payment_id", f"payments.csv {n}행 payment_id 비어 있음")
        if pid in seen:
            raise SourceDataError("duplicate_payment_id", "payments.csv 에 중복 payment_id 가 있습니다")
        seen.add(pid)
        amount = (r["amount_krw"] or "").strip()
        if not amount.isdigit():
            raise SourceDataError("bad_amount", f"payments.csv {n}행 amount_krw 형식 오류 (0 이상의 정수 원 단위여야 함)")
        if r["status"] not in VALID_STATUS:
            raise SourceDataError("bad_status", f"payments.csv {n}행 status 값이 허용 목록({'/'.join(sorted(VALID_STATUS))}) 밖")
        pay_by_day[_day(r["paid_at"], "payments.csv", "paid_at", n)].append(
            (r["status"], int(amount), r["user_id"], r.get("product_type", "")))

    sess_by_day: dict[str, set] = defaultdict(set)
    for n, r in enumerate(tables["sessions.csv"], 2):
        sess_by_day[_day(r["login_at"], "sessions.csv", "login_at", n)].add(r["user_id"])

    logs_by_day: dict[str, list] = defaultdict(list)
    for n, r in enumerate(tables["outfit_logs.csv"], 2):
        logs_by_day[_day(r["worn_at"], "outfit_logs.csv", "worn_at", n)].append((r["user_id"], r["item_id"]))

    items = []
    for n, r in enumerate(tables["items.csv"], 2):
        price = (r["price_krw"] or "").strip()
        if not price.isdigit():
            raise SourceDataError("bad_price", f"items.csv {n}행 price_krw 형식 오류")
        items.append({"item_id": r["item_id"], "name": r["item_name"], "price": int(price),
                      "category": r.get("category", ""), "release_date": (r.get("release_date") or "")[:10]})
    days = sorted(sess_by_day)
    first = date.fromisoformat(days[0]) if days else None
    last = date.fromisoformat(days[-1]) if days else None
    return SourceData(version.hexdigest(), files, dict(pay_by_day), dict(sess_by_day), dict(logs_by_day),
                      items, first, last)


# ── 기간 집계 (독립 계산) ──────────────────────────────────────────────────────
def _days(start: date, end: date):
    d = start
    while d <= end:
        yield d.isoformat()
        d += timedelta(days=1)


@dataclass
class PeriodTotals:
    """한 기간의 실제 집계 (사용자 집합은 크기만 남김)."""
    complete: bool                      # 원본 활동 데이터가 기간 전체를 덮는지
    gap_days: int                       # 기간 안 접속 기록이 하나도 없는 날 수 (누락 의심)
    gross: int = 0
    refund_amount: int = 0
    refund_count: int = 0
    payment_count: int = 0
    payers: int = 0
    active: int = 0
    by_product: dict = field(default_factory=dict)
    package_count: int = 0
    package_revenue: int = 0
    top1_share: Decimal = Decimal(0)
    wear_users: dict = field(default_factory=dict)     # 아이템 → 고유 착용 사용자 수
    wear_count: dict = field(default_factory=dict)     # 아이템 → 착용 횟수
    total_wear: int = 0

    @property
    def revenue(self) -> int:
        return self.gross - self.refund_amount            # [BL-03-1]


def period_totals(src: SourceData, start: date, end: date, with_items: bool = True) -> PeriodTotals:
    """기간 [start, end] 집계. 활동 데이터 범위 밖이면 complete=False (0 으로 확정하지 않음)."""
    complete = bool(src.activity_first and src.activity_first <= start and end <= src.activity_last)
    t = PeriodTotals(complete=complete, gap_days=0)
    payers, active = set(), set()
    by_user: Counter = Counter()
    by_product: Counter = Counter()
    wearers: dict[str, set] = defaultdict(set)
    wear_count: Counter = Counter()
    for day in _days(start, end):
        for status, amount, user, ptype in src.pay_by_day.get(day, ()):
            if status == STATUS_DONE:
                t.gross += amount
                t.payment_count += 1
                payers.add(user)
                by_user[user] += amount
                by_product[ptype] += amount
                if ptype == "package":
                    t.package_count += 1
                    t.package_revenue += amount
            else:
                t.refund_amount += amount
                t.refund_count += 1
        users = src.sess_by_day.get(day)
        if users:
            active |= users
        elif complete:
            t.gap_days += 1
        if with_items:
            for user, item in src.logs_by_day.get(day, ()):
                wearers[item].add(user)
                wear_count[item] += 1
                t.total_wear += 1
    t.payers, t.active = len(payers), len(active)
    t.by_product = dict(by_product)
    if by_user:
        t.top1_share = Decimal(max(by_user.values())) / Decimal(sum(by_user.values())) * 100
    t.wear_users = {k: len(v) for k, v in wearers.items()}
    t.wear_count = dict(wear_count)
    return t


# ── 공개용 기준값 (snapshot) ─────────────────────────────────────────────────
# 항목 형식: {"status": ok|masked|na|no_compare|unknown, "value": "Decimal 문자열", "alts": [...], "unit": 단위}
#   ok=숫자 확인 가능, masked=1~4명(실제 값 미보관), na=정의상 계산 불가(분모 0 등),
#   no_compare=비교 기간 없음, unknown=원본 완전성 확인 불가
def _ok(value, unit: str, alts=()) -> dict:
    entry = {"status": "ok", "value": str(value), "unit": unit}
    alt = [str(a) for a in alts if a is not None and str(a) != str(value)]
    if alt:
        entry["alts"] = alt
    return entry


def _st(status: str, unit: str) -> dict:
    return {"status": status, "unit": unit}


def _people(n: int, complete: bool = True) -> dict:
    if not complete:
        return _st("unknown", "명")
    return _st("masked", "명") if 0 < n < MIN_CELL else _ok(n, "명")


def _is_masked(n: int) -> bool:
    return 0 < n < MIN_CELL


def _round_half_even_float(x: float, nd: int = 0) -> Decimal:
    """기존 분석 코드(Python round, float) 와 같은 반올림 결과 — 정책값(alts) 비교용."""
    return Decimal(str(round(x, nd))) if nd else Decimal(int(round(x)))


def _period_entries(t: PeriodTotals | None, prefix: str, out: dict) -> None:
    keys = ("revenue", "gross_revenue", "refund_amount", "refund_count", "payment_count", "paying_users",
            "active_users", "arppu", "conversion_pct", "top1_share_pct", "package_count", "package_revenue")
    units = {"revenue": "원", "gross_revenue": "원", "refund_amount": "원", "refund_count": "건", "payment_count": "건",
             "paying_users": "명", "active_users": "명", "arppu": "원", "conversion_pct": "%", "top1_share_pct": "%",
             "package_count": "건", "package_revenue": "원"}
    if t is None:
        for k in keys:
            out[f"{prefix}.{k}"] = _st("no_compare", units[k])
        return
    if not t.complete:
        for k in keys:
            out[f"{prefix}.{k}"] = _st("unknown", units[k])
        return
    activity_ok = t.gap_days == 0
    out[f"{prefix}.revenue"] = _ok(t.revenue, "원")
    out[f"{prefix}.gross_revenue"] = _ok(t.gross, "원")
    out[f"{prefix}.refund_amount"] = _ok(t.refund_amount, "원")
    out[f"{prefix}.refund_count"] = _ok(t.refund_count, "건")
    out[f"{prefix}.payment_count"] = _ok(t.payment_count, "건")
    out[f"{prefix}.paying_users"] = _people(t.payers)
    out[f"{prefix}.active_users"] = _people(t.active, activity_ok)
    out[f"{prefix}.package_count"] = _ok(t.package_count, "건")
    out[f"{prefix}.package_revenue"] = _ok(t.package_revenue, "원")
    out[f"{prefix}.top1_share_pct"] = _ok(t.top1_share, "%")
    # ARPPU [BL-03-4] — 결제 사용자 0명이면 0 (기존 정책), 가린 인원이면 비공개
    if _is_masked(t.payers):
        out[f"{prefix}.arppu"] = _st("masked", "원")
    elif t.payers == 0:
        out[f"{prefix}.arppu"] = _ok(0, "원")
    else:
        exact = Decimal(t.revenue) / t.payers
        out[f"{prefix}.arppu"] = _ok(exact, "원", [_round_half_even_float(t.revenue / t.payers)])
    # 결제 전환율 [BL-03-5] — 활성 0명이면 0 (기존 정책)
    if not activity_ok:
        out[f"{prefix}.conversion_pct"] = _st("unknown", "%")
    elif _is_masked(t.payers) or _is_masked(t.active):
        out[f"{prefix}.conversion_pct"] = _st("masked", "%")
    elif t.active == 0:
        out[f"{prefix}.conversion_pct"] = _ok(0, "%")
    else:
        exact = Decimal(t.payers) / Decimal(t.active) * 100
        out[f"{prefix}.conversion_pct"] = _ok(exact, "%", [_round_half_even_float(t.payers / t.active * 100, 1)])
    # 상품 유형별 매출과 비중 [BL-03-7] (비중 분모 = 총매출, 기존 정책)
    for ptype, amount in t.by_product.items():
        out[f"{prefix}.product.{ptype}"] = _ok(amount, "원")
        share = Decimal(amount) / Decimal(t.revenue) * 100 if t.revenue else Decimal(0)
        out[f"{prefix}.share.{ptype}"] = _ok(share, "%")


def _num_of(entry: dict) -> Decimal | None:
    return Decimal(entry["value"]) if entry.get("status") == "ok" else None


def _values(entry: dict) -> list[Decimal]:
    if entry.get("status") != "ok":
        return []
    return [Decimal(entry["value"])] + [Decimal(a) for a in entry.get("alts", [])]


def delta_entry(cur: dict, prev: dict, pp: bool = False) -> dict:
    """증감률(%) 또는 비율 차이(%p). 기존 정책: 비교 없음 / 가린 값 포함 → 산출 불가 / 전 기간 0 → 비교 불가."""
    unit = "%p" if pp else "%"
    statuses = {cur.get("status"), prev.get("status")}
    if "no_compare" in statuses:
        return _st("no_compare", unit)
    if "unknown" in statuses:
        return _st("unknown", unit)
    if "masked" in statuses:
        return _st("masked", unit)
    cur_vals, prev_vals = _values(cur), _values(prev)
    exact = (cur_vals[0], prev_vals[0])
    policy = (cur_vals[-1], prev_vals[-1])  # alts 가 없으면 exact 와 같음
    if pp:
        return _ok(exact[0] - exact[1], unit, [policy[0] - policy[1]])
    if exact[1] == 0:
        return _st("na", unit)
    # 정확값 + 정책 반올림 값끼리 계산한 값 (기존 코드는 반올림된 ARPPU 등으로 증감률을 계산한다)
    alts = [(policy[0] - policy[1]) / policy[1] * 100] if policy[1] else []
    return _ok((exact[0] - exact[1]) / exact[1] * 100, unit, alts)


def _ranking(items: list[dict], users: dict, counts: dict, paid_only: bool) -> list[dict]:
    """기존 인기 순위 정책: 착용 사용자 수(가린 값은 4.5) → 착용 횟수 내림차순, 동률은 items.csv 순서.
    같은 (사용자 수, 횟수) 키는 같은 동점 그룹 번호를 받는다 (그룹 안 순서는 어느 쪽이어도 인정)."""
    pool = [it for it in items if it["price"] > 0] if paid_only else list(items)

    def key(it):
        n = users.get(it["item_id"], 0)
        return (MASKED_SORT if _is_masked(n) else Decimal(n), counts.get(it["item_id"], 0))
    ordered = sorted(pool, key=key, reverse=True)  # 안정 정렬 → 동률은 원래 순서
    out, prev_key, group = [], None, 0
    for it in ordered:
        k = key(it)
        if k != prev_key:
            group += 1
            prev_key = k
        n = users.get(it["item_id"], 0)
        out.append({"item_id": it["item_id"], "name": it["name"], "paid": it["price"] > 0, "group": group,
                    "wear_users": _people(n), "wear_count": _ok(counts.get(it["item_id"], 0), "회")})
    return out


def _bucket_entries(src: SourceData, b: Bucket, items: list[dict]) -> dict:
    t = period_totals(src, b.start, b.end)
    paid = {it["item_id"] for it in items if it["price"] > 0}
    entry = {"label": b.label, "period": b.text, "days": b.days, "status": b.status}
    if not t.complete:
        entry["complete"] = False
        return entry
    entry["complete"] = t.gap_days == 0
    entry["revenue"] = _ok(t.revenue, "원")
    entry["daily_revenue"] = _ok(Decimal(t.revenue) / b.days, "원", [_round_half_even_float(t.revenue / b.days)])
    entry["payment_count"] = _ok(t.payment_count, "건")
    entry["paying_users"] = _people(t.payers)
    entry["active_users"] = _people(t.active, t.gap_days == 0)
    # 구간 착용 상위 3개 (기존: 유료 아이템, 실제 고유 사용자 수 내림차순) — 동점 때문에 3위 경계값 이상이면 모두 인정
    ranked = sorted(((n, i) for i, n in t.wear_users.items() if i in paid), reverse=True)
    if ranked:
        cutoff = ranked[min(2, len(ranked) - 1)][0]
        entry["top_items"] = {i: _people(n) for n, i in ranked if n >= cutoff}
    else:
        entry["top_items"] = {}
    return entry


@dataclass
class Reference:
    """독립 기준값 묶음. snapshot 만 밖으로 내보낸다."""
    spec: PeriodSpec
    version: str
    snapshot: dict


def build_reference(spec: PeriodSpec, src: SourceData) -> Reference:
    """기간 정책(spec) + 원본(src) → 공개용 기준값. 분석 Agent 결과는 입력으로 받지 않는다."""
    cur = period_totals(src, spec.start, spec.end)
    prev = period_totals(src, *spec.compare) if spec.compare else None
    e: dict = {}
    _period_entries(cur, "current", e)
    _period_entries(prev, "previous", e)
    for k in ("revenue", "gross_revenue", "refund_amount", "refund_count", "payment_count",
              "paying_users", "active_users", "arppu", "package_count", "package_revenue"):
        e[f"delta.{k}"] = delta_entry(e[f"current.{k}"], e[f"previous.{k}"])
    e["delta.conversion_pct"] = delta_entry(e["current.conversion_pct"], e["previous.conversion_pct"], pp=True)
    # 장기 리포트 주 평균 [BL-14-1] (기간 합계 ÷ 기간 주 수)
    if spec.mode == "long":
        for p in ("current", "previous"):
            for k in ("revenue", "payment_count", "refund_count", "refund_amount"):
                src_e = e[f"{p}.{k}"]
                e[f"week_avg.{p}.{k}"] = (_ok(Decimal(src_e["value"]) * 7 / spec.days, src_e["unit"])
                                          if src_e["status"] == "ok" else _st(src_e["status"], src_e["unit"]))
    # 아이템
    items = src.items
    for it in items:
        iid = it["item_id"]
        e[f"item.{iid}.current.wear_users"] = _people(cur.wear_users.get(iid, 0), cur.complete)
        e[f"item.{iid}.current.wear_count"] = _ok(cur.wear_count.get(iid, 0), "회") if cur.complete else _st("unknown", "회")
        if prev is None:
            e[f"item.{iid}.previous.wear_users"] = _st("no_compare", "명")
            e[f"item.{iid}.previous.wear_count"] = _st("no_compare", "회")
        else:
            e[f"item.{iid}.previous.wear_users"] = _people(prev.wear_users.get(iid, 0), prev.complete)
            e[f"item.{iid}.previous.wear_count"] = _ok(prev.wear_count.get(iid, 0), "회") if prev.complete else _st("unknown", "회")
        # 신규 아이템 반응 [BL-04-6] — 기존 정책: 기간 시작 14일 전~기간 중 출시, 출시 후 7일(기간 끝까지)
        if it["release_date"]:
            rel = date.fromisoformat(it["release_date"])
            if 0 <= (spec.start - rel).days <= 14 or rel >= spec.start:
                last = min(rel + timedelta(days=6), spec.end)
                n = period_totals(src, rel, last).wear_users.get(iid, 0) if last >= rel else 0
                e[f"item.{iid}.new7"] = _people(n)
                e[f"item.{iid}.new7_days"] = _ok((last - rel).days + 1, "일")
    snapshot = {
        "policy_version": POLICY_VERSION,
        "data_version": src.version,
        "period": spec.text,
        "compare_period": spec.compare_text,
        "wanted_compare_period": f"{spec.wanted_compare[0]} ~ {spec.wanted_compare[1]}",
        "compare_basis": spec.basis,
        "mode": spec.mode,
        "target_period": f"{spec.target[0]} ~ {spec.target[1]}" if spec.target else None,
        "activity_range": (f"{src.activity_first} ~ {src.activity_last}" if src.activity_first else None),
        "current_complete": cur.complete and cur.gap_days == 0,
        "previous_complete": (prev.complete and prev.gap_days == 0) if prev else None,
        "current_gap_days": cur.gap_days,
        "values": e,
        "items": [{"item_id": it["item_id"], "name": it["name"], "paid": it["price"] > 0,
                   "category": it["category"]} for it in items],
        "ranking_paid": _ranking(items, cur.wear_users, cur.wear_count, paid_only=True) if cur.complete else [],
        "ranking_all": _ranking(items, cur.wear_users, cur.wear_count, paid_only=False) if cur.complete else [],
        "buckets": [_bucket_entries(src, b, items) for b in spec.buckets],
        "bucket_unit": spec.unit,
    }
    return Reference(spec, src.version, snapshot)
