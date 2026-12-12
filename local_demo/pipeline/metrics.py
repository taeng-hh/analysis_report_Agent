"""[2단계 Tool] 지표 계산 + 판정 (knowledge/baseline.md 기준, LLM 사용 X).

src/agents/analyzer.py 의 compute_metrics 가 아직 TODO 라서, 데모용 구현을 여기 둔다.

장기 리포트 모드(report_mode=long, [BL-14]):
- 건수·금액(매출·결제 건수·환불): 기간 합계와 함께 '주 평균'을 병기 (기간이 길수록 합계가 비례해 커지므로)
- 사람 수(착용·결제 사용자): 기간 합계로 판정하지 않고 구간 값으로 판정 (같은 사람이 여러 주에 중복 집계되므로)
  급상승 = 첫 전체 구간 대비 마지막 전체 구간 +50% 이상 & 마지막 구간 100명 이상, 첫 구간 30 미만이면 표본 부족
- 추이 판정: 구간 값으로 상승 지속 / 하락 지속 / 상승 후 하락 / 하락 후 반등 / 보합·등락 분류.
  한 구간만 튀는 '일시 급등'은 따로 표시하고 그 구간을 뺀 나머지로 흐름을 판정 (이벤트 효과를 추세로 오해하지 않게)
"""
from datetime import date
from statistics import median

# [BL-14] 장기 모드 판정 기준 (⚠️ 예시값, 팀 확정 필요)
TREND_TOTAL_PCT = 10     # 첫 구간 대비 마지막 구간 ±10% 이상이면 '지속' 판정 후보
TREND_STEP_TOL_PCT = 3   # '지속' 판정: 구간 사이 반대 방향 변화가 이 % 이내일 때만
TREND_TURN_PCT = 10      # '상승 후 하락'·'하락 후 반등': 꼭짓점이 처음·끝보다 10% 이상 차이
SPIKE_RATIO = 1.5        # 한 구간이 나머지 구간 중앙값의 1.5배 이상이면 '일시 급등'
WEEK_AVG_METRICS = ("총매출(원)", "결제 건수(건)", "환불 건수(건)", "환불 금액(원)")  # 주 평균 병기 대상


# 사람 수가 1~4명이면 수집 단계(collectors._count)에서 '5명 미만'으로 가려져 들어온다 ([VC-05-3]).
# 가린 값으로는 증감률·비율을 계산하지 않는다 (비율에서 소수 인원이 역산되므로, [VC-05-5]).
MASKED_RATE = "산출 불가(5명 미만 포함)"
MASKED_VALUE = "비공개(5명 미만)"
MASKED_SORT = 4.5  # 인기 순위 정렬·평균용 대표값 (가린 값은 실제 1~4명 → 5명 이상인 값보다 아래로)
MASKED_LOW = 1     # 비인기(착용률 낮은 순) 정렬용 하한 — 착용자가 매우 적은 아이템이 비인기 목록에서 빠지지 않게

# 장기 리포트 '비교 없음' 모드: 비교 기간 데이터가 없으면 수집 단계가 비교 값을 None 으로 넘긴다 (0 이 아님).
# 비교 값·증감·비교 기준 판정은 아래 문자열로 표시하고, 판단은 기간 안 구간 추이(trend)로 한다 ([BL-14]).
NO_COMPARE = "비교 기간 데이터 없음"
NO_COMPARE_RATE = "비교 불가(비교 기간 데이터 없음)"


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def pct_change(cur, prev):
    if cur is None or prev is None or NO_COMPARE in (cur, prev):
        return NO_COMPARE_RATE
    if not (_num(cur) and _num(prev)):
        return MASKED_RATE
    if not prev:
        return "비교 불가(전 기간 0)"
    return round((cur - prev) / prev * 100, 1)


def _fmt_rate(rate) -> str:
    """증감률 → '+12.3%' (계산 불가 사유 문자열은 그대로)."""
    return rate if isinstance(rate, str) else f"{rate:+.1f}%"


