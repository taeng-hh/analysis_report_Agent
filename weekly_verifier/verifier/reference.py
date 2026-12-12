"""Recompute reference values from CSV; never trust an analyzer's numbers as truth."""
from __future__ import annotations

import csv
import hashlib
import os
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path


SOURCE_COMMIT = "b4ed04c89ad041835c4d5389f17f5e2a0867bc73"
SOURCE_URL = "https://github.com/taeng-hh/analysis_report_Agent/tree/" + SOURCE_COMMIT
ROOT = Path(__file__).resolve().parents[1]
BUNDLED_DATA = ROOT / "upstream/local_demo/data"


def default_data() -> Path:
    configured = os.environ.get("POCKETTWIN_DATA_DIR")
    if configured:
        return Path(configured).expanduser()
    for root in (ROOT, ROOT.parent):
        candidate = root / "local_demo/data"
        if (candidate / "internal/payments.csv").is_file():
            return candidate
    return BUNDLED_DATA


DEFAULT_DATA = default_data()


class MissingPeriodData(ValueError):
    """No payment rows to establish the requested comparison."""


def reference_for_state(data_dir, state):
    start = date.fromisoformat(state["period_start"])
    end = date.fromisoformat(state["period_end"])
    span = end - start + timedelta(days=1)
    previous_end = start - timedelta(days=1)
    previous_start = start - span
    periods = dict(start=start.isoformat(), end=end.isoformat(), compare_start=previous_start.isoformat(),
                   compare_end=previous_end.isoformat())
    try:
        return build_reference(data_dir, **periods)
    except MissingPeriodData as exc:
        return {"period": f"{start} ~ {end}", "compare_period": f"{previous_start} ~ {previous_end}",
                "missing_reason": str(exc), "current": {}, "previous": {}}


def rounded(value: Decimal, places: int = 1) -> float:
    return float(value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))


def change(current: int, previous: int) -> float | None:
    return rounded(Decimal(current - previous) / Decimal(previous) * 100) if previous else None


def _rows(path: Path, required: set[str]) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path.name}: 필요한 컬럼 없음: {', '.join(sorted(missing))}")
        return list(reader)


def _in_period(value: str, start: date, end: date) -> bool:
    return start <= date.fromisoformat(value[:10]) <= end


def _payment_metrics(payments, sessions, start, end):
    selected = [r for r in payments if _in_period(r["paid_at"], start, end)]
    completed = [r for r in selected if r["status"] == "완료"]
    refunds = [r for r in selected if r["status"] == "환불"]
    gross = sum(int(r["amount_krw"]) for r in completed)
    refund = sum(int(r["amount_krw"]) for r in refunds)
    payers = len({r["user_id"] for r in completed})
    active = len({r["user_id"] for r in sessions if _in_period(r["login_at"], start, end)})
    net = gross - refund
    return {
        "revenue": net, "gross_revenue": gross, "refund_amount": refund, "refund_count": len(refunds),
        "payment_count": len(completed), "paying_users": payers, "active_users": active or None,
        "arppu": rounded(Decimal(net) / payers, 0) if payers else None,
        "conversion_pct": rounded(Decimal(payers) / active * 100) if active else None,
    }


