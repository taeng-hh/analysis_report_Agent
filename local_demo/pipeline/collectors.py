"""[1단계 대체] 파일 기반 수집 노드 — DB·수집 LLM 없이 local_demo/data 의 CSV 를 읽는다.

- collect_internal: 사용자 단위 원본(CSV) → 개인정보 없는 '집계 통계'만 반환 (README 팀 규칙)
- collect_external: 외부 트렌드 CSV → 출처 없는 행 제외, 신선도·등급 표시 후 반환
"""
from datetime import date
from pathlib import Path

import pandas as pd

DATA = Path(__file__).resolve().parent.parent / "data"
PERIOD = (date(2026, 11, 30), date(2026, 12, 6))
COMPARE = (date(2026, 11, 23), date(2026, 11, 29))
COLLECTED = date(2026, 12, 7)
MIN_CELL = 5  # [VC-05-3] 최소 집계 인원


def _read(name: str, folder: str = "internal") -> pd.DataFrame:
    return pd.read_csv(DATA / folder / name, encoding="utf-8-sig", dtype=str, keep_default_na=False)


def _in(series: pd.Series, period: tuple[date, date]) -> pd.Series:
    d = series.str[:10]
    return (d >= period[0].isoformat()) & (d <= period[1].isoformat())


def _count(n: int) -> int | str:
    return n if n == 0 or n >= MIN_CELL else "5명 미만"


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
        "paying_users": int(done["user_id"].nunique()),
        "active_users": int(active),
        "top1_user_revenue_share_pct": round(by_user.max() / by_user.sum() * 100, 1) if len(by_user) else 0.0,
        "revenue_by_product_type": {k: int(v) for k, v in done.groupby("product_type")["amount"].sum().items()},
    }


