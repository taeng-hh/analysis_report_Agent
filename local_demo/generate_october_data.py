"""가상 샘플 데이터 기간 확장: 10월(10/01~10/31).

실행: .venv\\Scripts\\python.exe local_demo\\generate_october_data.py
      (generate_internal_data.py → generate_extension_data.py 다음에 실행)

⚠️ 전부 가상 데이터입니다. 실제 사용자·실제 매체·실제 캐릭터와 무관합니다.

- 기존 행(11/01~12/11 활동, 과거 구매 이력)은 그대로 두고 10월 활동 행만 덧붙인다 (seed 고정 → 매번 같은 결과).
- 규모는 11월과 같은 수준: 기존 사용자 1,500여 명이 같은 성향·결제 수준·접속 빈도로 10월에도 활동한다.
  · 접속 확률은 11월 초보다 약간 낮게 (10/01 0.80배 → 10/31 0.86배, 11월 0.86→0.96 과 이어지는 완만한 성장)
  · 결제는 11월과 같은 배율 (10월에도 과거 구매 이력이 이미 있어 접속 중 결제는 적게 더함)
- 일관성 규칙:
  · 가입일 전·마지막 접속일(users.csv) 뒤로는 접속을 만들지 않고, 마지막 접속일이 10월이면 그날 접속은 그 시각으로 맞춤
  · 10월 과거 구매 이력에는 접속 기록이 없어 → 그날 접속을 하나 만들어 결제자=접속자 일관성 유지
  · 착용은 그날까지 보유한 아이템만, 그날까지 만든 캐릭터에만
  · 10월에 산 아이템을 11월 이후에 또 사는 일이 없도록, 이미 보유(나중 획득 포함)한 아이템은 사지 않음
- 외부 데이터는 10월 게시 트렌드 10행 + 인기 캐릭터 5행을 가상 출처(example.com)로 추가한다.
- user_summary.csv·events.csv 는 바꾸지 않는다.
"""
import csv
import random
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_extension_data import NOTE, d_of, days, read, write  # noqa: E402
from generate_internal_data import DECO_PASS, ITEM, METHODS, PAID, PERSONAS, SLOT, TIERS  # noqa: E402

SEED = 20261012
DATA = Path(__file__).resolve().parent / "data"
IN, EX = DATA / "internal", DATA / "external"
BASE = (date(2026, 11, 23), date(2026, 12, 6))  # 접속 빈도를 추정하는 원래 데이터 기간
OCT = (date(2026, 10, 1), date(2026, 10, 31))
OCT_PAY_FACTOR = 0.35         # 11월과 같은 배율
OCT_ACTIVITY = (0.80, 0.86)   # 10/01 → 10/31 접속 확률 배율

rng = random.Random(SEED)


def rand_dt(d: date) -> datetime:
    hour = rng.choices(range(24), weights=[1, 1, 0.5, 0.3, 0.2, 0.3, 0.6, 1.2, 1.6, 1.5, 1.4, 1.6, 2.2, 2.0,
                                           1.8, 1.9, 2.2, 2.6, 3.0, 3.6, 4.2, 4.6, 4.0, 2.4])[0]
    return datetime(d.year, d.month, d.day, hour, rng.randrange(60), rng.randrange(60))


def same_day(start: datetime, minutes: int) -> str:
    t = start + timedelta(minutes=minutes)
    return min(t, datetime(start.year, start.month, start.day, 23, 59, 59)).isoformat(sep=" ")


def item_weight(item_id: str, persona: str, d: date) -> float:
    it = ITEM[item_id]
    w = it["pop"] * (1 + 2.5 * len(set(it["tags"]) & PERSONAS[persona][1]))
    if 0 <= (d - it["release"]).days < 10:  # 신상 효과
        w *= 1.4
    return w


