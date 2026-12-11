"""[2단계 Tool] 지표 계산 + 판정 (knowledge/baseline.md 기준, LLM 사용 X).

src/agents/analyzer.py 의 compute_metrics 가 아직 TODO 라서, 데모용 구현을 여기 둔다.
"""


def pct_change(cur, prev):
    if not prev:
        return "비교 불가(전 기간 0)"
    return round((cur - prev) / prev * 100, 1)


def _pay_metrics(b: dict) -> dict:
    revenue = b["gross_revenue"] - b["refund_amount"]                       # BL-03-1
    return {
        "총매출(원)": revenue,
        "결제 건수(건)": b["payment_count"],                                  # BL-03-2
        "결제 사용자 수(명)": b["paying_users"],                               # BL-03-3
        "ARPPU(원)": round(revenue / b["paying_users"]) if b["paying_users"] else 0,   # BL-03-4
        "활성 사용자 수(명)": b["active_users"],
        "결제 전환율(%)": round(b["paying_users"] / b["active_users"] * 100, 1) if b["active_users"] else 0,  # BL-03-5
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
    cur, prev = _pay_metrics(ps["this"]), _pay_metrics(ps["compare"])

    revenue_table = []
    for k in cur:
        row = {"지표": k, "이번 기간": cur[k], "비교 기간": prev[k]}
        if k == "결제 전환율(%)":
            row["증감"] = f"{cur[k] - prev[k]:+.1f}%p"
        else:
            r = pct_change(cur[k], prev[k])
            row["증감"] = r if isinstance(r, str) else f"{r:+.1f}%"
            if prev[k] < 30 and k.endswith("(명)"):
                row["비고"] = "표본 부족 (BL-05-9)"
        revenue_table.append(row)

    rev_rate = pct_change(cur["총매출(원)"], prev["총매출(원)"])
    conv_diff = round(cur["결제 전환율(%)"] - prev["결제 전환율(%)"], 1)
    revenue_total = cur["총매출(원)"]
    product_share = {k: {"매출(원)": v, "비중(%)": round(v / revenue_total * 100, 1) if revenue_total else 0}
                     for k, v in ps["this"]["revenue_by_product_type"].items()}        # BL-03-7
    product_share_prev = ps["compare"]["revenue_by_product_type"]

    # 아이템
    items = internal["outfit_usage"]["items"]
    # 기본 지급(무료) 아이템은 모든 사용자가 보유해 순위를 독점하므로 인기 순위에서 제외하고 따로 표기
    basic = [{"아이템": r["name"], "착용 사용자 수(명)": r["wear_users_this"], "전주(명)": r["wear_users_compare"]}
             for r in items if r["price"] == 0]
    ranked = sorted((r for r in items if r["price"] > 0),
                    key=lambda r: (r["wear_users_this"], r["wear_count_this"]), reverse=True)
    top10 = [{"순위": i + 1, "아이템": r["name"], "카테고리": r["category"], "착용 사용자 수(명)": r["wear_users_this"],
              "전주 착용 사용자 수(명)": r["wear_users_compare"], "착용 횟수(회)": r["wear_count_this"]}
             for i, r in enumerate(ranked[:10])]                                        # BL-05-5
    top10_names = {r["아이템"] for r in top10}

    rising = []
    for r in items:
        rate = pct_change(r["wear_users_this"], r["wear_users_compare"])
        if r["wear_users_compare"] < 30:
            continue                                                                    # BL-05-9
        if not isinstance(rate, str) and rate >= 50 and r["wear_users_this"] >= 100:
            rising.append({"아이템": r["name"], "착용 사용자 수(명)": r["wear_users_this"],
                           "전주(명)": r["wear_users_compare"], "증감": f"{rate:+.1f}%"})   # BL-05-8
    rising_near = [{"아이템": r["name"], "착용 사용자 수(명)": r["wear_users_this"], "전주(명)": r["wear_users_compare"],
                    "증감": f"{pct_change(r['wear_users_this'], r['wear_users_compare']):+.1f}%"}
                   for r in items if r["wear_users_compare"] >= 30 and r["name"] not in {x["아이템"] for x in rising}
                   and isinstance(pct_change(r["wear_users_this"], r["wear_users_compare"]), float)
                   and pct_change(r["wear_users_this"], r["wear_users_compare"]) >= 30]

    from datetime import date
    start = date.fromisoformat(internal["period"].split(" ~ ")[0])  # 리포트 기간 시작일
    eligible = [r for r in items if (start - date.fromisoformat(r["release_date"])).days >= 30 and r["price"] > 0 and r["owners"] >= 5]
    for r in eligible:
        r["_rate"] = round(r["wear_users_this"] / r["owners"] * 100, 1) if r["owners"] else 0.0  # BL-04-3
    eligible.sort(key=lambda r: r["_rate"])
    n_low = max(1, round(len(eligible) * 0.1))
    unpopular = [{"아이템": r["name"], "보유 사용자 수(명)": r["owners"], "착용 사용자 수(명)": r["wear_users_this"],
                  "보유 대비 착용률(%)": r["_rate"]} for r in eligible[:n_low]]          # BL-05-6

    new_items = [r for r in items if "new_item_7day_wear_users" in r]
    by_cat: dict[str, list] = {}
    for r in new_items:
        by_cat.setdefault(r["category"], []).append(r["new_item_7day_wear_users"])
    new_rows = []
    for r in new_items:
        peers = by_cat[r["category"]]
        avg = sum(peers) / len(peers)
        verdict = ("성공 (BL-05-7)" if len(peers) > 1 and r["new_item_7day_wear_users"] >= 1.5 * avg
                   else "비교 대상 없음(카테고리 내 신규 1개)" if len(peers) == 1 else "기준 미달")
        new_rows.append({"아이템": r["name"], "카테고리": r["category"], "출시일": r["release_date"],
                         "출시 후 착용 사용자 수(명)": r["new_item_7day_wear_users"],
                         "관측 일수": r["new_item_days_observed"], "판정": verdict})

    total = internal["outfit_usage"]["total_wear_count"]
    cat_share = {}
    for r in items:
        cat_share.setdefault(r["category"], [0, 0])
        cat_share[r["category"]][0] += r["wear_count_this"]
        cat_share[r["category"]][1] += r["wear_count_compare"]
    category_share = {c: {"이번 기간(%)": round(v[0] / total["this"] * 100, 1),
                          "비교 기간(%)": round(v[1] / total["compare"] * 100, 1)} for c, v in cat_share.items()}  # BL-04-4

    style = internal["outfit_usage"]["style_tag_wear_count"]
    style_share = sorted(
        ({"스타일 태그": t, "이번 기간 착용 횟수(회)": c, "비교 기간(회)": style["compare"].get(t, 0),
          "증감": (lambda x: x if isinstance(x, str) else f"{x:+.1f}%")(pct_change(c, style["compare"].get(t, 0)))}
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

    return {
        "period": internal["period"],
        "compare_period": internal["compare_period"],
        "revenue": {
            "table": revenue_table,
            "revenue_change_pct": rev_rate,
            "revenue_judgement": _judge_revenue(rev_rate),
            "conversion_change_pp": conv_diff,
            "conversion_judgement": "주목 (BL-05-4)" if abs(conv_diff) >= 1 else "변화 작음",
            "decomposition": {"결제 사용자 수 증감": f"{pct_change(cur['결제 사용자 수(명)'], prev['결제 사용자 수(명)']):+.1f}%",
                              "ARPPU 증감": f"{pct_change(cur['ARPPU(원)'], prev['ARPPU(원)']):+.1f}%"},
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
