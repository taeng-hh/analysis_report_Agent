"""가상 내부 데이터(포켓트윈 서비스 DB 덤프 형태) 생성기.

실행: .venv\\Scripts\\python.exe local_demo\\generate_internal_data.py
결과: local_demo/data/internal/*.csv  (seed 고정 → 매번 같은 데이터)

⚠️ 전부 가상 데이터입니다. 실제 사용자와 무관합니다.
리포트 기간: 2026-11-30(월) ~ 2026-12-06(일), 비교 기간: 2026-11-23 ~ 2026-11-29
"""
import csv
import random
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

SEED = 20261207
N_USERS = 1500
LAUNCH = date(2024, 3, 1)
WINDOW_START = date(2026, 11, 23)   # 비교 기간 시작
PERIOD_START = date(2026, 11, 30)   # 리포트 기간 시작
PERIOD_END = date(2026, 12, 6)      # 리포트 기간 끝 (기준일)
OUT = Path(__file__).resolve().parent / "data" / "internal"

rng = random.Random(SEED)

# ── 아이템 카탈로그 ──────────────────────────────────────────────────────────
# (item_id, 이름, 카테고리, 태그, 가격(원, 0=기본지급), 출시일, 기본 인기도)
ITEMS = [
    ("I001", "기본 흰 티셔츠", "top", "기본;캐주얼", 0, "2024-03-01", 0.35),
    ("I002", "기본 청바지", "bottom", "기본;캐주얼", 0, "2024-03-01", 0.35),
    ("I003", "기본 스니커즈", "shoes", "기본;캐주얼", 0, "2024-03-01", 0.35),
    ("I004", "단발 헤어", "hair", "기본", 0, "2024-03-01", 0.5),
    ("I005", "긴 생머리", "hair", "기본", 0, "2024-03-01", 0.5),
    ("I006", "오버핏 후드티", "top", "스트릿;캐주얼", 2900, "2024-06-10", 1.0),
    ("I007", "카고 팬츠", "bottom", "스트릿;고프코어", 3500, "2024-09-02", 0.9),
    ("I008", "바람막이 재킷", "outer", "고프코어;스트릿", 4900, "2025-04-14", 0.7),
    ("I009", "Y2K 크롭 가디건", "top", "Y2K;파스텔", 3500, "2025-05-19", 0.8),
    ("I010", "플리츠 미니스커트", "bottom", "Y2K;러블리", 2900, "2024-11-04", 0.9),
    ("I011", "발레 플랫슈즈", "shoes", "발레코어;러블리", 3500, "2025-03-03", 0.8),
    ("I012", "리본 헤어핀", "accessory", "발레코어;러블리", 1500, "2025-03-03", 0.9),
    ("I013", "타탄 체크 머플러", "accessory", "체크;머플러;클래식", 2500, "2025-10-27", 1.5),
    ("I014", "글렌 체크 블레이저", "outer", "체크;테일러링;클래식", 5900, "2025-09-15", 1.1),
    ("I015", "체크 플리츠 스커트", "bottom", "체크;클래식", 3500, "2025-09-15", 1.1),
    ("I016", "레오파드 퍼 코트", "outer", "애니멀프린트;퍼", 7900, "2026-09-28", 0.25),
    ("I017", "레오파드 미니백", "accessory", "애니멀프린트", 2900, "2026-09-28", 0.2),
    ("I018", "클라우드 화이트 니트", "top", "클라우드화이트;니트;미니멀", 3900, "2026-11-24", 1.6),
    ("I019", "클라우드 화이트 롱패딩", "outer", "클라우드화이트;미니멀", 7900, "2026-12-01", 1.7),
    ("I020", "화이트 이어머프", "accessory", "클라우드화이트;퍼", 2500, "2026-12-01", 1.3),
    ("I021", "부클 숏재킷", "outer", "부클;텍스처;테일러링", 5900, "2026-11-03", 0.9),
    ("I022", "시어링 무스탕", "outer", "시어링;텍스처", 6900, "2026-10-20", 0.8),
    ("I023", "포레스트 그린 니트 조끼", "top", "그린;니트;클래식", 2900, "2026-10-06", 0.7),
    ("I024", "진주 브로치", "accessory", "브로치;진주;클래식", 1900, "2026-10-06", 0.6),
    ("I025", "레이스 블라우스", "top", "레이스;로맨틱", 3500, "2025-12-08", 0.7),
    ("I026", "퍼플 벨벳 원피스", "set", "퍼플;로맨틱", 5900, "2026-02-09", 0.6),
    ("I027", "곰돌이 가방 참", "accessory", "백꾸;키링;캐릭터굿즈", 1900, "2026-08-17", 1.2),
    ("I028", "별 키링 세트", "accessory", "백꾸;키링", 1500, "2026-11-24", 1.0),
    ("I029", "산타 원피스", "set", "시즌;크리스마스;러블리", 4900, "2025-12-01", 1.2),
    ("I030", "루돌프 머리띠", "accessory", "시즌;크리스마스", 1200, "2025-12-01", 1.1),
    ("I031", "니트 비니", "accessory", "니트;캐주얼", 1500, "2025-11-10", 1.0),
    ("I032", "어그 부츠", "shoes", "퍼;캐주얼", 3900, "2025-11-10", 1.1),
    ("I033", "카멜 롱코트", "outer", "클래식;미니멀;테일러링", 6900, "2025-10-13", 1.0),
    ("I034", "와이드 슬랙스", "bottom", "미니멀;테일러링", 2900, "2025-02-10", 0.8),
    ("I035", "라벤더 숏패딩", "outer", "파스텔;퍼플", 5900, "2025-11-24", 0.8),
    ("I036", "하트 선글라스", "accessory", "Y2K;러블리", 1500, "2025-06-16", 0.6),
    ("I037", "웨이브 펌 헤어", "hair", "러블리", 2500, "2025-08-04", 0.9),
    ("I038", "울프컷 헤어", "hair", "스트릿", 2500, "2025-08-04", 0.8),
    ("I039", "체크 트렌치코트", "outer", "체크;클래식", 6900, "2026-02-23", 0.6),
    ("I040", "퍼 장갑", "accessory", "퍼", 1500, "2026-11-03", 0.5),
]
ITEM = {i[0]: dict(item_id=i[0], name=i[1], category=i[2], tags=i[3].split(";"),
                   price=i[4], release=date.fromisoformat(i[5]), pop=i[6]) for i in ITEMS}