def _at_least(v, n) -> bool:
    """사람 수 v 가 n 이상인지. 가린 값('5명 미만')은 기준 미달로 본다."""
    return _num(v) and v >= n


def _sort_val(v) -> float:
    return v if _num(v) else MASKED_SORT


def _cmp(v):
    """비교 기간 값 표시 — 비교 기간 데이터가 없으면(None) NO_COMPARE."""
    return NO_COMPARE if v is None else v


def _pp_diff(cur, prev):
    """비율 차이(%p) — 숫자, 또는 계산할 수 없는 사유 문자열."""
    if NO_COMPARE in (cur, prev):
        return NO_COMPARE_RATE
    return round(cur - prev, 1) if _num(cur) and _num(prev) else MASKED_RATE


def classify_trend(values: list, labels: list[str]) -> dict:
    """구간 값 목록 → 흐름 판정. 숫자가 아닌 값('5명 미만')은 빼고 판정한다."""
    pts = [(lab, v) for lab, v in zip(labels, values) if _num(v)]
    if len(pts) < 2:
        return {"흐름": "구간 부족 — 판정 불가"}
    spike = None
    if len(pts) >= 3:
        for i, (lab, v) in enumerate(pts):
            rest = [x for j, (_, x) in enumerate(pts) if j != i]
            if median(rest) > 0 and v >= SPIKE_RATIO * median(rest):
                spike = i
                break
    base = [p for i, p in enumerate(pts) if i != spike]  # 일시 급등 구간은 빼고 흐름 판정
    v = [x for _, x in base]
    result = {"흐름": _shape(v)}
    if spike is not None:
        result["일시 급등 구간"] = pts[spike][0]
    return result


def _shape(v: list) -> str:
    if len(v) < 2:
        return "구간 부족 — 판정 불가"
    first, last = v[0], v[-1]
    total = pct_change(last, first)
    steps = [pct_change(b, a) for a, b in zip(v, v[1:]) if a]
    steps = [s for s in steps if _num(s)]
    if _num(total) and total >= TREND_TOTAL_PCT and all(s >= -TREND_STEP_TOL_PCT for s in steps):
        return f"상승 지속 (첫 구간 대비 {total:+.1f}%)"
    if _num(total) and total <= -TREND_TOTAL_PCT and all(s <= TREND_STEP_TOL_PCT for s in steps):
        return f"하락 지속 (첫 구간 대비 {total:+.1f}%)"
    hi, lo = v.index(max(v)), v.index(min(v))
    k = 1 + TREND_TURN_PCT / 100
    if 0 < hi < len(v) - 1 and max(v) >= first * k and max(v) >= last * k:
        return "상승 후 하락"
    if 0 < lo < len(v) - 1 and min(v) * k <= first and min(v) * k <= last:
        return "하락 후 반등"
    return f"보합·등락 (첫 구간 대비 {total:+.1f}%)" if _num(total) else "보합·등락"


def _events_in(events: list[dict], period: str) -> list[str]:
    s, e = period.split(" ~ ")
    return [ev["event_name"] for ev in events if ev["start_date"] <= e and ev["end_date"] >= s]


def _long_trend(trend: dict, events: list[dict]) -> dict:
    """구간 표 + 코드 추이 판정. 일평균 매출은 전 구간(부분 구간 포함, 일평균이라 비교 가능),
    사람 수는 '전체' 구간만으로 판정한다."""
    rows = trend["구간"]
    labels = [r["구간"] for r in rows]
    full = [r for r in rows if r["구간 상태"] == "전체"]
    judged = {
        "일평균 매출": classify_trend([r["일평균 매출(원)"] for r in rows], labels),
        "활성 사용자 수": classify_trend([r["활성 사용자 수(명)"] for r in full], [r["구간"] for r in full]),
        "결제 사용자 수": classify_trend([r["결제 사용자 수(명)"] for r in full], [r["구간"] for r in full]),
    }
    for j in judged.values():
        if "일시 급등 구간" in j:
            period = next(r["기간"] for r in rows if r["구간"] == j["일시 급등 구간"])
            j["급등 구간 이벤트"] = _events_in(events, period) or ["없음 — 원인 확인 필요"]
    return {"단위": trend["단위"], "구간": rows,
            "추이 판정": judged,
            "판정 기준": "일시 급등 구간은 빼고 흐름 판정, 사람 수는 부분 구간 제외 (BL-14)"}