def main():
    users = read(IN / "users.csv")
    sessions = read(IN / "sessions.csv")
    payments = read(IN / "payments.csv")
    logs = read(IN / "outfit_logs.csv")
    inventory = read(IN / "inventory.csv")
    characters = read(IN / "characters.csv")
    if any(s["login_at"][:7] == "2026-10" for s in sessions):
        sys.exit("이미 10월 접속 기록이 있습니다. 다시 만들려면 generate_internal_data.py → "
                 "generate_extension_data.py 를 먼저 실행하세요.")
    if min(s["login_at"] for s in sessions)[:10] != "2026-11-01":
        sys.exit("11월 확장 데이터가 없습니다. generate_extension_data.py 를 먼저 실행하세요.")

    # ── 기존 데이터에서 사용자 특성 추정 (generate_extension_data.py 와 같은 방식) ──
    sess_by_user = defaultdict(set)
    for s in sessions:
        d = d_of(s["login_at"])
        if BASE[0] <= d <= BASE[1]:
            sess_by_user[s["user_id"]].add(d)
    wear_tags = defaultdict(Counter)
    for lg in logs:
        wear_tags[lg["user_id"]].update(ITEM[lg["item_id"]]["tags"])
    spend = Counter()
    for p in payments:
        if p["status"] == "완료":
            spend[p["user_id"]] += int(p["amount_krw"])
    owned = defaultdict(dict)  # user → item → 처음 획득일 (11월 이후 획득 포함 → 10월에 중복 구매 방지)
    for r in inventory:
        prev = owned[r["user_id"]].get(r["item_id"])
        if prev is None or d_of(r["acquired_date"]) < prev:
            owned[r["user_id"]][r["item_id"]] = d_of(r["acquired_date"])
    chars = defaultdict(list)  # user → [(character_id, 생성일)]
    for c in characters:
        chars[c["user_id"]].append((c["character_id"], d_of(c["created_date"])))

    payers = sorted((u for u in spend if spend[u] > 0), key=lambda u: -spend[u])
    n_all = len(users)
    tier_of = {u["user_id"]: "비결제" for u in users}
    hi, mid = round(n_all * TIERS[3][1]), round(n_all * TIERS[2][1])
    for k, u in enumerate(payers):
        tier_of[u] = "고액" if k < hi else "중간" if k < hi + mid else "소액"
    pay_rate = {t[0]: t[2] for t in TIERS}

    def persona_of(uid: str) -> str:
        tags = wear_tags[uid]
        if not tags:
            return rng.choices(list(PERSONAS), weights=[p[0] for p in PERSONAS.values()])[0]
        return max(PERSONAS, key=lambda p: sum(tags[t] for t in PERSONAS[p][1]) / (1 + len(PERSONAS[p][1]) ** 0.5))

    def daily_p(u: dict, last: date) -> float:
        got = sorted(sess_by_user[u["user_id"]])
        start = max(BASE[0], d_of(u["first_play_date"]))
        span = (min(last, BASE[1]) - start).days + 1
        if got and span > 1:
            p = (len(got) - 1) / (span - 1)
        else:
            p = 0.35 if last >= date(2026, 10, 7) else 0.3
            if tier_of[u["user_id"]] in ("중간", "고액"):
                p += 0.25
        return min(0.92, max(0.12, p))

    seq = {"P": max(int(p["payment_id"][1:]) for p in payments),
           "W": max(int(lg["log_id"][1:]) for lg in logs)}
    new_rows = {"sessions": [], "payments": [], "logs": [], "inventory": []}

    def next_id(kind: str) -> str:
        seq[kind] += 1
        return f"{kind}{seq[kind]:07d}" if kind == "P" else f"{kind}{seq[kind]:08d}"

    def play_day(u: dict, persona: str, d: date, start: datetime):
        """하루 접속 1회 + 결제 + 착용 기록 생성."""
        uid, store = u["user_id"], METHODS[u["os"]]
        dur = max(2, int(rng.gauss(18, 9)))
        new_rows["sessions"].append({"user_id": uid, "login_at": start.isoformat(sep=" "), "duration_min": dur})
        mine = owned[uid]
        if rng.random() < pay_rate[tier_of[uid]] * OCT_PAY_FACTOR:
            pay = {"user_id": uid, "status": "완료", "store": store}
            if rng.random() < 0.42:  # 꾸미기 패스 (11월 확장분과 같은 비중)
                new_rows["payments"].append(pay | {"payment_id": next_id("P"), "product_type": "pass",
                                                   "product_id": DECO_PASS[0], "item_id": "",
                                                   "amount_krw": DECO_PASS[2], "paid_at": same_day(start, 2)})
            else:
                for _ in range(1 if tier_of[uid] != "고액" else rng.randint(1, 3)):
                    cands = [i for i in PAID if ITEM[i]["release"] <= d and i not in mine]
                    if not cands:
                        break
                    item_id = rng.choices(cands, weights=[item_weight(i, persona, d) for i in cands])[0]
                    mine[item_id] = d
                    new_rows["inventory"].append({"user_id": uid, "item_id": item_id, "acquired_date": d.isoformat(),
                                                  "acquire_type": "구매"})
                    new_rows["payments"].append(pay | {
                        "payment_id": next_id("P"), "product_type": "item", "product_id": item_id,
                        "item_id": item_id, "amount_krw": ITEM[item_id]["price"],
                        "paid_at": same_day(start, rng.randint(1, dur))})
        my_chars = [cid for cid, created in chars[uid] if created <= d]
        avail = [i for i, a in mine.items() if a <= d]
        if rng.random() < 0.7 and my_chars and avail:
            for _ in range(rng.randint(1, 4)):
                item_id = rng.choices(avail, weights=[item_weight(i, persona, d) for i in avail])[0]
                new_rows["logs"].append({"log_id": next_id("W"), "user_id": uid, "character_id": rng.choice(my_chars),
                                         "item_id": item_id, "slot": SLOT[ITEM[item_id]["category"]],
                                         "worn_at": same_day(start, rng.randint(0, dur))})

    # 10월 과거 구매 이력에는 접속 기록이 없어 → 그날 접속을 하나 만들어 결제자=접속자 일관성 유지
    hist_pay_days = defaultdict(dict)
    for p in payments:
        pd_ = d_of(p["paid_at"])
        if OCT[0] <= pd_ <= OCT[1]:
            t = datetime.fromisoformat(p["paid_at"]) - timedelta(minutes=rng.randint(1, 15))
            hist_pay_days[p["user_id"]].setdefault(pd_, t)

    span = (OCT[1] - OCT[0]).days
    for u in users:
        uid = u["user_id"]
        signup, last_dt = d_of(u["first_play_date"]), datetime.fromisoformat(u["last_login_at"])
        last = last_dt.date()
        persona, p = persona_of(uid), daily_p(u, last)
        for d in days(max(OCT[0], signup), min(OCT[1], last)):
            ramp = OCT_ACTIVITY[0] + (OCT_ACTIVITY[1] - OCT_ACTIVITY[0]) * (d - OCT[0]).days / span
            if d == last:  # 마지막 접속일 → users.csv 의 그 시각으로
                play_day(u, persona, d, last_dt)
            elif d in hist_pay_days[uid] or rng.random() < p * ramp:
                play_day(u, persona, d, hist_pay_days[uid].get(d) or rand_dt(d))

    for p in new_rows["payments"]:  # 환불 약 2%
        if rng.random() < 0.02:
            p["status"] = "환불"

    def save(name, rows, sort_key=None):
        fields = list(read(IN / name)[0].keys())
        if sort_key:
            rows = sorted(rows, key=lambda r: r[sort_key])
        write(IN / name, rows, fields, bom=True)

    save("inventory.csv", inventory + new_rows["inventory"])
    save("sessions.csv", sessions + new_rows["sessions"], "login_at")
    save("payments.csv", payments + new_rows["payments"], "paid_at")
    save("outfit_logs.csv", logs + new_rows["logs"])

    add_external()

    print(f"[10/01~10/31] 접속 {len(new_rows['sessions']):,} / 결제 추가 {len(new_rows['payments']):,} / "
          f"착용 {len(new_rows['logs']):,} / 보유 추가 {len(new_rows['inventory']):,}")