BASIC = [i for i, v in ITEM.items() if v["price"] == 0]
PAID = [i for i, v in ITEM.items() if v["price"] > 0]
TREND_BOOST = {"클라우드화이트": 1.8}  # 이번 주 외부 트렌드 영향(가정)
SLOT = {"top": "상의", "bottom": "하의", "outer": "아우터", "shoes": "신발",
        "accessory": "액세서리", "hair": "헤어", "set": "세트"}

WINTER_PACKAGE = ("PKG_WINTER26", "윈터 클라우드 패키지", 14900, ["I018", "I019", "I020"])
DECO_PASS = ("PASS_MONTH", "꾸미기 패스(30일)", 5900)

EVENTS = [
    ("EV2611", "11월 출석 이벤트", "출석보상", "2026-11-01", "2026-11-30", "I031", "출석 7일 시 니트 비니 지급"),
    ("EV2612A", "윈터 클라우드 패키지 출시", "패키지판매", "2026-12-01", "2026-12-14", "I018;I019;I020",
     "패키지 14,900원 (개별 합계 14,300원 + 보너스 프레임)"),
    ("EV2612B", "겨울 신상 메인 배너", "노출", "2026-12-01", "2026-12-07", "I019;I020", "메인 배너 1번 슬롯"),
    ("EV2612C", "크리스마스 복각", "재판매", "2026-12-15", "2026-12-25", "I029;I030", "예정 (리포트 기간 이후)"),
]