def _long_rising(items: list[dict], trend: dict) -> tuple[list, list]:
    """장기 모드 급상승: 첫 전체 구간 → 마지막 전체 구간 착용 사용자 수 (BL-14, BL-05-8 을 구간 값에 적용)."""
    rows = trend["구간"]
    full = [i for i, r in enumerate(rows) if r["구간 상태"] == "전체"]
    if len(full) < 2:
        return [], []
    a, b = full[0], full[-1]
    rising, near = [], []
    for r in items:
        first, last = r["wear_users_by_bucket"][a], r["wear_users_by_bucket"][b]
        if not _at_least(first, 30):
            continue                                                                    # BL-05-9 (구간 값)
        rate = pct_change(last, first)
        row = {"아이템": r["name"], f"{rows[a]['구간']}(명)": first, f"{rows[b]['구간']}(명)": last,
               "증감": _fmt_rate(rate)}
        if _num(rate) and rate >= 50 and _at_least(last, 100):
            rising.append(row)
        elif _num(rate) and rate >= 30:
            near.append(row)
    return rising, near


def _pay_metrics(b: dict) -> dict:
    revenue = b["gross_revenue"] - b["refund_amount"]                       # BL-03-1
    payers, active = b["paying_users"], b["active_users"]
    # 결제 사용자 수가 가려졌으면 ARPPU(1인당 매출)·전환율도 숨긴다 (소수 인원의 값이 드러나므로)
    arppu = (round(revenue / payers) if payers else 0) if _num(payers) else MASKED_VALUE
    conversion = ((round(payers / active * 100, 1) if active else 0) if _num(payers) and _num(active)
                  else MASKED_RATE)
    return {
        "총매출(원)": revenue,
        "결제 건수(건)": b["payment_count"],                                  # BL-03-2
        "결제 사용자 수(명)": payers,                                          # BL-03-3
        "ARPPU(원)": arppu,                                                   # BL-03-4
        "활성 사용자 수(명)": active,
        "결제 전환율(%)": conversion,                                          # BL-03-5
        "환불 건수(건)": b["refund_count"],
        "환불 금액(원)": b["refund_amount"],
    }


def _judge_revenue(rate) -> str:
    if isinstance(rate, str):
        return rate
    if rate >= 10:
        return "상승 — 원인 분석 필수 (BL-05-1)"
    if rate <= -10:
        return "하락 — 원인 분석 + 대응 제안 필수 (BL-05-2)"
    return "보합 (BL-05-3)"