def build_reference(data_dir: Path = DEFAULT_DATA, *, start: str = "2026-11-30",
                    end: str = "2026-12-06", compare_start: str = "2026-11-23",
                    compare_end: str = "2026-11-29") -> dict:
    start_date, end_date, previous_start, previous_end = map(
        date.fromisoformat, (start, end, compare_start, compare_end))
    if end_date < start_date or previous_end < previous_start:
        raise ValueError("기간 종료일은 시작일 이후여야 합니다.")
    if end_date - start_date != previous_end - previous_start:
        raise ValueError("분석 기간과 비교 기간의 길이가 같아야 합니다.")
    if previous_end >= start_date:
        raise ValueError("비교 기간은 분석 기간 이전이어야 합니다.")
    specs = {
        "internal/payments.csv": {"payment_id", "user_id", "amount_krw", "status", "paid_at"},
        "internal/sessions.csv": {"user_id", "login_at"},
        "internal/items.csv": {"item_id", "item_name", "price_krw"},
        "internal/outfit_logs.csv": {"user_id", "item_id", "worn_at"},
        "external/fashion_trends.csv": {"trend_id", "keyword", "source_name", "source_url", "published_date"},
        "external/popular_characters.csv": {"char_id", "character_name", "source_name", "source_url", "published_date"},
    }
    rows, manifest = {}, []
    for name, fields in specs.items():
        path = data_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"{path} 파일이 없습니다. 팀 CSV 폴더를 --data-dir 또는 POCKETTWIN_DATA_DIR로 지정하세요.")
        rows[name] = _rows(path, fields)
        manifest.append({"file": name, "rows": len(rows[name]), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    payments, sessions = rows["internal/payments.csv"], rows["internal/sessions.csv"]
    if any(int(r["amount_krw"]) < 0 for r in payments):
        raise ValueError("샘플의 환불 금액도 양수로 기록되어야 합니다. 환불 부호 정책을 확인하세요.")
    ids = [r["payment_id"] for r in payments]
    if len(ids) != len(set(ids)):
        raise ValueError("중복 payment_id가 있습니다. 집계 전 원본 확인이 필요합니다.")
    current = _payment_metrics(payments, sessions, start_date, end_date)
    previous = _payment_metrics(payments, sessions, previous_start, previous_end)
    if not any(_in_period(r["paid_at"], start_date, end_date) for r in payments):
        raise MissingPeriodData("선택한 분석 기간의 결제 기록이 없습니다. 0원과 데이터 누락을 구분해 주세요.")
    if not any(_in_period(r["paid_at"], previous_start, previous_end) for r in payments):
        raise MissingPeriodData("선택한 비교 기간의 결제 기록이 없습니다.")

    wearers, wear_count = defaultdict(set), Counter()
    for row in rows["internal/outfit_logs.csv"]:
        if _in_period(row["worn_at"], start_date, end_date):
            wearers[row["item_id"]].add(row["user_id"])
            wear_count[row["item_id"]] += 1
    items = [{"item_id": r["item_id"], "name": r["item_name"], "price": int(r["price_krw"]),
              "wear_users": len(wearers[r["item_id"]]), "wear_count": wear_count[r["item_id"]]}
             for r in rows["internal/items.csv"]]
    items.sort(key=lambda r: (-r["wear_users"], -r["wear_count"], r["item_id"]))
    rankings = {"all": items, "paid": [r for r in items if r["price"] > 0]}
    external = []
    for filename, id_key, name_key in [("external/fashion_trends.csv", "trend_id", "keyword"),
                                       ("external/popular_characters.csv", "char_id", "character_name")]:
        for r in rows[filename]:
            external.append({"id": r[id_key], "name": r[name_key], "source": r["source_name"],
                             "url": r["source_url"], "grade": r.get("source_grade", ""),
                             "published": r["published_date"], "collected": r.get("collected_date", ""),
                             "content": r.get("description", r.get("survey_name", "")),
                             "kind": "trend" if id_key == "trend_id" else "character"})
    bundled = data_dir.resolve() == BUNDLED_DATA.resolve()
    return {
        "schema_version": 1, "source_url": SOURCE_URL if bundled else None,
        "source_commit": SOURCE_COMMIT if bundled else None,
        "dataset": "팀 저장소의 데모 샘플 (실서비스 실적 아님)",
        "period": f"{start} ~ {end}", "compare_period": f"{compare_start} ~ {compare_end}",
        "as_of": (end_date + timedelta(days=1)).isoformat(), "current": current, "previous": previous,
        "revenue_change_pct": change(current["revenue"], previous["revenue"]),
        "rankings": rankings, "external": external, "files": manifest,
        "policy": {
            "revenue": "기간 내 완료 금액 합계 - 기간 내 환불 금액 합계 (팀 샘플의 상태 기록 방식 기준)",
            "ranking": "착용 고유 사용자 수 내림차순, 동률은 착용 횟수. paid는 무료 기본 아이템 제외.",
            "scope": "매출·결제·아이템 순위·제공된 외부 출처 대조용 MVP. 실제 외부 원문 진위는 미검증.",
            "source_attribution": "source_commit은 팀 샘플의 출처 버전이며, 실제 파일 내용은 files의 SHA-256으로 확인.",
        },
    }