# ── 외부 데이터 (가상 출처) ─────────────────────────────────────────────────────
TRENDS = [  # (게시일, 유형, 키워드, 설명, 매칭 태그, 지표, 값, 지역, 출처, 출처 유형, 등급, 비고)
    ("2026-10-02", "컬러", "포레스트 그린 부상", "가을 포인트 컬러로 포레스트 그린 니트·조끼가 떠오른다는 분석",
     "그린;니트", "검색량 증감률(전월 대비)", "+41%", "국내", "트렌드랩(가상 리서치)", "리서치 기관 조사", "A", ""),
    ("2026-10-05", "스타일", "레오파드 프린트 복귀", "레오파드 코트·미니백이 가을 시즌 첫 화제 아이템으로 소개됨",
     "애니멀프린트", "코디 게시물 언급량 증감률(전월 대비)", "+23%", "국내", "패션데일리K(가상 매체)", "언론 기사", "B", ""),
    ("2026-10-08", "꾸미기", "진주 브로치 포인트", "니트·블레이저에 진주 브로치를 다는 클래식 코디가 늘었다는 기사",
     "브로치;진주;클래식", "", "", "국내", "스타일노트(가상 매체)", "언론 기사", "B", ""),
    ("2026-10-12", "스타일", "체크 시즌 시작", "글렌·타탄 체크 블레이저·스커트가 가을 대표 패턴으로 다시 언급",
     "체크;클래식", "검색량 증감률(전월 대비)", "+19%", "국내", "트렌드랩(가상 리서치)", "리서치 기관 조사", "A", ""),
    ("2026-10-15", "스타일", "고프코어 가을 아우터", "바람막이·카고 팬츠 조합의 아웃도어 감성 코디가 꾸준함",
     "고프코어;스트릿", "", "", "국내", "틴트렌드(가상 매체)", "언론 기사", "B", ""),
    ("2026-10-19", "소재", "시어링·무스탕", "본격 추위 전 시어링 무스탕이 '따뜻한 텍스처' 아이템으로 소개됨",
     "시어링;텍스처", "", "", "국내", "스타일노트(가상 매체)", "언론 기사", "B", ""),
    ("2026-10-22", "꾸미기", "백꾸 확산", "가방에 곰돌이 참·키링을 여러 개 다는 백꾸가 10대 사이에서 확산 중",
     "백꾸;키링;캐릭터굿즈", "코디 게시물 언급량 증감률(전월 대비)", "+35%", "국내", "틴트렌드(가상 매체)", "언론 기사", "B", ""),
    ("2026-10-26", "스타일", "할로윈 코스튬", "할로윈 주간 코스튬 코디 게시물이 늘었다는 개인 관찰",
     "", "", "", "국내", "옷장일기(가상 개인 블로그)", "블로그", "C", "C등급 — 단독 근거 금지 · 매칭 아이템 없음"),
    ("2026-10-28", "소재", "니트 첫 등장", "기온이 내려가며 니트 비니·니트 조끼 착용 게시물이 늘기 시작",
     "니트", "", "", "국내", "", "", "", "출처 확인 못 함 — 수집 단계에서 제외 대상"),
    ("2026-10-30", "분위기", "환절기 레이어링", "얇은 옷을 겹쳐 입는 환절기 코디 (해석용 키워드)",
     "", "", "", "국내", "스타일노트(가상 매체)", "언론 기사", "B", "해석용 키워드 — 아이템 매칭 대상 아님"),
]
CHARACTERS = [  # (게시일, 이름, IP 보유사, 순위, 지표, 값, 조사명, 대상, 출처, 출처 유형, 등급, 비고)
    ("2026-10-06", "구름토끼(가상)", "가상스튜디오B", "1", "10대 선호 캐릭터 순위", "", "10월 캐릭터 선호 조사(가상)",
     "국내 10대", "캐릭터인사이트(가상 조사기관)", "리서치 기관 조사", "A", ""),
    ("2026-10-06", "몽글곰(가상)", "가상스튜디오A", "2", "10대 선호 캐릭터 순위", "", "10월 캐릭터 선호 조사(가상)",
     "국내 10대", "캐릭터인사이트(가상 조사기관)", "리서치 기관 조사", "A", ""),
    ("2026-10-14", "수달동동(가상)", "", "", "SNS 언급량 증감률(전월 대비)", "+22%", "", "",
     "트렌드랩(가상 리서치)", "리서치 기관 조사", "A", "IP 보유사 확인 필요"),
    ("2026-10-21", "호박고양이(가상)", "가상스튜디오E", "", "할로윈 시즌 캐릭터 화제", "", "", "",
     "패션데일리K(가상 매체)", "언론 기사", "B", "시즌 한정 화제 — 지속성 확인 필요"),
    ("2026-10-29", "별빛여우(가상)", "", "", "커뮤니티 인기 투표", "26.7%", "별빛여우 인기 투표(가상)", "응답 162명",
     "가상 커뮤니티 설문", "웹 설문", "C", "표본 162명 — 단독 근거 금지"),
]