def collect_internal(state) -> dict:
    users, items = _read("users.csv"), _read("items.csv")
    sessions, logs = _read("sessions.csv"), _read("outfit_logs.csv")
    pay, inv = _read("payments.csv"), _read("inventory.csv")
    pay["amount"] = pay["amount_krw"].astype(int)
    events = _read("events.csv")

    # 매출/결제 (환불은 총매출에서 차감은 analysis 단계에서 계산식대로)
    payment_summary = {"this": _payment_block(pay, sessions, PERIOD),
                       "compare": _payment_block(pay, sessions, COMPARE)}
    pkg = pay[_in(pay["paid_at"], PERIOD) & (pay.status == "완료") & (pay.product_type == "package")]
    payment_summary["package_sales"] = {"윈터 클라우드 패키지": {"count": int(len(pkg)), "revenue": int(pkg["amount"].sum())}}

    # 아이템 이용
    item_rows = []
    for _, it in items.iterrows():
        row = {"item_id": it.item_id, "name": it.item_name, "category": it.category,
               "tags": it.style_tags.split(";"), "price": int(it.price_krw), "release_date": it.release_date}
        for key, period in (("this", PERIOD), ("compare", COMPARE)):
            w = logs[(logs.item_id == it.item_id) & _in(logs["worn_at"], period)]
            row[f"wear_count_{key}"] = int(len(w))
            row[f"wear_users_{key}"] = int(w["user_id"].nunique())
        owners = inv[(inv.item_id == it.item_id) & (inv.acquired_date <= PERIOD[1].isoformat())]
        row["owners"] = int(owners["user_id"].nunique())
        rel = date.fromisoformat(it.release_date)
        if 0 <= (PERIOD[0] - rel).days <= 14 or rel >= PERIOD[0]:
            end = min(rel.toordinal() + 6, PERIOD[1].toordinal())
            w7 = logs[(logs.item_id == it.item_id) & _in(logs["worn_at"], (rel, date.fromordinal(end)))]
            row["new_item_7day_wear_users"] = int(w7["user_id"].nunique())
            row["new_item_days_observed"] = end - rel.toordinal() + 1
        item_rows.append(row)

    # 사용자 세그먼트 (가입 경과일·마지막 접속 경과일 — 단일 기준으로만 나눔, [VC-05-4])
    ref = pd.Timestamp(PERIOD[1])
    u = users.copy()
    u["tenure"] = (ref - pd.to_datetime(u["first_play_date"])).dt.days
    u["idle"] = (ref - pd.to_datetime(u["last_login_at"].str[:10])).dt.days
    done = pay[(pay.status == "완료") & _in(pay["paid_at"], PERIOD)]
    rev_by_user = done.groupby("user_id")["amount"].sum()
    active_this = set(sessions[_in(sessions["login_at"], PERIOD)]["user_id"])
    active_prev = set(sessions[_in(sessions["login_at"], COMPARE)]["user_id"])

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
        "total_registered_users": int(len(u)),
        # 신규(14일 이내) 결제자는 5명 미만이라 단독 구간이면 전체-나머지로 역산됨([VC-05-5]) → 90일 이하로 합침
        "by_play_tenure": seg("tenure", [-1, 90, 365, 10_000], ["90일 이하(신규 포함)", "91~365일", "1년 초과"]),
        "new_users_within_14days": _count(int((u.tenure <= 14).sum())),
        "by_days_since_last_login": seg("idle", [-1, 6, 13, 29, 89, 10_000],
                                        ["0~6일(활성)", "7~13일(휴면 위험)", "14~29일(휴면)", "30~89일(이탈)", "90일 이상(장기 이탈)"],
                                        with_activity=False),
        "churn_risk_last_week_active_but_absent_this_week": _count(len(active_prev - active_this)),
        "returned_this_week_absent_last_week": _count(len((active_this - active_prev) & set(u.loc[u.tenure > 14, "user_id"]))),
    }

    # 스타일 태그 점유율 (착용 횟수 기준)
    tag_map = {r["item_id"]: r["tags"] for r in item_rows}
    style = {}
    for key, period in (("this", PERIOD), ("compare", COMPARE)):
        w = logs[_in(logs["worn_at"], period)]
        cnt = w["item_id"].map(tag_map).explode().value_counts()
        style[key] = {t: int(c) for t, c in cnt.items() if t not in ("기본",)}
    total_wear = {k: int(_in(logs["worn_at"], p).sum()) for k, p in (("this", PERIOD), ("compare", COMPARE))}

    return {"internal_data": {
        "period": f"{PERIOD[0]} ~ {PERIOD[1]}",
        "compare_period": f"{COMPARE[0]} ~ {COMPARE[1]}",
        "payment_summary": payment_summary,
        "outfit_usage": {"items": item_rows, "total_wear_count": total_wear, "style_tag_wear_count": style},
        "user_segments": user_segments,
        "events": events.to_dict("records"),
    }}


def _freshness(published: str) -> str:
    if not published:
        return "게시일 미상"
    p = published + ("-01" if len(published) == 7 else "-01-01" if len(published) == 4 else "")
    days = (COLLECTED - date.fromisoformat(p)).days
    return "최근 30일 이내" if days <= 30 else f"지난 트렌드({days}일 경과)"


def collect_external(state) -> dict:
    out = {"fashion_trends": [], "popular_characters": [], "excluded": []}
    for name, key in (("fashion_trends.csv", "fashion_trends"), ("popular_characters.csv", "popular_characters")):
        df = _read(name, "external")
        for r in df.to_dict("records"):
            if not r["source_name"]:
                out["excluded"].append({"item": r.get("keyword") or r.get("character_name"),
                                        "reason": "출처 없음 — 외부 데이터 출처 필수 규칙으로 제외"})
                continue
            r["source"] = f"{r['source_name']}, {r['published_date'] or '날짜 미상'}"
            r["freshness"] = _freshness(r["published_date"])
            if r["source_grade"] == "C":
                r["grade_rule"] = "C등급: 단독 근거 금지, A/B 와 교차 확인 시 보조로만 사용"
            if "match_tags" in r:
                r["match_tags"] = [t for t in r["match_tags"].split(";") if t]
            out[key].append(r)
    return {"external_data": out}