def compute_metrics(state) -> dict:
    internal = state.get("internal_data", {})
    external = state.get("external_data", {})
    ps = internal["payment_summary"]
    cur = _pay_metrics(ps["this"])
    has_compare = ps["compare"] is not None  # False = 장기 리포트 '비교 없음' 모드
    prev = _pay_metrics(ps["compare"]) if has_compare else {k: NO_COMPARE for k in cur}

    mode = internal.get("report_mode", "weekly")
    p_start, p_end = (date.fromisoformat(d) for d in internal["period"].split(" ~ "))
    weeks = ((p_end - p_start).days + 1) / 7

    revenue_table = []
    for k in cur:
        row = {"지표": k, "이번 기간": cur[k], "비교 기간": prev[k]}
        if mode == "long" and k in WEEK_AVG_METRICS:                                    # BL-14 주 평균
            row["주 평균(이번)"] = round(cur[k] / weeks)
            row["주 평균(비교)"] = round(prev[k] / weeks) if _num(prev[k]) else prev[k]
        if k == "결제 전환율(%)":
            d = _pp_diff(cur[k], prev[k])
            row["증감"] = f"{d:+.1f}%p" if _num(d) else d
        else:
            row["증감"] = _fmt_rate(pct_change(cur[k], prev[k]))
            if k.endswith("(명)") and has_compare and not _at_least(prev[k], 30):
                row["비고"] = "표본 부족 (BL-05-9)"
        revenue_table.append(row)

    rev_rate = pct_change(cur["총매출(원)"], prev["총매출(원)"])
    conv_diff = _pp_diff(cur["결제 전환율(%)"], prev["결제 전환율(%)"])
    revenue_total = cur["총매출(원)"]
    product_share = {k: {"매출(원)": v, "비중(%)": round(v / revenue_total * 100, 1) if revenue_total else 0}
                     for k, v in ps["this"]["revenue_by_product_type"].items()}        # BL-03-7
    product_share_prev = ps["compare"]["revenue_by_product_type"] if has_compare else NO_COMPARE

    # 아이템
    items = internal["outfit_usage"]["items"]
    # 기본 지급(무료) 아이템은 모든 사용자가 보유해 순위를 독점하므로 인기 순위에서 제외하고 따로 표기
    basic = [{"아이템": r["name"], "착용 사용자 수(명)": r["wear_users_this"], "전주(명)": _cmp(r["wear_users_compare"])}
             for r in items if r["price"] == 0]
    ranked = sorted((r for r in items if r["price"] > 0),
                    key=lambda r: (_sort_val(r["wear_users_this"]), r["wear_count_this"]), reverse=True)
    top10 = [{"순위": i + 1, "아이템": r["name"], "카테고리": r["category"], "착용 사용자 수(명)": r["wear_users_this"],
              "전주 착용 사용자 수(명)": _cmp(r["wear_users_compare"]), "착용 횟수(회)": r["wear_count_this"]}
             for i, r in enumerate(ranked[:10])]                                        # BL-05-5
    top10_names = {r["아이템"] for r in top10}

    rising = []
    for r in items:
        rate = pct_change(r["wear_users_this"], r["wear_users_compare"])
        if not _at_least(r["wear_users_compare"], 30):
            continue                                                                    # BL-05-9
        if _num(rate) and rate >= 50 and _at_least(r["wear_users_this"], 100):
            rising.append({"아이템": r["name"], "착용 사용자 수(명)": r["wear_users_this"],
                           "전주(명)": r["wear_users_compare"], "증감": f"{rate:+.1f}%"})   # BL-05-8
    rising_names = {x["아이템"] for x in rising}
    rising_near = []
    for r in items:
        rate = pct_change(r["wear_users_this"], r["wear_users_compare"])
        if _at_least(r["wear_users_compare"], 30) and r["name"] not in rising_names and _num(rate) and rate >= 30:
            rising_near.append({"아이템": r["name"], "착용 사용자 수(명)": r["wear_users_this"],
                                "전주(명)": r["wear_users_compare"], "증감": f"{rate:+.1f}%"})
    trend = None
    if mode == "long" and internal.get("trend"):
        # 장기 모드: 사람 수는 기간 합계가 아니라 구간 값으로 급상승 판정 (BL-14)
        rising, rising_near = _long_rising(items, internal["trend"])
        trend = _long_trend(internal["trend"], internal["events"])

    start = p_start  # 리포트 기간 시작일
    eligible = [r for r in items if (start - date.fromisoformat(r["release_date"])).days >= 30 and r["price"] > 0
                and _at_least(r["owners"], 5)]
    scored = []  # (정렬값, 아이템, 표시할 착용률) — 착용 사용자 수가 가려졌으면 착용률은 숨기고 정렬만 대표값으로
    for r in eligible:
        w = r["wear_users_this"]
        rate = round(w / r["owners"] * 100, 1) if _num(w) else MASKED_RATE                # BL-04-3
        scored.append((rate if _num(w) else round(MASKED_LOW / r["owners"] * 100, 1), r, rate))
    scored.sort(key=lambda t: t[0])
    n_low = max(1, round(len(scored) * 0.1))
    unpopular = [{"아이템": r["name"], "보유 사용자 수(명)": r["owners"], "착용 사용자 수(명)": r["wear_users_this"],
                  "보유 대비 착용률(%)": rate} for _, r, rate in scored[:n_low]]          # BL-05-6

    new_items = [r for r in items if "new_item_7day_wear_users" in r]
    by_cat: dict[str, list] = {}
    for r in new_items:
        by_cat.setdefault(r["category"], []).append(r["new_item_7day_wear_users"])
    new_rows = []
    for r in new_items:
        peers = by_cat[r["category"]]
        avg = sum(_sort_val(v) for v in peers) / len(peers)
        mine = r["new_item_7day_wear_users"]
        verdict = ("비교 대상 없음(카테고리 내 신규 1개)" if len(peers) == 1
                   else "판정 불가(착용 5명 미만)" if not _num(mine)
                   else "성공 (BL-05-7)" if mine >= 1.5 * avg else "기준 미달")
        new_rows.append({"아이템": r["name"], "카테고리": r["category"], "출시일": r["release_date"],
                         "출시 후 착용 사용자 수(명)": r["new_item_7day_wear_users"],
                         "관측 일수": r["new_item_days_observed"], "판정": verdict})
    if trend:  # 장기 모드: 출시 시점(구간)별로 묶어 보여 줌
        for row in new_rows:
            row["출시 구간"] = next((b["구간"] for b in trend["구간"]
                                  if b["기간"].split(" ~ ")[0] <= row["출시일"] <= b["기간"].split(" ~ ")[1]),
                                 "기간 시작 전 출시")
        new_rows.sort(key=lambda r: r["출시일"])

    total = internal["outfit_usage"]["total_wear_count"]
    cat_share = {}
    for r in items:
        cat_share.setdefault(r["category"], [0, 0])
        cat_share[r["category"]][0] += r["wear_count_this"]
        cat_share[r["category"]][1] += r["wear_count_compare"] or 0
    category_share = {c: {"이번 기간(%)": round(v[0] / total["this"] * 100, 1) if total["this"] else 0,
                          "비교 기간(%)": (NO_COMPARE if total["compare"] is None
                                         else round(v[1] / total["compare"] * 100, 1) if total["compare"] else 0)}
                      for c, v in cat_share.items()}  # BL-04-4

    style = internal["outfit_usage"]["style_tag_wear_count"]
    sc = style["compare"]  # None = 비교 기간 데이터 없음
    style_share = sorted(
        ({"스타일 태그": t, "이번 기간 착용 횟수(회)": c, "비교 기간(회)": sc.get(t, 0) if sc is not None else NO_COMPARE,
          "증감": _fmt_rate(pct_change(c, sc.get(t, 0) if sc is not None else None))}
         for t, c in style["this"].items()), key=lambda r: r["이번 기간 착용 횟수(회)"], reverse=True)[:12]

    # 외부 ↔ 내부 교차분석 (BL-08)
    cross, matched_items = [], set()
    merged: dict[str, dict] = {}   # 같은 키워드의 여러 출처는 하나로 합침 (교차 확인)
    for t in external.get("fashion_trends", []):
        if t["keyword"] in merged:
            m = merged[t["keyword"]]
            m["source"] += " / " + t["source"]
            m["source_grade"] = min(m["source_grade"], t["source_grade"])
        else:
            merged[t["keyword"]] = dict(t)
    for t in merged.values():
        tags = set(t.get("match_tags", []))
        if not tags:
            cross.append({"트렌드": t["keyword"], "분류": "해석용 키워드(매칭 대상 아님)", "출처": t["source"],
                          "등급": t["source_grade"]})
            continue
        hits = [r for r in items if tags & set(r["tags"])]
        matched_items |= {r["name"] for r in hits}
        hit_names = [r["name"] for r in hits]
        if not hits:
            cls = "트렌드 공백 (BL-08-3) — 신규 아이템 기획 후보"
        elif top10_names & set(hit_names):
            cls = "트렌드 적중 (BL-08-1) — 노출 확대·세트 구성"
        else:
            cls = "트렌드 미반영 (BL-08-2) — 추천 노출·가격·썸네일 점검"
        cross.append({"트렌드": t["keyword"], "매칭 아이템": hit_names, "인기 TOP10 포함": sorted(top10_names & set(hit_names)),
                      "분류": cls, "출처": t["source"], "등급": t["source_grade"], "신선도": t["freshness"],
                      **({"등급 규칙": t["grade_rule"]} if "grade_rule" in t else {})})
    internal_only = [n for n in top10_names if n not in matched_items]                  # BL-08-4

    strip = ("source_url", "collected_date", "source_name")  # URL 은 리포트 부록에서 코드로 붙임
    ext_for_llm = {
        "fashion_trends": [{k: v for k, v in t.items() if k not in strip and v not in ("", [])}
                           for t in external.get("fashion_trends", [])],
        "popular_characters": [{k: v for k, v in c.items() if k not in strip and v not in ("", [])}
                               for c in external.get("popular_characters", [])],
        "excluded_for_no_source": external.get("excluded", []),
    }

    long_mode = {}
    if trend:
        long_mode = {
            "trend": trend,
            "long_report_rules": {
                "주 평균": "건수·금액은 revenue.table 의 '주 평균' 열로 비교 (기간 합계는 기간 길이에 비례)",
                "급상승": f"items.rising 은 {trend['구간'][0]['구간']} 등 첫 전체 구간 → 마지막 전체 구간 착용 사용자 수 기준",
                "표본 부족": "구간 값이 30 미만이면 증감 해석 금지 (BL-05-9 를 구간 값에 적용)",
                **({} if has_compare else {
                    "비교 없음": "비교 기간 데이터가 없어 기간 간 증감·비교 기준 판정(상승/하락)은 없음 — "
                               "trend(구간 추이·전환점·일시 급등)로 흐름을 판단하고, 그것을 다음 기간 운영 제안의 근거로 쓴다"}),
            },
        }
    return {
        "period": internal["period"],
        "compare_period": internal["compare_period"],   # None = 비교 없음 (장기 리포트)
        "compare_available": has_compare,
        "report_mode": mode,
        "compare_basis": internal.get("compare_basis", "직전 같은 길이 기간"),
        **long_mode,
        "revenue": {
            "table": revenue_table,
            "revenue_change_pct": rev_rate,
            "revenue_judgement": _judge_revenue(rev_rate),
            "conversion_change_pp": conv_diff,
            "conversion_judgement": (conv_diff if not _num(conv_diff)
                                     else "주목 (BL-05-4)" if abs(conv_diff) >= 1 else "변화 작음"),
            "decomposition": {"결제 사용자 수 증감": _fmt_rate(pct_change(cur['결제 사용자 수(명)'], prev['결제 사용자 수(명)'])),
                              "ARPPU 증감": _fmt_rate(pct_change(cur['ARPPU(원)'], prev['ARPPU(원)']))},
            "product_type_share_this": product_share,
            "product_type_revenue_compare": product_share_prev,
            "package_sales": ps["package_sales"],
            "top1_user_revenue_share_pct": ps["this"]["top1_user_revenue_share_pct"],
            "outlier": "이상치 아님 (상위 1인 비중 10% 미만, BL-06)" if ps["this"]["top1_user_revenue_share_pct"] < 10 else "이상치 — 포함/제외 값 병기 필요",
        },
        "items": {"top10_note": "기본 지급 아이템 제외 (유료·이벤트 아이템 기준)", "top10": top10,
                  "basic_items_reference": basic, "rising": rising, "rising_below_threshold(+30%~)": rising_near,
                  "unpopular": unpopular, "new_items": new_rows, "category_share": category_share,
                  "style_tag_share": style_share},
        "user_segments": internal["user_segments"],
        "events": internal["events"],
        "external": ext_for_llm,
        "cross_insights": {"by_trend": cross, "internal_only_popular (BL-08-4)": internal_only},
        # need_data 로 추가 수집한 데이터 (검증이 요청한 항목별). 없으면 빈 목록
        "supplementary_data": {"internal": internal.get("supplementary", []),
                               "external": external.get("supplementary", [])},
    }
