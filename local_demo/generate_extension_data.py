"""가상 샘플 데이터 기간 확장: 11월(11/01~11/22) + 12월 현재까지(12/07~12/11).

실행: .venv\\Scripts\\python.exe local_demo\\generate_extension_data.py
      (generate_internal_data.py 로 기본 데이터를 다시 만들었다면 그 다음에 실행)

⚠️ 전부 가상 데이터입니다. 실제 사용자·실제 매체·실제 캐릭터와 무관합니다.

- 기존 기간(11/23~12/06) 행은 그대로 두고, 앞뒤 기간 행만 덧붙인다 (seed 고정 → 매번 같은 결과).
- 기존 사용자 1,500명이 같은 성향·결제 수준으로 앞뒤 기간에도 활동하도록 만든다.
  · 성향 = 기존 착용 로그의 스타일 태그로 추정, 결제 수준 = 기존 결제 금액 순위로 추정
  · 접속 확률 = 기존 기간 접속 빈도로 추정 (11월은 지금보다 약간 낮게 → 완만한 성장)
  · 마지막 접속일(users.csv)과 모순되지 않게: 그 날짜 뒤로는 접속을 만들지 않고, 그날 접속은 그 시각으로 맞춤
- 12/07~12/11 에는 신규 가입자를 하루 4~7명 추가하고, 접속한 사용자의 last_login_at 을 갱신한다.
- 외부 데이터(트렌드·인기 캐릭터)는 기간별로 트렌드 10행 + 캐릭터 5행을 가상 출처(example.com)로 추가한다.
- user_summary.csv(사람 확인용 뷰, 12/06 기준)는 바꾸지 않는다.
- 11월 출석 이벤트(EV2611) 보상 지급 기록은 만들지 않는다 (기존 기간 데이터에도 없어서, 넣으면 12월 착용 추이가 끊김).
"""
import csv
import random
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_internal_data import (AGE_BANDS, CHAR_NAMES, DECO_PASS, ITEM, METHODS, NICK_A, NICK_B,  # noqa: E402
                                    OS_LIST, PAID, PERSONAS, REGIONS, SLOT, TIERS, TREND_BOOST,
                                    WINTER_PACKAGE)

SEED = 20261211
DATA = Path(__file__).resolve().parent / "data"
IN, EX = DATA / "internal", DATA / "external"
EXISTING = (date(2026, 11, 23), date(2026, 12, 6))  # 기존 데이터 기간 (건드리지 않음)
NOV = (date(2026, 11, 1), date(2026, 11, 22))
DEC = (date(2026, 12, 7), date(2026, 12, 11))
PACKAGE_END = date(2026, 12, 14)
NOV_PAY_FACTOR = 0.35   # 11월엔 과거 구매 이력(기존 데이터)이 이미 하루 10여 건 있어 접속 중 결제는 적게 더함
DEC_PAY_FACTOR = 1.35   # 12월 시즌 효과 (기존 리포트 기간과 같은 배율)
NOV_ACTIVITY = (0.86, 0.96)  # 11/01 → 11/22 접속 확률 배율 (완만한 성장)

rng = random.Random(SEED)


