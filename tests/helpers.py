"""테스트 공용: 합성 CSV(정답을 손으로 계산할 수 있는 소규모 데이터), 가짜 LLM, 정상 초안 생성기.

실제 LLM·외부 네트워크는 쓰지 않는다. 원본 샘플 CSV 는 읽기만 한다 (수정 금지).
"""
from __future__ import annotations

import csv
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "local_demo"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from langchain_core.messages import AIMessage  # noqa: E402
from langchain_core.runnables import RunnableLambda  # noqa: E402

from src.validation.quantitative import fmt_value  # noqa: E402

SAMPLE_WEEK = {"period_start": "2026-11-30", "period_end": "2026-12-06"}

ITEMS = [  # item_id, name, category, price, release
    ("I001", "기본 흰 티셔츠", "top", 0, "2024-03-01"),
    ("I010", "체크 코트", "outer", 3900, "2024-05-01"),
    ("I011", "니트 비니", "accessory", 2900, "2024-05-01"),
    ("I012", "카고 팬츠", "bottom", 2900, "2024-05-01"),
    ("I013", "별 키링", "accessory", 1900, "2024-05-01"),
]


def day_range(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def write_dataset(folder: Path, payments=(), sessions=(), logs=(), items=ITEMS,
                  drop_columns: dict | None = None, skip_files=()) -> Path:
    """합성 원본 CSV 4개를 folder 에 쓴다. payments: (id, user, amount, status, 'YYYY-MM-DD', product_type)."""
    folder.mkdir(parents=True, exist_ok=True)
    drop_columns = drop_columns or {}
    tables = {
        "payments.csv": (["payment_id", "user_id", "product_type", "product_id", "item_id", "amount_krw", "status", "paid_at", "store"],
                         [[pid, u, pt, "X", "X", amt, st, f"{d} 12:00:00", "Google Play"] for pid, u, amt, st, d, pt in payments]),
        "sessions.csv": (["user_id", "login_at", "duration_min"], [[u, f"{d} 09:00:00", "10"] for u, d in sessions]),
        "items.csv": (["item_id", "item_name", "category", "style_tags", "price_krw", "release_date"],
                      [[i, n, c, "기본", str(p), r] for i, n, c, p, r in items]),
        "outfit_logs.csv": (["log_id", "user_id", "character_id", "item_id", "slot", "worn_at"],
                            [[f"W{k}", u, f"{u}_c1", i, "상의", f"{d} 10:00:00"] for k, (u, i, d) in enumerate(logs)]),
    }
    for name, (header, rows) in tables.items():
        if name in skip_files:
            continue
        drop = set(drop_columns.get(name, ()))
        keep = [k for k, h in enumerate(header) if h not in drop]
        with (folder / name).open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow([header[k] for k in keep])
            for r in rows:
                w.writerow([r[k] for k in keep])
    return folder


def basic_dataset(folder: Path, start=date(2027, 1, 1), end=date(2027, 3, 31), extra_payments=(), extra_logs=(),
                  extra_sessions=(), **kw) -> Path:
    """기본 합성 데이터: start~end 매일 u1~u20 접속(20명 활성). 결제·착용은 인자로 추가."""
    sessions = [(f"u{n}", d) for d in day_range(start, end) for n in range(1, 21)] + list(extra_sessions)
    return write_dataset(folder, payments=extra_payments, sessions=sessions, logs=extra_logs, **kw)


# ── 가짜 LLM (실제 API 호출 없음, 호출 횟수 기록) ─────────────────────────────────
class FakeLLM(RunnableLambda):
    """초안 작성용: invoke → AIMessage(draft). 검증용: with_structured_output(schema).invoke → schema(**verdict)."""

    def __init__(self, draft_fn=None, verdict_fn=None, calls=None):
        self.calls = calls if calls is not None else {"draft": 0, "verify": 0}
        self._draft_fn, self._verdict_fn = draft_fn, verdict_fn

        def run(prompt):
            self.calls["draft"] += 1
            return AIMessage(content=self._draft_fn(prompt) if self._draft_fn else "")
        super().__init__(run)

    def with_structured_output(self, schema, **kwargs):
        def run(prompt):
            self.calls["verify"] += 1
            v = self._verdict_fn(prompt) if self._verdict_fn else {"passed": True, "route": "pass", "feedback": []}
            return schema(**v)
        return RunnableLambda(run)


def verdict(route="pass", feedback=(), missing=()):
    return lambda prompt: {"passed": route == "pass", "route": route, "feedback": list(feedback),
                           "missing_data": list(missing)}


# ── 정상 초안 (기준값 snapshot → 리포트 형식 마크다운) ───────────────────────────
def val(snapshot: dict, key: str, signed: bool = False) -> str:
    e = snapshot["values"][key]
    if e["status"] == "masked":
        return "5명 미만"
    if e["status"] in ("na", "no_compare"):
        return "비교 불가"
    return fmt_value(Decimal(e["value"]), e["unit"], signed=signed)


def normal_draft(snapshot: dict, with_table: bool = True, with_top: bool = True) -> str:
    """기준값과 일치하는 초안 (표 + 본문 + 인기 TOP3)."""
    has_cmp = bool(snapshot.get("compare_period"))
    head = f"기간: {snapshot['period']}" + (f" (비교: {snapshot['compare_period']}, 직전 같은 길이 기간)" if has_cmp else "")
    lines = [head, "", "## 1. 요약",
             f"- 총매출은 {val(snapshot, 'current.revenue')}" + (
                 f" (전주 {val(snapshot, 'previous.revenue')}, {val(snapshot, 'delta.revenue', True)})" if has_cmp else "")
             + "입니다.", "", "## 2. 매출/결제 분석"]
    metrics = [("총매출(원)", "revenue"), ("결제 건수(건)", "payment_count"), ("결제 사용자 수(명)", "paying_users"),
               ("ARPPU(원)", "arppu"), ("활성 사용자 수(명)", "active_users"), ("결제 전환율(%)", "conversion_pct"),
               ("환불 건수(건)", "refund_count"), ("환불 금액(원)", "refund_amount")]
    if with_table:
        lines += ["| 지표 | 이번 기간 | 비교 기간 | 증감 |", "|---|---|---|---|"]
        for label, k in metrics:
            lines.append(f"| {label} | {val(snapshot, 'current.' + k)} | {val(snapshot, 'previous.' + k)} | "
                         f"{val(snapshot, 'delta.' + k, True)} |")
    if with_top and snapshot.get("ranking_paid"):
        lines += ["", "## 3. 아이템(옷) 이용 분석", "- **인기 TOP 3 아이템**:"]
        for i, r in enumerate(snapshot["ranking_paid"][:3], 1):
            w = r["wear_users"]
            users = "5명 미만" if w["status"] == "masked" else f"{int(Decimal(w['value'])):,}명"
            lines.append(f"  {i}. {r['name']} — 착용 사용자 {users}")
    lines += ["", "## 4. 운영 제안", "1. 목표: 다음 주 총매출 1,000,000원 달성 (예상 증가율 +10.0%)"]
    return "\n".join(lines)