def add_external():
    trends = read(EX / "fashion_trends.csv")
    chars = read(EX / "popular_characters.csv")
    t0 = max(int(r["trend_id"][2:]) for r in trends)
    c0 = max(int(r["char_id"][2:]) for r in chars)
    for k, (pub, typ, kw, desc, tags, mname, mval, region, src, stype, grade, note) in enumerate(TRENDS, t0 + 1):
        trends.append({"trend_id": f"FT{k:02d}", "trend_type": typ, "keyword": kw, "description": desc,
                       "match_tags": tags, "metric_name": mname, "metric_value": mval, "region": region,
                       "source_name": src, "source_type": stype, "source_grade": grade,
                       "source_url": f"https://example.com/trend/ft{k:02d}" if src else "",
                       "published_date": pub, "collected_date": (d_of(pub) + timedelta(days=2)).isoformat(),
                       "note": f"{NOTE}. {note}" if note else NOTE})
    for k, (pub, name, owner, rank, mname, mval, survey, target, src, stype, grade, note) in enumerate(CHARACTERS, c0 + 1):
        chars.append({"char_id": f"PC{k:02d}", "character_name": name, "ip_owner": owner, "rank": rank,
                      "metric_name": mname, "metric_value": mval, "survey_name": survey, "survey_target": target,
                      "region": "국내", "source_name": src, "source_type": stype, "source_grade": grade,
                      "source_url": f"https://example.com/character/pc{k:02d}", "published_date": pub,
                      "collected_date": (d_of(pub) + timedelta(days=2)).isoformat(),
                      "license_note": "가상 캐릭터 — 라이선스 대상 아님",
                      "note": f"{NOTE}. {note}" if note else NOTE})
    write(EX / "fashion_trends.csv", trends, list(trends[0].keys()), bom=False)
    write(EX / "popular_characters.csv", chars, list(chars[0].keys()), bom=False)
    print(f"외부: 트렌드 {len(TRENDS)}행 (FT{t0 + 1}~FT{t0 + len(TRENDS)}), "
          f"캐릭터 {len(CHARACTERS)}행 (PC{c0 + 1:02d}~PC{c0 + len(CHARACTERS):02d})")


if __name__ == "__main__":
    main()