def read(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write(path: Path, rows: list[dict], fields: list[str], bom: bool) -> None:
    with open(path, "w", encoding="utf-8-sig" if bom else "utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def d_of(s: str) -> date:
    return date.fromisoformat(s[:10])


def days(a: date, b: date):
    while a <= b:
        yield a
        a += timedelta(days=1)


def rand_dt(d: date) -> datetime:
    hour = rng.choices(range(24), weights=[1, 1, 0.5, 0.3, 0.2, 0.3, 0.6, 1.2, 1.6, 1.5, 1.4, 1.6, 2.2, 2.0,
                                           1.8, 1.9, 2.2, 2.6, 3.0, 3.6, 4.2, 4.6, 4.0, 2.4])[0]
    return datetime(d.year, d.month, d.day, hour, rng.randrange(60), rng.randrange(60))


def same_day(start: datetime, minutes: int) -> str:
    """세션이 자정을 넘겨도 결제·착용 시각은 접속한 날 안으로 (기존 기간 데이터에 섞이지 않게)."""
    t = start + timedelta(minutes=minutes)
    return min(t, datetime(start.year, start.month, start.day, 23, 59, 59)).isoformat(sep=" ")


def item_weight(item_id: str, persona: str, d: date) -> float:
    it = ITEM[item_id]
    w = it["pop"] * (1 + 2.5 * len(set(it["tags"]) & PERSONAS[persona][1]))
    if d >= date(2026, 11, 30):
        for tag, boost in TREND_BOOST.items():
            if tag in it["tags"]:
                w *= boost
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
    outfits = read(IN / "current_outfits.csv")
    first_day = min(s["login_at"] for s in sessions)[:10]
    last_day = max(s["login_at"] for s in sessions)[:10]
    if first_day < EXISTING[0].isoformat() or last_day > EXISTING[1].isoformat():
        sys.exit(f"이미 확장된 데이터입니다 (접속 기록 {first_day} ~ {last_day}). "
                 "다시 만들려면 generate_internal_data.py 를 먼저 실행하세요.")

    # ── 기존 데이터에서 사용자 특성 추정 ────────────────────────────────────────
    sess_by_user = defaultdict(set)
    for s in sessions:
        sess_by_user[s["user_id"]].add(d_of(s["login_at"]))
    wear_tags = defaultdict(Counter)
    for lg in logs:
        wear_tags[lg["user_id"]].update(ITEM[lg["item_id"]]["tags"])
    spend = Counter()
    for p in payments:
        if p["status"] == "완료":
            spend[p["user_id"]] += int(p["amount_krw"])
    owned = defaultdict(dict)  # user → item → 획득일
    for r in inventory:
        prev = owned[r["user_id"]].get(r["item_id"])
        if prev is None or d_of(r["acquired_date"]) < prev:
            owned[r["user_id"]][r["item_id"]] = d_of(r["acquired_date"])
    chars = defaultdict(list)
    for c in characters:
        chars[c["user_id"]].append(c["character_id"])

    payers = sorted((u for u in spend if spend[u] > 0), key=lambda u: -spend[u])
    n_all = len(users)
    tier_of = {u: "비결제" for u in (x["user_id"] for x in users)}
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
        got = sorted(set(sess_by_user[u["user_id"]]))
        start = max(EXISTING[0], d_of(u["first_play_date"]))
        span = (min(last, EXISTING[1]) - start).days + 1
        if got and span > 1:
            p = (len(got) - 1) / (span - 1)
        else:
            p = 0.35 if last >= date(2026, 11, 7) else 0.3
            if tier_of[u["user_id"]] in ("중간", "고액"):
                p += 0.25
        return min(0.92, max(0.12, p))

    seq = {"P": max(int(p["payment_id"][1:]) for p in payments),
           "W": max(int(lg["log_id"][1:]) for lg in logs)}
    new_rows = {"sessions": [], "payments": [], "logs": [], "inventory": []}

    def next_id(kind: str) -> str:
        seq[kind] += 1
        return f"{kind}{seq[kind]:07d}" if kind == "P" else f"{kind}{seq[kind]:08d}"

    def play_day(u: dict, persona: str, d: date, start: datetime, pay_factor: float):
        """하루 접속 1회 + 결제 + 착용 기록 생성."""
        uid, store = u["user_id"], METHODS[u["os"]]
        dur = max(2, int(rng.gauss(18, 9)))
        new_rows["sessions"].append({"user_id": uid, "login_at": start.isoformat(sep=" "), "duration_min": dur})
        mine = owned[uid]
        if rng.random() < pay_rate[tier_of[uid]] * pay_factor:
            r = rng.random()
            pay = {"user_id": uid, "status": "완료", "store": store}
            if d >= date(2026, 12, 1) and d <= PACKAGE_END and r < 0.30 and "I019" not in mine:
                pid, _, price, inc = WINTER_PACKAGE
                new_rows["payments"].append(pay | {"payment_id": next_id("P"), "product_type": "package",
                                                   "product_id": pid, "item_id": "", "amount_krw": price,
                                                   "paid_at": same_day(start, 3)})
                for i in inc:
                    if i not in mine:
                        mine[i] = d
                        new_rows["inventory"].append({"user_id": uid, "item_id": i, "acquired_date": d.isoformat(),
                                                      "acquire_type": "패키지"})
            elif r < 0.42:
                new_rows["payments"].append(pay | {"payment_id": next_id("P"), "product_type": "pass",
                                                   "product_id": DECO_PASS[0], "item_id": "",
                                                   "amount_krw": DECO_PASS[2],
                                                   "paid_at": same_day(start, 2)})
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
        if rng.random() < 0.7 and chars[uid]:
            avail = [i for i, a in mine.items() if a <= d]
            for _ in range(rng.randint(1, 4)):
                item_id = rng.choices(avail, weights=[item_weight(i, persona, d) for i in avail])[0]
                new_rows["logs"].append({"log_id": next_id("W"), "user_id": uid, "character_id": rng.choice(chars[uid]),
                                         "item_id": item_id, "slot": SLOT[ITEM[item_id]["category"]],
                                         "worn_at": same_day(start, rng.randint(0, dur))})

    # 11월 과거 구매 이력(기존 데이터)에는 접속 기록이 없어 → 그날 접속을 하나 만들어 결제자=접속자 일관성 유지
    hist_pay_days = defaultdict(dict)
    for p in payments:
        pd_ = d_of(p["paid_at"])
        if NOV[0] <= pd_ <= NOV[1]:
            t = datetime.fromisoformat(p["paid_at"]) - timedelta(minutes=rng.randint(1, 15))
            hist_pay_days[p["user_id"]].setdefault(pd_, t)

    # ── 기존 사용자 활동 ───────────────────────────────────────────────────────
    last_login_new = {}
    for u in users:
        uid = u["user_id"]
        signup, last_dt = d_of(u["first_play_date"]), datetime.fromisoformat(u["last_login_at"])
        last = last_dt.date()
        persona, p = persona_of(uid), daily_p(u, last)
        # 11/01 ~ 11/22
        for d in days(max(NOV[0], signup), min(NOV[1], last)):
            ramp = NOV_ACTIVITY[0] + (NOV_ACTIVITY[1] - NOV_ACTIVITY[0]) * (d - NOV[0]).days / (NOV[1] - NOV[0]).days
            if d == last:  # 마지막 접속일 → users.csv 의 그 시각으로
                play_day(u, persona, d, last_dt, NOV_PAY_FACTOR)
            elif d in hist_pay_days[uid] or rng.random() < p * ramp:
                start = hist_pay_days[uid].get(d) or rand_dt(d)
                play_day(u, persona, d, start, NOV_PAY_FACTOR)
        # 12/07 ~ 12/11: 최근 1주 안에 접속한 사용자는 같은 빈도로 계속, 그 전 접속자는 드물게 복귀
        if last >= date(2026, 11, 30):
            p_dec = p * 0.95
        elif last >= date(2026, 11, 23):
            p_dec = 0.06
        elif last >= NOV[0]:
            p_dec = 0.01
        else:  # 11월 전에 마지막 접속 → 접속 기록이 없어 복귀시키지 않음 (기준일별 마지막 접속일 재계산이 안 되므로)
            p_dec = 0.0
        latest = None
        for d in days(DEC[0], DEC[1]):
            if rng.random() < p_dec:
                latest = rand_dt(d)
                play_day(u, persona, d, latest, DEC_PAY_FACTOR)
        if latest:
            last_login_new[uid] = latest

    # ── 12/07 ~ 12/11 신규 가입자 ─────────────────────────────────────────────
    n = len(users)
    new_users, new_chars, new_outfits = [], [], []
    for d in days(DEC[0], DEC[1]):
        for _ in range(rng.randint(4, 7)):
            n += 1
            uid = f"user_{100000 + n * 7}"
            os_ = rng.choices(OS_LIST, weights=[0.62, 0.38])[0]
            tier = rng.choices([t[0] for t in TIERS], weights=[t[1] for t in TIERS])[0]
            tier_of[uid] = tier
            persona = rng.choices(list(PERSONAS), weights=[p[0] for p in PERSONAS.values()])[0]
            u = {"user_id": uid, "nickname": f"{rng.choice(NICK_A)}{rng.choice(NICK_B)}{rng.randint(1, 999)}",
                 "email": f"{uid}@example.com", "first_play_date": d.isoformat(), "last_login_at": "",
                 "os": os_, "age_band": rng.choice(AGE_BANDS), "region": rng.choice(REGIONS),
                 "marketing_opt_in": rng.choice(["Y", "N", ""])}
            cid = f"{uid}_c1"
            chars[uid] = [cid]
            new_chars.append({"character_id": cid, "user_id": uid, "character_name": rng.choice(CHAR_NAMES),
                              "created_date": d.isoformat()})
            for i in [i for i, v in ITEM.items() if v["price"] == 0]:
                owned[uid][i] = d
                new_rows["inventory"].append({"user_id": uid, "item_id": i, "acquired_date": d.isoformat(),
                                              "acquire_type": "기본지급"})
            latest = None
            for dd in days(d, DEC[1]):
                if dd == d or rng.random() < 0.6:
                    latest = rand_dt(dd)
                    play_day(u, persona, dd, latest, DEC_PAY_FACTOR)
            u["last_login_at"] = latest.isoformat(sep=" ")
            new_users.append(u)
            for cat, slot in SLOT.items():
                basic = [i for i, v in ITEM.items() if v["category"] == cat and i in owned[uid]]
                if basic:
                    new_outfits.append({"character_id": cid, "user_id": uid, "slot": slot,
                                        "item_id": rng.choice(basic), "equipped_at": ""})

    for p in new_rows["payments"]:  # 환불 약 2%
        if rng.random() < 0.02:
            p["status"] = "환불"
    for u in users:
        if u["user_id"] in last_login_new:
            u["last_login_at"] = last_login_new[u["user_id"]].isoformat(sep=" ")

    # ── 저장 (내부: 기존 파일 형식 그대로, BOM 포함) ───────────────────────────
    def save(name, rows, sort_key=None):
        fields = list(read(IN / name)[0].keys())
        if sort_key:
            rows = sorted(rows, key=lambda r: r[sort_key])
        write(IN / name, rows, fields, bom=True)

    save("users.csv", users + new_users)
    save("characters.csv", characters + new_chars)
    save("current_outfits.csv", outfits + new_outfits)
    save("inventory.csv", inventory + new_rows["inventory"])
    save("sessions.csv", sessions + new_rows["sessions"], "login_at")
    save("payments.csv", payments + new_rows["payments"], "paid_at")
    save("outfit_logs.csv", logs + new_rows["logs"])

    add_external()

    def count(rows, key, rng_):
        return sum(rng_[0] <= d_of(r[key]) <= rng_[1] for r in rows)
    for label, period in (("11/01~11/22", NOV), ("12/07~12/11", DEC)):
        print(f"[{label}] 접속 {count(new_rows['sessions'], 'login_at', period):,} / "
              f"결제 {count(new_rows['payments'], 'paid_at', period):,} / "
              f"착용 {count(new_rows['logs'], 'worn_at', period):,} / "
              f"보유 추가 {count(new_rows['inventory'], 'acquired_date', period):,}")
    print(f"신규 가입자 {len(new_users)}명, last_login_at 갱신 {len(last_login_new)}명")


# ── 외부 데이터 (가상 출처) ─────────────────────────────────────────────────────
NOTE = "가상 데이터(데모용)"
TRENDS = [  # (게시일, 유형, 키워드, 설명, 매칭 태그, 지표, 값, 지역, 출처, 출처 유형, 등급, 비고)
    ("2026-11-03", "소재", "니트 레이어링", "니트 조끼·니트 비니를 겹쳐 입는 '니트 온 니트' 코디가 11월 SNS 코디 게시물에서 늘었다는 분석",
     "니트", "코디 게시물 언급량 증감률(전월 대비)", "+38%", "국내", "스타일노트(가상 매체)", "언론 기사", "B", ""),
    ("2026-11-05", "스타일", "체크 머플러 코디", "타탄·글렌 체크 머플러를 단색 코트에 매치하는 클래식 코디가 꾸준히 인기",
     "체크;머플러;클래식", "", "", "국내", "패션데일리K(가상 매체)", "언론 기사", "B", ""),
    ("2026-11-07", "소재", "부클 재킷", "부클 숏재킷이 출근룩·데이트룩 겸용 아이템으로 언급되며 검색량 증가",
     "부클;텍스처", "검색량 증감률(전월 대비)", "+52%", "국내", "트렌드랩(가상 리서치)", "리서치 기관 조사", "A", ""),
    ("2026-11-10", "꾸미기", "백꾸 참 세트", "곰돌이·별 모양 참을 여러 개 다는 백꾸가 10대 사이에서 계속 확산",
     "백꾸;키링;캐릭터굿즈", "", "", "국내", "틴트렌드(가상 매체)", "언론 기사", "B", ""),
    ("2026-11-12", "소재", "퍼 액세서리", "퍼 장갑·이어머프 등 작은 퍼 소품으로 겨울 분위기를 내는 코디",
     "퍼", "", "", "국내", "스타일노트(가상 매체)", "언론 기사", "B", ""),
    ("2026-11-14", "컬러", "포레스트 그린", "포레스트 그린 니트가 가을·겨울 포인트 컬러로 꾸준히 언급되나 상승폭은 둔화",
     "그린;니트", "검색량 증감률(전월 대비)", "+4%", "국내", "트렌드랩(가상 리서치)", "리서치 기관 조사", "A", ""),
    ("2026-11-17", "스타일", "애니멀 프린트 피로감", "레오파드 프린트가 과하다는 반응이 늘며 소품 위주로만 소비된다는 개인 관찰",
     "애니멀프린트", "", "", "국내", "옷장일기(가상 개인 블로그)", "블로그", "C", "C등급 — 단독 근거 금지"),
    ("2026-11-19", "시즌", "크리스마스 코디 예열", "11월 중순부터 산타·루돌프 소품 코디 게시물이 늘기 시작",
     "시즌;크리스마스", "코디 게시물 언급량 증감률(전주 대비)", "+21%", "국내", "패션데일리K(가상 매체)", "언론 기사", "B", ""),
    ("2026-11-20", "스타일", "시어링 무스탕", "시어링 무스탕이 '따뜻한 텍스처' 키워드로 소개됨",
     "시어링;텍스처", "", "", "국내", "", "", "", "출처 확인 못 함 — 수집 단계에서 제외 대상"),
    ("2026-11-21", "컬러", "클라우드 화이트 확산", "흰색 계열 겨울 코디가 연말로 갈수록 늘어날 것이라는 전망",
     "클라우드화이트;미니멀", "검색량 증감률(전월 대비)", "+27%", "국내", "트렌드랩(가상 리서치)", "리서치 기관 조사", "A", ""),
    ("2026-12-07", "시즌", "크리스마스 파티룩", "12월 둘째 주 들어 크리스마스 파티룩(산타 원피스·루돌프 소품) 검색이 급증",
     "시즌;크리스마스;러블리", "검색량 증감률(전주 대비)", "+64%", "국내", "트렌드랩(가상 리서치)", "리서치 기관 조사", "A", ""),
    ("2026-12-07", "컬러", "올 화이트 겨울 코디", "롱패딩·이어머프까지 흰색으로 맞추는 올 화이트 코디가 SNS에서 인기",
     "클라우드화이트;퍼", "코디 게시물 언급량 증감률(전주 대비)", "+18%", "국내", "스타일노트(가상 매체)", "언론 기사", "B", ""),
    ("2026-12-08", "소재", "벨벳 연말룩", "연말 모임용 벨벳 원피스·퍼플 계열 드레스가 언급되기 시작",
     "퍼플;로맨틱", "", "", "국내", "패션데일리K(가상 매체)", "언론 기사", "B", ""),
    ("2026-12-08", "꾸미기", "진주 포인트", "진주 브로치·진주 액세서리로 연말 분위기를 내는 코디",
     "진주;브로치;클래식", "", "", "국내", "스타일노트(가상 매체)", "언론 기사", "B", ""),
    ("2026-12-09", "스타일", "어그 부츠 재유행", "어그 부츠가 다시 겨울 필수템으로 꼽힘",
     "퍼;캐주얼", "검색량 증감률(전월 대비)", "+33%", "국내", "트렌드랩(가상 리서치)", "리서치 기관 조사", "A", ""),
    ("2026-12-09", "스타일", "테일러링 코트", "카멜 롱코트·체크 트렌치 등 단정한 테일러링 코트가 연말 오피스룩으로 언급",
     "테일러링;클래식", "", "", "국내", "패션데일리K(가상 매체)", "언론 기사", "B", ""),
    ("2026-12-10", "꾸미기", "키링 선물", "연말 선물용 키링·참 세트 관련 게시물이 증가",
     "키링;백꾸", "", "", "국내", "틴트렌드(가상 매체)", "언론 기사", "B", ""),
    ("2026-12-10", "스타일", "Y2K 파티룩", "Y2K 스타일 하트 선글라스·미니스커트 파티룩이 다시 뜬다는 개인 관찰",
     "Y2K;러블리", "", "", "국내", "옷장일기(가상 개인 블로그)", "블로그", "C", "C등급 — 단독 근거 금지"),
    ("2026-12-11", "소재", "니트 비니 수요 둔화", "11월에 많이 언급된 니트 비니는 12월 들어 언급량이 줄어듦",
     "니트;캐주얼", "언급량 증감률(전월 대비)", "-12%", "국내", "트렌드랩(가상 리서치)", "리서치 기관 조사", "A", ""),
    ("2026-12-11", "분위기", "연말 보상 소비", "한 해를 마무리하며 자신에게 작은 선물을 하는 소비 흐름 (해석용 키워드)",
     "", "", "", "국내", "스타일노트(가상 매체)", "언론 기사", "B", "해석용 키워드 — 아이템 매칭 대상 아님"),
]
CHARACTERS = [  # (게시일, 이름, IP 보유사, 순위, 지표, 값, 조사명, 대상, 출처, 출처 유형, 등급, 비고)
    ("2026-11-06", "몽글곰(가상)", "가상스튜디오A", "1", "10대 선호 캐릭터 순위", "", "11월 캐릭터 선호 조사(가상)",
     "국내 10대", "캐릭터인사이트(가상 조사기관)", "리서치 기관 조사", "A", ""),
    ("2026-11-06", "구름토끼(가상)", "가상스튜디오B", "2", "10대 선호 캐릭터 순위", "", "11월 캐릭터 선호 조사(가상)",
     "국내 10대", "캐릭터인사이트(가상 조사기관)", "리서치 기관 조사", "A", ""),
    ("2026-11-12", "별빛여우(가상)", "가상스튜디오C", "", "팝업스토어 방문 화제", "", "", "",
     "틴트렌드(가상 매체)", "언론 기사", "B", "IP 보유사 확인 필요"),
    ("2026-11-18", "수달동동(가상)", "", "", "커뮤니티 인기 투표", "28.4%", "수달동동 인기 투표(가상)", "응답 214명",
     "가상 커뮤니티 설문", "웹 설문", "C", "표본 214명 — 단독 근거 금지"),
    ("2026-11-21", "펭귄모찌(가상)", "가상스튜디오A", "", "겨울 굿즈 판매 화제", "", "", "",
     "스타일노트(가상 매체)", "언론 기사", "B", ""),
    ("2026-12-07", "몽글곰(가상)", "가상스튜디오A", "1", "연말 선물 캐릭터 순위", "", "12월 캐릭터 선물 조사(가상)",
     "국내 10~20대", "캐릭터인사이트(가상 조사기관)", "리서치 기관 조사", "A", ""),
    ("2026-12-07", "펭귄모찌(가상)", "가상스튜디오A", "2", "연말 선물 캐릭터 순위", "", "12월 캐릭터 선물 조사(가상)",
     "국내 10~20대", "캐릭터인사이트(가상 조사기관)", "리서치 기관 조사", "A", ""),
    ("2026-12-08", "루돌프콩(가상)", "가상스튜디오D", "", "크리스마스 시즌 캐릭터 화제", "", "", "",
     "패션데일리K(가상 매체)", "언론 기사", "B", "시즌 한정 화제 — 지속성 확인 필요"),
    ("2026-12-10", "구름토끼(가상)", "가상스튜디오B", "", "SNS 언급량 증감률(전월 대비)", "+45%", "", "",
     "트렌드랩(가상 리서치)", "리서치 기관 조사", "A", ""),
    ("2026-12-11", "별빛여우(가상)", "", "", "커뮤니티 인기 투표", "31.0%", "별빛여우 인기 투표(가상)", "응답 187명",
     "가상 커뮤니티 설문", "웹 설문", "C", "표본 187명 — 단독 근거 금지"),
]


def add_external():
    trends = read(EX / "fashion_trends.csv")
    chars = read(EX / "popular_characters.csv")
    t0, c0 = len(trends), len(chars)
    for k, (pub, typ, kw, desc, tags, mname, mval, region, src, stype, grade, note) in enumerate(TRENDS, t0 + 1):
        trends.append({"trend_id": f"FT{k:02d}", "trend_type": typ, "keyword": kw, "description": desc,
                       "match_tags": tags, "metric_name": mname, "metric_value": mval, "region": region,
                       "source_name": src, "source_type": stype, "source_grade": grade,
                       "source_url": f"https://example.com/trend/ft{k:02d}" if src else "",
                       "published_date": pub, "collected_date": min(d_of(pub) + timedelta(days=2), DEC[1]).isoformat(),
                       "note": f"{NOTE}. {note}".rstrip(". ") if note else NOTE})
    for k, (pub, name, owner, rank, mname, mval, survey, target, src, stype, grade, note) in enumerate(CHARACTERS, c0 + 1):
        chars.append({"char_id": f"PC{k:02d}", "character_name": name, "ip_owner": owner, "rank": rank,
                      "metric_name": mname, "metric_value": mval, "survey_name": survey, "survey_target": target,
                      "region": "국내", "source_name": src, "source_type": stype, "source_grade": grade,
                      "source_url": f"https://example.com/character/pc{k:02d}", "published_date": pub,
                      "collected_date": min(d_of(pub) + timedelta(days=2), DEC[1]).isoformat(),
                      "license_note": "가상 캐릭터 — 라이선스 대상 아님",
                      "note": f"{NOTE}. {note}".rstrip(". ") if note else NOTE})
    write(EX / "fashion_trends.csv", trends, list(trends[0].keys()), bom=False)
    write(EX / "popular_characters.csv", chars, list(chars[0].keys()), bom=False)
    print(f"외부: 트렌드 {len(trends) - t0}행 (FT{t0 + 1}~FT{len(trends)}), 캐릭터 {len(chars) - c0}행 "
          f"(PC{c0 + 1:02d}~PC{len(chars):02d})")


if __name__ == "__main__":
    main()