# ── 사용자 성향 ─────────────────────────────────────────────────────────────
PERSONAS = {
    "포근겨울": (0.24, {"클라우드화이트", "니트", "퍼", "머플러", "시즌", "크리스마스"}),
    "클래식": (0.18, {"체크", "테일러링", "클래식", "브로치", "그린", "진주"}),
    "스트릿": (0.20, {"스트릿", "고프코어", "캐주얼", "Y2K"}),
    "러블리": (0.20, {"러블리", "발레코어", "파스텔", "레이스", "로맨틱", "퍼플"}),
    "미니멀": (0.10, {"미니멀", "기본", "클라우드화이트"}),
    "꾸미기덕후": (0.08, {"백꾸", "키링", "캐릭터굿즈", "Y2K"}),
}
TIERS = [  # (이름, 비율, 결제 확률/접속일, 과거 구매 아이템 수 범위)
    ("비결제", 0.70, 0.0, (0, 2)),
    ("소액", 0.22, 0.05, (2, 6)),
    ("중간", 0.065, 0.14, (5, 12)),
    ("고액", 0.015, 0.33, (10, 24)),
]
NICK_A = ["포근한", "졸린", "반짝", "몽글", "새벽", "달콤", "푸른", "조용한", "용감한", "말랑", "작은", "겨울"]
NICK_B = ["토끼", "곰", "구름", "고양이", "여우", "펭귄", "다람쥐", "별", "수달", "오리", "모찌", "콩"]
CHAR_NAMES = ["몽실이", "콩이", "루루", "보리", "하양이", "나비", "초코", "두부", "솜이", "레오", "모모", "별이"]
REGIONS = ["서울", "경기", "인천", "부산", "대구", "광주", "대전", "강원", "제주", ""]
AGE_BANDS = ["10대", "20대", "30대", "40대 이상", ""]
OS_LIST = ["Android", "iOS"]
METHODS = {"Android": "Google Play", "iOS": "App Store"}


def pick_weighted(options, weights):
    return rng.choices(options, weights=weights, k=1)[0]


def rand_dt(d: date, evening=True) -> datetime:
    hour = pick_weighted(list(range(24)),
                         [1, 1, 0.5, 0.3, 0.2, 0.3, 0.6, 1.2, 1.6, 1.5, 1.4, 1.6, 2.2, 2.0, 1.8,
                          1.9, 2.2, 2.6, 3.0, 3.6, 4.2, 4.6, 4.0, 2.4] if evening else [1] * 24)
    return datetime(d.year, d.month, d.day, hour, rng.randrange(60), rng.randrange(60))


def signup_date() -> date:
    # 서비스 성장 곡선: 최근일수록 가입이 많음 + 최근 2주 신규 유입 소폭
    if rng.random() < 0.05:
        return PERIOD_END - timedelta(days=rng.randrange(14))
    span = (WINDOW_START - LAUNCH).days
    return LAUNCH + timedelta(days=int(span * (rng.random() ** 0.7)))


def item_weight(item_id: str, persona: str, d: date) -> float:
    it = ITEM[item_id]
    aff = len(set(it["tags"]) & PERSONAS[persona][1])
    w = it["pop"] * (1 + 2.5 * aff)
    if d >= PERIOD_START:
        for tag, boost in TREND_BOOST.items():
            if tag in it["tags"]:
                w *= boost
    if (d - it["release"]).days < 10:  # 신상 효과
        w *= 1.4
    return w


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    users, characters, inventory, sessions, logs, payments = [], [], [], [], [], []
    pay_seq = log_seq = 0

    for n in range(1, N_USERS + 1):
        uid = f"user_{100000 + n * 7}"
        persona = pick_weighted(list(PERSONAS), [p[0] for p in PERSONAS.values()])
        tier = pick_weighted([t[0] for t in TIERS], [t[1] for t in TIERS])
        tier_info = next(t for t in TIERS if t[0] == tier)
        signup = signup_date()
        os_ = pick_weighted(OS_LIST, [0.62, 0.38])

        # 마지막 접속일 분포 (활성/휴면/이탈)
        bucket = pick_weighted(["7", "14", "30", "90", "old"], [0.53, 0.07, 0.09, 0.13, 0.18])
        if tier == "고액":
            bucket = pick_weighted(["7", "14", "30"], [0.85, 0.1, 0.05])
        ranges = {"7": (0, 6), "14": (7, 13), "30": (14, 29), "90": (30, 89), "old": (90, 600)}
        lo, hi = ranges[bucket]
        if bucket == "7":  # 활성 사용자는 대부분 최근 1~2일 안에 접속
            last_login = PERIOD_END - timedelta(days=rng.choices(range(7), weights=[40, 22, 12, 9, 7, 5, 5])[0])
        else:
            last_login = PERIOD_END - timedelta(days=rng.randint(lo, hi))
        if last_login < signup:
            last_login = signup + timedelta(days=rng.randint(0, max(0, (PERIOD_END - signup).days)))

        # 보유 아이템: 기본 지급 + 과거 구매/이벤트 보상
        owned: dict[str, date] = {i: signup for i in BASIC}
        for i in BASIC:
            inventory.append([uid, i, signup.isoformat(), "기본지급"])
        n_buy = rng.randint(*tier_info[3])
        hist_end = min(last_login, WINDOW_START - timedelta(days=1))
        for _ in range(n_buy):
            if hist_end <= signup:
                break
            d = signup + timedelta(days=rng.randrange((hist_end - signup).days + 1))
            cands = [i for i in PAID if ITEM[i]["release"] <= d and i not in owned]
            if not cands:
                continue
            item_id = pick_weighted(cands, [item_weight(i, persona, d) for i in cands])
            owned[item_id] = d
            if tier == "비결제":
                inventory.append([uid, item_id, d.isoformat(), "이벤트보상"])
            else:
                inventory.append([uid, item_id, d.isoformat(), "구매"])
                pay_seq += 1
                payments.append([f"P{pay_seq:07d}", uid, "item", item_id, item_id, ITEM[item_id]["price"],
                                 "완료", rand_dt(d).isoformat(sep=" "), METHODS[os_]])

        # 세션 (비교 기간 + 리포트 기간, 14일)
        p_daily = {"7": 0.55, "14": 0.45, "30": 0.35}.get(bucket, 0.3)
        if tier in ("중간", "고액"):
            p_daily = min(0.92, p_daily + 0.25)
        if persona == "꾸미기덕후":
            p_daily = min(0.92, p_daily + 0.1)
        days = []
        d = max(WINDOW_START, signup)
        while d <= last_login and last_login >= WINDOW_START:
            if rng.random() < p_daily or d == last_login:
                days.append(d)
            d += timedelta(days=1)

        last_dt = rand_dt(last_login)
        n_chars = pick_weighted([1, 2, 3], [0.62, 0.28, 0.10])
        char_ids = [f"{uid}_c{k}" for k in range(1, n_chars + 1)]
        for k, cid in enumerate(char_ids, 1):
            characters.append([cid, uid, rng.choice(CHAR_NAMES), (signup + timedelta(days=(k - 1) * rng.randint(0, 60))).isoformat()])

        for d in days:
            start = last_dt if d == last_login else rand_dt(d)
            dur = max(2, int(rng.gauss(18, 9)))
            sessions.append([uid, start.isoformat(sep=" "), dur])

            # 결제
            p_pay = tier_info[2] * (1.35 if d >= PERIOD_START else 1.0)
            if rng.random() < p_pay:
                r = rng.random()
                if d >= date(2026, 12, 1) and r < 0.30 and "I019" not in owned:
                    pid, pname, price, inc = WINTER_PACKAGE
                    pay_seq += 1
                    payments.append([f"P{pay_seq:07d}", uid, "package", pid, "", price, "완료",
                                     (start + timedelta(minutes=3)).isoformat(sep=" "), METHODS[os_]])
                    for i in inc:
                        if i not in owned:
                            owned[i] = d
                            inventory.append([uid, i, d.isoformat(), "패키지"])
                elif r < 0.42:
                    pay_seq += 1
                    payments.append([f"P{pay_seq:07d}", uid, "pass", DECO_PASS[0], "", DECO_PASS[2], "완료",
                                     (start + timedelta(minutes=2)).isoformat(sep=" "), METHODS[os_]])
                else:
                    cands = [i for i in PAID if ITEM[i]["release"] <= d and i not in owned]
                    if cands:
                        k = 1 if tier != "고액" else rng.randint(1, 3)
                        for _ in range(k):
                            cands = [i for i in cands if i not in owned]
                            if not cands:
                                break
                            item_id = pick_weighted(cands, [item_weight(i, persona, d) for i in cands])
                            owned[item_id] = d
                            inventory.append([uid, item_id, d.isoformat(), "구매"])
                            pay_seq += 1
                            payments.append([f"P{pay_seq:07d}", uid, "item", item_id, item_id,
                                             ITEM[item_id]["price"], "완료",
                                             (start + timedelta(minutes=rng.randint(1, dur))).isoformat(sep=" "),
                                             METHODS[os_]])

            # 착용 (보유 아이템 중 성향에 맞춰 선택)
            if rng.random() < 0.7:
                avail = [i for i, a in owned.items() if a <= d]
                for _ in range(rng.randint(1, 4)):
                    item_id = pick_weighted(avail, [item_weight(i, persona, d) for i in avail])
                    log_seq += 1
                    logs.append([f"W{log_seq:08d}", uid, rng.choice(char_ids), item_id,
                                 SLOT[ITEM[item_id]["category"]],
                                 (start + timedelta(minutes=rng.randint(0, dur))).isoformat(sep=" ")])

        # 환불 (약 2%)
        users.append(dict(
            user_id=uid,
            nickname=f"{rng.choice(NICK_A)}{rng.choice(NICK_B)}{rng.randint(1, 999)}",
            email=f"{uid}@example.com",
            first_play_date=signup.isoformat(),
            last_login_at=last_dt.isoformat(sep=" "),
            os=os_,
            age_band=rng.choice(AGE_BANDS),     # 선택 입력 → 빈 값 있음
            region=rng.choice(REGIONS),         # 선택 입력 → 빈 값 있음
            marketing_opt_in=rng.choice(["Y", "N", ""]),
            _persona=persona, _tier=tier, _owned=owned, _chars=char_ids,
        ))

    for p in payments:
        if p[6] == "완료" and rng.random() < 0.02:
            p[6] = "환불"

    # ── 현재 착용 상태: 캐릭터별 슬롯마다 가장 최근 착용 아이템 (없으면 성향 기반) ──
    latest: dict[tuple[str, str], tuple[str, str]] = {}
    for log in logs:
        key = (log[2], log[4])
        if key not in latest or log[5] > latest[key][1]:
            latest[key] = (log[3], log[5])
    outfits = []
    for u in users:
        for cid in u["_chars"]:
            for cat, slot in SLOT.items():
                if cat == "set":
                    continue
                if (cid, slot) in latest:
                    item_id, when = latest[(cid, slot)]
                else:
                    cands = [i for i in u["_owned"] if ITEM[i]["category"] == cat]
                    if not cands or (cat == "outer" and rng.random() < 0.4) or (cat == "accessory" and rng.random() < 0.3):
                        continue  # 비어 있는 슬롯
                    item_id = pick_weighted(cands, [item_weight(i, u["_persona"], PERIOD_END) for i in cands])
                    when = ""
                outfits.append([cid, u["user_id"], slot, item_id, when])

    # ── 저장 ────────────────────────────────────────────────────────────────
    def write(name, header, rows):
        with open(OUT / name, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(header)
            w.writerows(rows)

    write("items.csv", ["item_id", "item_name", "category", "style_tags", "price_krw", "release_date"],
          [[v["item_id"], v["name"], v["category"], ";".join(v["tags"]), v["price"], v["release"].isoformat()]
           for v in ITEM.values()])
    write("users.csv", ["user_id", "nickname", "email", "first_play_date", "last_login_at", "os",
                        "age_band", "region", "marketing_opt_in"],
          [[u[k] for k in ["user_id", "nickname", "email", "first_play_date", "last_login_at", "os",
                           "age_band", "region", "marketing_opt_in"]] for u in users])
    write("characters.csv", ["character_id", "user_id", "character_name", "created_date"], characters)
    write("current_outfits.csv", ["character_id", "user_id", "slot", "item_id", "equipped_at"], outfits)
    write("inventory.csv", ["user_id", "item_id", "acquired_date", "acquire_type"], inventory)
    write("sessions.csv", ["user_id", "login_at", "duration_min"], sorted(sessions, key=lambda r: r[1]))
    write("outfit_logs.csv", ["log_id", "user_id", "character_id", "item_id", "slot", "worn_at"], logs)
    write("payments.csv", ["payment_id", "user_id", "product_type", "product_id", "item_id", "amount_krw",
                           "status", "paid_at", "store"], sorted(payments, key=lambda r: r[7]))
    write("events.csv", ["event_id", "event_name", "event_type", "start_date", "end_date", "target_items", "note"],
          EVENTS)

    # ── 사용자별 한눈에 보기 (사람 확인용 뷰; 분석 Agent 에는 전달되지 않음) ──
    spend = defaultdict(lambda: [0, 0, 0, 0])  # 누적, 이번주, 지난주, 건수
    for p in payments:
        if p[6] != "완료":
            continue
        d = date.fromisoformat(p[7][:10])
        s = spend[p[1]]
        s[0] += p[5]; s[3] += 1
        if PERIOD_START <= d <= PERIOD_END:
            s[1] += p[5]
        elif WINDOW_START <= d < PERIOD_START:
            s[2] += p[5]
    wear_cnt = defaultdict(Counter)
    for log in logs:
        if log[5][:10] >= PERIOD_START.isoformat():
            wear_cnt[log[1]][log[3]] += 1
    outfit_by_char = defaultdict(list)
    for o in outfits:
        outfit_by_char[o[0]].append(f"{o[2]}:{ITEM[o[3]]['name']}")

    def status(days):
        return "활성" if days <= 6 else "휴면 위험" if days <= 13 else "휴면" if days <= 29 else "이탈"

    summary = []
    for u in users:
        uid = u["user_id"]
        first = date.fromisoformat(u["first_play_date"])
        last = date.fromisoformat(u["last_login_at"][:10])
        s = spend[uid]
        tag_cnt = Counter()
        for i, c in wear_cnt[uid].items():
            for t in ITEM[i]["tags"]:
                tag_cnt[t] += c
        top_item = wear_cnt[uid].most_common(1)
        summary.append([
            uid, u["nickname"], u["first_play_date"], (PERIOD_END - first).days, u["last_login_at"],
            (PERIOD_END - last).days, status((PERIOD_END - last).days),
            s[0], s[1], s[2], s[3], len(u["_owned"]), len(u["_chars"]),
            ITEM[top_item[0][0]]["name"] if top_item else "",
            "/".join(t for t, _ in tag_cnt.most_common(2)),
            " | ".join(outfit_by_char[u["_chars"][0]]),
        ])
    write("user_summary.csv",
          ["user_id", "nickname", "first_play_date", "play_days", "last_login_at", "days_since_last_login",
           "status", "total_spend_krw", "spend_this_week_krw", "spend_prev_week_krw", "payment_count",
           "owned_items", "characters", "most_worn_item_this_week", "main_style_this_week",
           "main_character_outfit"], summary)

    print(f"users={len(users)} sessions={len(sessions)} outfit_logs={len(logs)} "
          f"payments={len(payments)} inventory={len(inventory)} outfits={len(outfits)}")


if __name__ == "__main__":
    main()
