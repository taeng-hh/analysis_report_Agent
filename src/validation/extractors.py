"""[정량 검증] 수치 추출 — analysis JSON / 마크다운 리포트 초안 / 챗봇 답변에서 '검증할 수 있는 수치 주장(Claim)'을 꺼낸다.

원칙: 확실히 읽을 수 있는 표현만 꺼낸다. 애매한 문장(목표·예상·예시, 다른 날짜·구간을 말하는 문장 등)은 건너뛰어
엉뚱한 기준값과 비교하는 오판을 막는다. 건너뛴 수치는 '검증 완료'로 세지 않는다.

Claim.key 는 reference.py 의 snapshot['values'] 키와 같다:
  current.<지표> / previous.<지표> / delta.<지표> / week_avg.<current|previous>.<지표>
  item.<item_id>.<current|previous>.<wear_users|wear_count> / item.<item_id>.new7 / item.<item_id>.new7_days
  bucket:<YYYY-MM-DD ~ YYYY-MM-DD>.<지표>
순위 주장은 kind='rank' (scope=paid|all, rank=N, item_id).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

# ── 지표 이름 · 단위 ────────────────────────────────────────────────────────
METRIC_NAMES = {
    "revenue": "총매출", "gross_revenue": "결제 완료 금액", "refund_amount": "환불 금액", "refund_count": "환불 건수",
    "payment_count": "결제 건수", "paying_users": "결제 사용자 수", "active_users": "활성 사용자 수",
    "arppu": "ARPPU", "conversion_pct": "결제 전환율", "top1_share_pct": "상위 1인 매출 비중",
    "package_count": "패키지 판매 건수", "package_revenue": "패키지 매출", "daily_revenue": "일평균 매출",
    "wear_users": "착용 사용자 수", "wear_count": "착용 횟수", "new7": "출시 후 착용 사용자 수", "new7_days": "관측 일수",
    "product": "상품 유형별 매출", "share": "상품 유형별 매출 비중", "days": "구간 일수",
}
UNIT_FAMILY = {"원": "원", "천원": "원", "만원": "원", "억원": "원", "건": "건", "명": "명", "회": "회",
               "%": "%", "%p": "%p", "일": "일"}
PRODUCT_TYPES = {"단품 아이템": "item", "아이템 단품": "item", "단품": "item", "패키지": "package", "패스": "pass"}

# 리포트 표·본문에 쓰이는 지표 이름 → 지표 키 (긴 이름 먼저 검사)
LABELS: list[tuple[str, str]] = sorted([
    ("총매출", "revenue"), ("순매출", "revenue"), ("매출액", "revenue"), ("매출", "revenue"),
    ("결제 완료 금액", "gross_revenue"), ("결제완료 금액", "gross_revenue"), ("총 결제 금액", "gross_revenue"),
    ("환불 금액", "refund_amount"), ("환불액", "refund_amount"), ("환불 건수", "refund_count"),
    ("결제 건수", "payment_count"), ("결제건수", "payment_count"),
    ("결제 사용자 수", "paying_users"), ("결제 사용자", "paying_users"), ("결제자 수", "paying_users"),
    ("결제 유저 수", "paying_users"),
    ("활성 사용자 수", "active_users"), ("활성 사용자", "active_users"), ("활성 유저 수", "active_users"),
    ("ARPPU", "arppu"), ("결제 전환율", "conversion_pct"), ("전환율", "conversion_pct"),
    ("상위 1인 매출 비중", "top1_share_pct"), ("상위 1인 비중", "top1_share_pct"),
    ("일평균 매출", "daily_revenue"),
], key=lambda x: -len(x[0]))
DELTA_LABELS = [("총매출 증감률", "revenue"), ("매출 증감률", "revenue"), ("매출 증가율", "revenue"),
                ("매출 감소율", "revenue"), ("결제 사용자 수 증감", "paying_users"), ("ARPPU 증감", "arppu"),
                ("결제 전환율 변화", "conversion_pct"), ("전환율 변화", "conversion_pct")]
WEEK_AVG_LABELS = [("주 평균 총매출", "revenue"), ("주 평균 매출", "revenue"), ("주평균 매출", "revenue"),
                   ("주 평균 결제 건수", "payment_count"), ("주 평균 환불 건수", "refund_count"),
                   ("주 평균 환불 금액", "refund_amount")]
METRIC_UNIT = {"revenue": "원", "gross_revenue": "원", "refund_amount": "원", "refund_count": "건",
               "payment_count": "건", "paying_users": "명", "active_users": "명", "arppu": "원",
               "conversion_pct": "%", "top1_share_pct": "%", "package_count": "건", "package_revenue": "원",
               "daily_revenue": "원", "wear_users": "명", "wear_count": "회", "new7": "명", "new7_days": "일",
               "product": "원", "share": "%", "days": "일"}

# 마스킹·계산 불가 표기
MASK_TOKENS = ("5명 미만", "비공개", "산출 불가")
NA_TOKENS = ("비교 불가", "계산 불가", "판정 불가", "N/A", "해당 없음")
NO_COMPARE_TOKENS = ("비교 기간 데이터 없음", "비교 없음")

_NUM = r"(?P<sign>[+\-−–]?)\s*(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<dec>\d+))?\s*(?P<scale>억|만|천)?\s*(?P<unit>%p|%포인트|퍼센트포인트|%|퍼센트|원|명|건|회|일)?"
NUM_RE = re.compile(_NUM)
_SCALE = {None: 1, "천": 1000, "만": 10000, "억": 100000000}
_PREV_WORDS = r"(?:전주|지난\s?주|비교\s?기간|직전\s?(?:기간|주)?|전년\s?동기|전년|작년|전월|지난\s?달|이전\s?기간|비교)"
_PREV_RE = re.compile(_PREV_WORDS)
_FORECAST = re.compile(r"목표|예상|예측|전망|기대|권장|계획|가정|시나리오|예시|예를\s?들|가령|추정치|할인|제안\s?가격|달성\s?시|목표치|"
                       r"늘릴|높일|끌어올|올리는|개선할|향상|될 것|할 것|수 있")
_INTERPRET = re.compile(r"원인|때문|가능성|영향|보인다|보입니다|추정|해석|관련|기여|덕분|탓")
_DATE_REF = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}|\d{1,2}월\s?\d{1,2}일|\d+주차|\d{1,2}월(?!\s?\d)|[월화수목금토일]요일|일별|하루|당일|구간")
_PERIOD_LINE = re.compile(r"^\s*(?:제안\s?대상|분석\s?기간|기간|비교)\s*[:：]")


@dataclass
class Claim:
    """수치 주장 1건."""
    key: str                 # snapshot values 키 (rank 는 'rank.<scope>')
    metric: str              # 지표 키 (단위 판단용)
    raw: object              # 원래 표기 (문자열 또는 JSON 숫자)
    unit: str = ""           # 표기에 붙은 단위
    declared_unit: str = ""  # 표 머리말·지표 이름의 '(원)' 같은 단위
    location: str = ""
    source: str = "draft"    # analysis / draft / answer
    sign_known: bool = True  # 증감 부호를 표기에서 알 수 있는지
    kind: str = "value"      # value / rank / top_items
    rank: int | None = None
    item_id: str | None = None
    span: tuple[int, int] | None = None   # 답변 텍스트 안 위치 (후속 답변 수정용)
    extra: dict = field(default_factory=dict)


@dataclass
class Observed:
    """표기 해석 결과."""
    kind: str                 # number / masked / na / no_compare / empty / unreadable
    value: Decimal | None = None
    decimals: int = 0
    scale: int = 1
    unit: str = ""
    sign_known: bool = True


def unit_norm(u: str | None) -> str:
    u = (u or "").strip()
    return {"퍼센트": "%", "%포인트": "%p", "퍼센트포인트": "%p"}.get(u, u)


def parse_observed(raw, sign_known: bool = True) -> Observed:
    """'905,600원' / '+51.6%' / '5명 미만' / 51.6 → Observed."""
    if raw is None:
        return Observed("empty")
    if isinstance(raw, bool):
        return Observed("unreadable")
    if isinstance(raw, (int, float, Decimal)):
        d = Decimal(str(raw))
        dec = max(0, -d.as_tuple().exponent) if isinstance(raw, float) else 0
        return Observed("number", d, dec)
    text = str(raw).strip().replace("**", "")
    if not text or text in ("-", "—", "–"):
        return Observed("na")
    if any(t in text for t in NO_COMPARE_TOKENS):
        return Observed("no_compare")
    if any(t in text for t in MASK_TOKENS):
        return Observed("masked")
    if any(t in text for t in NA_TOKENS):
        return Observed("na")
    t = text.strip("()（） ")
    m = NUM_RE.match(t)
    if not m or not m.group("num"):
        return Observed("unreadable")
    rest = t[m.end():].strip()
    num = Decimal(m.group("num").replace(",", "") + ("." + m.group("dec") if m.group("dec") else ""))
    scale = _SCALE[m.group("scale")]
    unit = unit_norm(m.group("unit"))
    if m.group("scale") and unit == "원":
        unit = {"천": "천원", "만": "만원", "억": "억원"}[m.group("scale")]
    sign = m.group("sign")
    known = sign_known
    if sign in ("-", "−", "–"):
        num = -num
    elif not sign:
        # 부호 없는 증감 표기: 뒤의 '증가/감소' 로 부호 결정
        if re.match(r"(증가|상승|늘|개선|확대)", rest):
            known = True
        elif re.match(r"(감소|하락|줄|축소|악화)", rest):
            num, known = -num, True
    return Observed("number", num * scale, len(m.group("dec") or ""), scale, unit, known)


def _strip_md(text: str) -> str:
    return text.replace("**", "").replace("__", "").replace("`", "")


def _label_unit(label: str) -> tuple[str, str]:
    """'총매출(원)' → ('총매출', '원')."""
    m = re.match(r"^(.*?)\s*\(([^()]*)\)\s*$", label.strip())
    return (m.group(1).strip(), m.group(2).strip()) if m else (label.strip(), "")


def metric_of_label(label: str) -> tuple[str | None, str]:
    """표의 지표 이름 → (지표 키, 선언 단위). 정확히 일치할 때만."""
    name, unit = _label_unit(_strip_md(label))
    name = name.strip(" -*")
    for text, key in LABELS:
        if name == text:
            return key, unit
    return None, unit


# ── analysis JSON ───────────────────────────────────────────────────────────
_COL_ROLE = {"이번 기간": "current", "비교 기간": "previous", "증감": "delta",
             "주 평균(이번)": "week_avg.current", "주 평균(비교)": "week_avg.previous"}


def _item_ids(items: list[dict]) -> dict[str, str]:
    return {it["name"]: it["item_id"] for it in items}


def _analysis_source(analysis: dict) -> tuple[dict, str]:
    """두 가지 분석 결과 형태: 데모 지표(metrics.compute_metrics) / 팀 그래프 기본(analysis.internal = 수집 원본)."""
    if isinstance(analysis.get("revenue"), dict):
        return analysis, "metrics"
    if isinstance(analysis.get("internal"), dict) and analysis["internal"].get("payment_summary"):
        return analysis["internal"], "internal"
    return analysis, "unknown"


def analysis_period_info(analysis: dict) -> dict:
    src, _ = _analysis_source(analysis)
    return {k: src.get(k) for k in ("period", "compare_period", "compare_basis", "report_mode")} | {
        "has_compare_key": "compare_period" in src}


def analysis_claims(analysis: dict, items: list[dict]) -> list[Claim]:
    """analysis JSON → Claim 목록 (source='analysis')."""
    src, shape = _analysis_source(analysis)
    ids = _item_ids(items)
    out: list[Claim] = []

    def add(key, metric, raw, loc, declared="", **kw):
        out.append(Claim(key, metric, raw, declared_unit=declared, location=f"analysis.{loc}", source="analysis", **kw))

    if shape == "metrics":
        rev = src["revenue"]
        for row in rev.get("table", []):
            metric, unit = metric_of_label(str(row.get("지표", "")))
            if not metric:
                continue
            for col, role in _COL_ROLE.items():
                if col in row:
                    add(f"{role}.{metric}", metric, row[col], f"revenue.table[{row['지표']}].{col}",
                        "%p" if role == "delta" and metric == "conversion_pct" else ("%" if role == "delta" else unit))
        if "revenue_change_pct" in rev:
            add("delta.revenue", "revenue", rev["revenue_change_pct"], "revenue.revenue_change_pct", "%")
        if "conversion_change_pp" in rev:
            add("delta.conversion_pct", "conversion_pct", rev["conversion_change_pp"], "revenue.conversion_change_pp", "%p")
        dec = rev.get("decomposition") or {}
        for label, metric in (("결제 사용자 수 증감", "paying_users"), ("ARPPU 증감", "arppu")):
            if label in dec:
                add(f"delta.{metric}", metric, dec[label], f"revenue.decomposition.{label}", "%")
        for ptype, v in (rev.get("product_type_share_this") or {}).items():
            if isinstance(v, dict):
                if "매출(원)" in v:
                    add(f"current.product.{ptype}", "product", v["매출(원)"], f"revenue.product_type_share_this.{ptype}", "원")
                if "비중(%)" in v:
                    add(f"current.share.{ptype}", "share", v["비중(%)"], f"revenue.product_type_share_this.{ptype}.비중", "%")
        cmp_ = rev.get("product_type_revenue_compare")
        if isinstance(cmp_, dict):
            for ptype, v in cmp_.items():
                add(f"previous.product.{ptype}", "product", v, f"revenue.product_type_revenue_compare.{ptype}", "원")
        if "top1_user_revenue_share_pct" in rev:
            add("current.top1_share_pct", "top1_share_pct", rev["top1_user_revenue_share_pct"],
                "revenue.top1_user_revenue_share_pct", "%")
        _package_claims(rev.get("package_sales"), add)
        it = src.get("items") or {}
        for row in it.get("top10", []):
            iid = ids.get(row.get("아이템"))
            loc = f"items.top10[{row.get('순위')}]"
            out.append(Claim("rank.paid", "rank", row.get("순위"), location=f"analysis.{loc}", source="analysis",
                             kind="rank", rank=_int(row.get("순위")), item_id=iid, extra={"name": row.get("아이템")}))
            if iid:
                add(f"item.{iid}.current.wear_users", "wear_users", row.get("착용 사용자 수(명)"), f"{loc}.착용 사용자 수", "명")
                if "전주 착용 사용자 수(명)" in row:
                    add(f"item.{iid}.previous.wear_users", "wear_users", row["전주 착용 사용자 수(명)"], f"{loc}.전주", "명")
                if "착용 횟수(회)" in row:
                    add(f"item.{iid}.current.wear_count", "wear_count", row["착용 횟수(회)"], f"{loc}.착용 횟수", "회")
        for group in ("basic_items_reference", "rising", "rising_below_threshold(+30%~)"):
            for row in it.get(group, []) or []:
                iid = ids.get(row.get("아이템"))
                if not iid or "착용 사용자 수(명)" not in row:
                    continue  # 장기 모드 급상승 표는 구간 열을 쓰므로 건너뜀
                add(f"item.{iid}.current.wear_users", "wear_users", row["착용 사용자 수(명)"], f"items.{group}[{row['아이템']}]", "명")
                if "전주(명)" in row:
                    add(f"item.{iid}.previous.wear_users", "wear_users", row["전주(명)"], f"items.{group}[{row['아이템']}].전주", "명")
        for row in it.get("new_items", []) or []:
            iid = ids.get(row.get("아이템"))
            if iid:
                add(f"item.{iid}.new7", "new7", row.get("출시 후 착용 사용자 수(명)"), f"items.new_items[{row['아이템']}]", "명")
                add(f"item.{iid}.new7_days", "new7_days", row.get("관측 일수"), f"items.new_items[{row['아이템']}].관측 일수", "일")
        out.extend(_trend_claims(src.get("trend"), ids, "analysis"))
    elif shape == "internal":
        ps = src["payment_summary"]
        raw_map = {"gross_revenue": "gross_revenue", "refund_amount": "refund_amount", "refund_count": "refund_count",
                   "payment_count": "payment_count", "paying_users": "paying_users", "active_users": "active_users",
                   "top1_user_revenue_share_pct": "top1_share_pct"}
        for role, block in (("current", ps.get("this")), ("previous", ps.get("compare"))):
            if not isinstance(block, dict):
                continue
            for k, metric in raw_map.items():
                if k in block:
                    add(f"{role}.{metric}", metric, block[k], f"internal.payment_summary.{role}.{k}", METRIC_UNIT[metric])
            for ptype, v in (block.get("revenue_by_product_type") or {}).items():
                add(f"{role}.product.{ptype}", "product", v, f"internal.payment_summary.{role}.revenue_by_product_type.{ptype}", "원")
        _package_claims(ps.get("package_sales"), add)
        for row in (src.get("outfit_usage") or {}).get("items", []):
            iid = row.get("item_id") or ids.get(row.get("name"))
            if not iid:
                continue
            loc = f"internal.outfit_usage.items[{row.get('name')}]"
            for role, suffix in (("current", "this"), ("previous", "compare")):
                if row.get(f"wear_users_{suffix}") is not None:
                    add(f"item.{iid}.{role}.wear_users", "wear_users", row[f"wear_users_{suffix}"], f"{loc}.wear_users_{suffix}", "명")
                if row.get(f"wear_count_{suffix}") is not None:
                    add(f"item.{iid}.{role}.wear_count", "wear_count", row[f"wear_count_{suffix}"], f"{loc}.wear_count_{suffix}", "회")
            if "new_item_7day_wear_users" in row:
                add(f"item.{iid}.new7", "new7", row["new_item_7day_wear_users"], f"{loc}.new_item_7day_wear_users", "명")
                add(f"item.{iid}.new7_days", "new7_days", row.get("new_item_days_observed"), f"{loc}.new_item_days_observed", "일")
        out.extend(_trend_claims(src.get("trend"), ids, "analysis"))
    return out


def _package_claims(pkg, add) -> None:
    if isinstance(pkg, dict):
        for name, v in pkg.items():
            if isinstance(v, dict):
                if "count" in v:
                    add("current.package_count", "package_count", v["count"], f"package_sales.{name}.count", "건")
                if "revenue" in v:
                    add("current.package_revenue", "package_revenue", v["revenue"], f"package_sales.{name}.revenue", "원")


def _int(v) -> int | None:
    try:
        return int(str(v).strip().rstrip("위."))
    except (TypeError, ValueError):
        return None


_TREND_COLS = {"총매출(원)": "revenue", "일평균 매출(원)": "daily_revenue", "결제 건수(건)": "payment_count",
               "결제 사용자 수(명)": "paying_users", "활성 사용자 수(명)": "active_users", "일수": "days"}
_TOP_ITEM = re.compile(r"^(?P<name>.+?)\s*\((?P<val>[^()]*)\)\s*$")


def _trend_claims(trend, ids: dict, source: str) -> list[Claim]:
    out = []
    if not isinstance(trend, dict):
        return out
    for row in trend.get("구간", []) or []:
        period = str(row.get("기간", ""))
        loc = f"{'analysis.' if source == 'analysis' else ''}trend.구간[{row.get('구간')}]"
        for col, metric in _TREND_COLS.items():
            if col in row:
                out.append(Claim(f"bucket:{period}.{metric}", metric, row[col], declared_unit=METRIC_UNIT[metric],
                                 location=f"{loc}.{col}", source=source))
        if "구간 상태" in row:
            out.append(Claim(f"bucket:{period}.status", "status", row["구간 상태"], location=f"{loc}.구간 상태",
                             source=source, kind="bucket_status"))
        for text in row.get("착용 상위 아이템", []) or []:
            m = _TOP_ITEM.match(str(text))
            if m and m.group("name") in ids:
                out.append(Claim(f"bucket:{period}.top_item", "wear_users", m.group("val"), declared_unit="명",
                                 location=f"{loc}.착용 상위 아이템", source=source, kind="top_items",
                                 item_id=ids[m.group("name")]))
    return out


# ── 마크다운 (리포트 초안 · 챗봇 답변) ─────────────────────────────────────────
def _cells(line: str) -> list[str]:
    return [c.strip() for c in _strip_md(line).strip().strip("|").split("|")]


def _is_sep(line: str) -> bool:
    return bool(re.match(r"^\s*\|?\s*:?-{2,}", line))


def _col_role(header: str, ctx: dict) -> str | None:
    h = header.replace(" ", "")
    if "주평균" in h:
        return "week_avg.previous" if re.search(r"비교|전주|직전|전년|이전", h) else "week_avg.current"
    rng = re.search(r"(\d{4}-\d{2}-\d{2})~(\d{4}-\d{2}-\d{2})", h)
    if rng:
        t = f"{rng.group(1)} ~ {rng.group(2)}"
        return "current" if t == ctx.get("period") else "previous" if t == ctx.get("compare_period") else None
    if re.search(r"증감|변화|증가율|변동|차이", h):
        return "delta"
    if re.search(r"비교|전주|지난주|직전|전년|전월|지난달|이전", h):
        return "previous"
    if re.search(r"이번|현재|금주|당기|분석기간|^값$|^수치$|^실적$|^이번기간$", h):
        return "current"
    return None


def _bucket_hit(b: dict, text: str, buckets: list[dict]) -> bool:
    if b["period"] in text or b["label"] in text:
        return True
    short = b["label"].split(" (")[0]
    if re.search(rf"(?<!\d){re.escape(short)}(?!\d)", text):
        return True
    m = re.fullmatch(r"\d{4}년 (\d{1,2})월", b["label"])
    same_month = [x for x in buckets if x["label"].endswith(f" {m.group(1)}월")] if m else []
    return bool(m and len(same_month) == 1 and re.search(rf"(?<![\d년])\s?{m.group(1)}월(?!\s?\d)", text))


def _buckets_in(text: str, ctx: dict) -> list[str]:
    buckets = ctx.get("buckets", [])
    return [b["period"] for b in buckets if _bucket_hit(b, text, buckets)]


def _bucket_of(text: str, ctx: dict) -> str | None:
    """표 행·문장의 구간 표기 → 구간 기간 문자열 (못 찾으면 None).
    주별: '1주차' 또는 구간 기간, 월별: '2026년 10월' 또는 '10월'(같은 달 구간이 하나일 때)."""
    hits = _buckets_in(text, ctx)
    return hits[0] if hits else None


def _local_bucket(sent: str, pos: int, ctx: dict) -> str | None:
    """지표 이름 바로 앞(앞 쉼표 이후) 구간 표기 → 그 구간. 없으면 문장 전체에 구간이 하나만 있을 때 그 구간."""
    if not ctx.get("buckets"):
        return None
    seg = sent[:pos]
    seg = seg[max(seg.rfind(","), seg.rfind("，"), seg.rfind(";")) + 1:]
    hits = _buckets_in(seg, ctx)
    if hits:
        return hits[-1]
    whole = _buckets_in(sent, ctx)
    return whole[0] if len(whole) == 1 else None


def _table_claims(rows: list[tuple[int, str]], ctx: dict, source: str) -> list[Claim]:
    """마크다운 표 1개 → Claim. 지표 표 / 구간 표 / 순위 표 지원."""
    out: list[Claim] = []
    header = _cells(rows[0][1])
    body = [(n, _cells(line)) for n, line in rows[2:]] if len(rows) > 1 and _is_sep(rows[1][1]) else []
    if not body:
        return out
    names = ctx.get("item_names", {})
    hnorm = [h.replace(" ", "") for h in header]
    # 1) 순위 표: '순위' + '아이템' 열
    if any(h == "순위" for h in hnorm) and any(h.startswith("아이템") for h in hnorm):
        ri, ii = hnorm.index("순위"), next(i for i, h in enumerate(hnorm) if h.startswith("아이템"))
        for n, cells in body:
            if len(cells) <= max(ri, ii):
                continue
            name = _match_item(cells[ii], names)
            out.append(Claim(f"rank.{ctx.get('rank_scope', 'paid')}", "rank", cells[ri], location=f"{_src(source)} {n}행 순위 표",
                             source=source, kind="rank", rank=_int(cells[ri]), item_id=names.get(name),
                             extra={"name": name or cells[ii]}))
            iid = names.get(name)
            if not iid:
                continue
            for i, h in enumerate(header):
                if i >= len(cells) or i in (ri, ii):
                    continue
                base, unit = _label_unit(h)
                b = base.replace(" ", "")
                role = "previous" if re.search(r"전주|비교|지난주|직전", b) else "current"
                if "착용사용자" in b or b in ("전주(명)", "전주"):
                    out.append(Claim(f"item.{iid}.{role}.wear_users", "wear_users", cells[i], declared_unit=unit or "명",
                                     location=f"{_src(source)} {n}행 '{name}' {h}", source=source))
                elif "착용횟수" in b:
                    out.append(Claim(f"item.{iid}.{role}.wear_count", "wear_count", cells[i], declared_unit=unit or "회",
                                     location=f"{_src(source)} {n}행 '{name}' {h}", source=source))
        return out
    # 2) 지표가 행인 표: 첫 열이 지표 이름
    roles = [_col_role(h, ctx) for h in header]
    metric_rows = [(n, cells) for n, cells in body if metric_of_label(cells[0])[0]]
    if metric_rows and any(roles[1:]):
        for n, cells in metric_rows:
            metric, unit = metric_of_label(cells[0])
            for i, role in enumerate(roles):
                if i == 0 or not role or i >= len(cells):
                    continue
                declared = ("%p" if metric == "conversion_pct" else "%") if role == "delta" else unit
                out.append(Claim(f"{role}.{metric}", metric, cells[i], declared_unit=declared,
                                 location=f"{_src(source)} {n}행 '{cells[0]}' {header[i]}", source=source,
                                 sign_known=role != "delta" or bool(re.match(r"^\s*[+\-−–]", cells[i]))))
        return out
    # 3) 지표가 열인 표: 행이 구간(장기) 또는 기간 역할
    col_metrics = [metric_of_label(h) for h in header]
    if any(m for m, _ in col_metrics[1:]):
        for n, cells in body:
            first = " ".join(cells[:2])
            bucket = _bucket_of(first, ctx)
            role = None if bucket else _col_role(cells[0], ctx)
            if not bucket and not role:
                continue
            for i, (metric, unit) in enumerate(col_metrics):
                if i == 0 or not metric or i >= len(cells):
                    continue
                key = f"bucket:{bucket}.{metric}" if bucket else f"{role}.{metric}"
                if role == "delta":
                    unit = "%p" if metric == "conversion_pct" else "%"
                out.append(Claim(key, metric, cells[i], declared_unit=unit,
                                 location=f"{_src(source)} {n}행 '{cells[0]}' {header[i]}", source=source))
    return out


def _src(source: str) -> str:
    return {"draft": "초안", "answer": "답변"}.get(source, source)


def _match_item(text: str, names: dict) -> str | None:
    """문장 안의 아이템 이름 (가장 긴 이름 우선)."""
    best = None
    for name in names:
        if name in text and (best is None or len(name) > len(best)):
            best = name
    return best


class _Val:
    """숫자 표기 1개 (re.Match 와 같은 방식으로 쓴다). '5명 미만' 은 마스킹 표기로 묶는다."""

    def __init__(self, m: re.Match, end: int, raw: str):
        self._m, self._end, self.raw = m, end, raw

    def group(self, name=0):
        return self.raw if name == 0 else self._m.group(name)

    def start(self):
        return self._m.start()

    def end(self):
        return self._end


def _value_at(text: str, pos: int):
    """pos 위치부터 숫자 표기 1개 (없으면 None).
    'N명 미만' 은 마스킹 표기로, 'N명 이상·이하·초과·내외' 같은 범위 표현은 정확한 값이 아니므로 None."""
    m = NUM_RE.match(text, pos)
    if not m or not m.group("num"):
        return None
    tail = re.match(r"\s*(미만|이상|이하|초과|내외|안팎|가량|정도|대(?![가-힣]))", text[m.end():])  # '미만이면'도 범위
    if tail and tail.group(1) == "미만" and m.group("num") == "5" and unit_norm(m.group("unit")) == "명":
        return _Val(m, m.end() + tail.end(), text[m.start():m.end() + tail.end()])  # 마스킹 표기 '5명 미만'
    if tail:
        return None
    return _Val(m, m.end(), m.group(0))


_CONNECT = re.compile(r"\s*(?:\((?P<decl>[^()]{0,6})\))?\s*(?:[:：=]|은|는|이|가|도|의|으로|로)?\s*(?:약|총|각각|모두|전체)?\s*")
_QUALIFIER_OK = re.compile(r"^(?:이번|이번주|금주|주|기간|해당|전체|총|현재|분석|이번달|달|이번기간|이\s?기간|\d{1,2}월|월간|주간|"
                           r"전주|지난주|비교|작년|전년|동기|지난달|전월|직전|기준|동안|[가-힣]*의)$")


def _qualifier_ok(text: str, start: int) -> bool:
    """'매출' 앞 단어가 총매출을 뜻하는 수식어인지 ('패키지 매출', '대상 매출', '일평균 매출' 은 제외)."""
    m = re.search(r"([0-9A-Za-z가-힣]+)$", text[:start].rstrip())
    return not m or bool(_QUALIFIER_OK.match(m.group(1)))


def _sentences(line: str):
    """줄 → (시작 위치, 문장·절). '51.6%' 같은 소수점에서는 자르지 않고, ' — ' 로 나뉜 절(근거 — 액션)은 따로 본다."""
    pos = 0
    for m in re.finditer(r"(?<=[.!?。])\s+|;\s*|\s+[—–]\s+", line):
        yield pos, line[pos:m.start()]
        pos = m.end()
    yield pos, line[pos:]


def _prev_word_before(text: str, start: int) -> bool:
    return bool(re.search(_PREV_WORDS + r"\s*(?:의\s*)?(?:총)?$", text[max(0, start - 8):start].rstrip()))


def _prose_claims(line: str, offset: int, n: int, ctx: dict, source: str) -> list[Claim]:
    out: list[Claim] = []
    names = ctx.get("item_names", {})
    for s_off, sent in _sentences(line):
        if not sent.strip() or _FORECAST.search(sent):
            continue  # 목표·예상·제안 수치 — 실적 검증 대상 아님
        base = offset + s_off
        refs = [m.group(0) for m in _DATE_REF.finditer(sent)]
        any_bucket = bool(_buckets_in(sent, ctx)) if ctx.get("buckets") else False
        other_dates = [r for r in refs if not _range_is_known(r, sent, ctx)]
        loc = f"{_src(source)} {n}행"
        used: list[tuple[int, int]] = []
        # 아이템 문장: '아이템명 … 착용 사용자 69명 (전주 48명), 착용 횟수 147회'
        item = _match_item(sent, names)
        if item and not other_dates:
            out.extend(_item_sentence(sent, base, names[item], item, loc, source, used))
        # 상품 유형별 매출: '단품 아이템 344,200원 (48.6%)'
        if re.search(r"상품\s?유형|상품별", sent):
            for name, ptype in PRODUCT_TYPES.items():
                for m in re.finditer(re.escape(name) + r"\s*[:：]?\s*", sent):
                    v = _value_at(sent, m.end())
                    if v and unit_norm(v.group("unit")) in ("원", "") and v.group("unit"):
                        if _overlaps(used, m.start(), v.end()):
                            continue
                        used.append((m.start(), v.end()))
                        out.append(Claim(f"current.product.{ptype}", "product", v.group(0), unit_norm(v.group("unit")),
                                         location=f"{loc} '{name}'", source=source, span=(base + v.start(), base + v.end())))
                        sh = re.match(r"\s*\(\s*", sent[v.end():])
                        if sh:
                            v2 = _value_at(sent, v.end() + sh.end())
                            if v2 and unit_norm(v2.group("unit")) == "%":
                                out.append(Claim(f"current.share.{ptype}", "share", v2.group(0), "%",
                                                 location=f"{loc} '{name}' 비중", source=source,
                                                 span=(base + v2.start(), base + v2.end())))
                                used.append((v2.start(), v2.end()))
        # 지표 이름 + 값
        for labels, role_kind in ((WEEK_AVG_LABELS, "week_avg"), (DELTA_LABELS, "delta"), (LABELS, "value")):
            for text, metric in labels:
                for m in re.finditer(re.escape(text), sent):
                    if _overlaps(used, m.start(), m.end()):
                        continue
                    if text in ("매출", "매출액") and not _qualifier_ok(sent, m.start()):
                        continue
                    if role_kind == "value" and re.match(r"\s*(?:증감|증가율|감소율|변화|비중)", sent[m.end():]):
                        continue
                    bucket = _local_bucket(sent, m.start(), ctx)
                    if any_bucket and not bucket:
                        continue  # 여러 구간을 말하는 문장에서 어느 구간 값인지 알 수 없음
                    c = _CONNECT.match(sent, m.end())
                    v = _value_at(sent, c.end())
                    if not v and role_kind == "value" and not bucket and not other_dates:
                        # '매출이 전주 대비 51.6% 증가' — 이번 값 없이 증감만 말한 문장
                        vs = re.match(_PREV_WORDS + r"\s*(?:대비|보다)\s*", sent[c.end():])
                        d = _value_at(sent, c.end() + vs.end()) if vs else None
                        if d and unit_norm(d.group("unit")) in ("%", "%p") and not _overlaps(used, m.start(), d.end()):
                            known = bool(d.group("sign")) or bool(re.match(r"\s*(증가|감소|상승|하락|늘|줄)", sent[d.end():]))
                            out.append(Claim(f"delta.{metric}", metric, sent[d.start():d.end() + 4], unit_norm(d.group("unit")),
                                             declared_unit="%p" if metric == "conversion_pct" else "%",
                                             location=f"{loc} '{text}' 증감", source=source,
                                             span=(base + d.start(), base + d.end()), sign_known=known))
                            used.append((m.start(), d.end()))
                        continue
                    if not v or not v.group("unit"):
                        continue
                    if bucket is None and other_dates:
                        continue  # 다른 날짜·구간을 말하는 문장 — 어느 기준값인지 확실하지 않음
                    if bucket is None and ctx.get("mode") == "long" and refs and not _range_is_known(refs[0], sent, ctx):
                        continue
                    used.append((m.start(), v.end()))
                    prev = _prev_word_before(sent, m.start()) or (
                        bool(refs) and all(_ref_tokens(ctx).get(r.strip()) == "previous" for r in refs))
                    as_rate = (role_kind == "value" and unit_norm(v.group("unit")) in ("%", "%p")
                               and METRIC_UNIT.get(metric) not in ("%", "%p"))  # '총매출 +51.6%' = 증감률
                    if role_kind == "delta" or as_rate:
                        unit = unit_norm(v.group("unit"))
                        out.append(Claim(f"delta.{metric}", metric, sent[v.start():v.end() + 4], unit,
                                         declared_unit="%p" if metric == "conversion_pct" else "%",
                                         location=f"{loc} '{text}'", source=source, span=(base + v.start(), base + v.end()),
                                         sign_known=bool(v.group("sign")) or bool(re.match(r"\s*(증가|감소|상승|하락)", sent[v.end():]))))
                        continue
                    if role_kind == "week_avg":
                        key = f"week_avg.{'previous' if prev else 'current'}.{metric}"
                    elif bucket:
                        key = f"bucket:{bucket}.{metric}"
                    else:
                        key = f"{'previous' if prev else 'current'}.{metric}"
                    decl = (c.group("decl") or "").strip()
                    out.append(Claim(key, metric, v.group(0), unit_norm(v.group("unit")), declared_unit=decl,
                                     location=f"{loc} '{text}'", source=source, span=(base + v.start(), base + v.end())))
                    if role_kind == "value" and not bucket:
                        out.extend(_trailing(sent, v.end(), base, metric, loc, text, source, used))
        # 순위 문장: '인기 1위는 X', 'X 이(가) 1위', '가장 인기 있는 (유료) 아이템은 X'
        out.extend(_rank_sentence(sent, base, names, loc, source, ctx))
    return out


def _ref_tokens(ctx: dict) -> dict[str, str]:
    """리포트 기간·비교 기간을 가리키는 날짜 표기 → 역할(current/previous). 예: '11/30', '12/06', '11월'(달 전체 기간)."""
    if "_ref_tokens" in ctx:
        return ctx["_ref_tokens"]
    from datetime import date as _d
    tokens: dict[str, str] = {}
    for key, role in (("compare_period", "previous"), ("period", "current")):
        m = re.match(r"(\d{4}-\d{2}-\d{2})\s*~\s*(\d{4}-\d{2}-\d{2})", str(ctx.get(key) or ""))
        if not m:
            continue
        s, e = _d.fromisoformat(m.group(1)), _d.fromisoformat(m.group(2))
        for d in (s, e):
            for t in (d.isoformat(), f"{d.month}/{d.day}", f"{d:%m/%d}", f"{d.month}월 {d.day}일", f"{d.month}월{d.day}일"):
                tokens[t] = role
        nxt = _d(e.year + (e.month == 12), e.month % 12 + 1, 1)
        if s.day == 1 and (nxt - e).days == 1 and (s.year, s.month) == (e.year, e.month):
            tokens[f"{s.month}월"] = role  # 달 전체 기간
    ctx["_ref_tokens"] = tokens
    return tokens


def _range_is_known(ref: str, sent: str, ctx: dict) -> bool:
    """문장의 날짜 표기가 리포트 기간·비교 기간 그 자체인지 (그렇다면 다른 날짜로 보지 않음)."""
    return ref.strip() in _ref_tokens(ctx)


def _overlaps(used, s, e) -> bool:
    return any(not (e <= a or s >= b) for a, b in used)


def _trailing(sent: str, pos: int, base: int, metric: str, loc: str, label: str, source: str, used: list) -> list[Claim]:
    """값 뒤의 '(전주 597,300원, +51.6%)' / '으로 전주 대비 51.6% 증가' / '(+51.6%)' 해석."""
    out = []
    m = re.match(r"\s*(?:으로|로|이며|이고|,)?\s*[\(（]?\s*", sent[pos:])
    p = pos + m.end()
    pw = re.match(_PREV_WORDS + r"\s*(?P<vs>대비|보다)?\s*[:：]?\s*", sent[p:])
    if pw:
        p += pw.end()
        v = _value_at(sent, p)
        unit = unit_norm(v.group("unit")) if v else ""
        is_prev = bool(v and unit and not pw.group("vs")
                       and (unit == "%" if metric == "conversion_pct" else unit not in ("%", "%p")))
        if is_prev:
            out.append(Claim(f"previous.{metric}", metric, v.group(0), unit,
                             location=f"{loc} '{label}' 비교 기간 값", source=source, span=(base + v.start(), base + v.end())))
            used.append((v.start(), v.end()))
            p = v.end()
            p += re.match(r"\s*(?:대비|보다)?\s*[,，]?\s*(?:대비)?\s*", sent[p:]).end()
    elif not re.match(r"[+\-−–]", sent[p:]):
        return out  # 비교 표현 없이 이어지는 숫자는 다른 지표일 수 있음
    d = _value_at(sent, p)
    if d and unit_norm(d.group("unit")) in ("%", "%p") and (pw or d.group("sign")):
        after = sent[d.end():]
        known = bool(d.group("sign")) or bool(re.match(r"\s*(증가|감소|상승|하락|늘|줄)", after))
        out.append(Claim(f"delta.{metric}", metric, sent[d.start():d.end() + 4], unit_norm(d.group("unit")),
                         declared_unit="%p" if metric == "conversion_pct" else "%", location=f"{loc} '{label}' 증감",
                         source=source, span=(base + d.start(), base + d.end()), sign_known=known))
        used.append((d.start(), d.end()))
    return out


_ITEM_METRICS = [(r"출시\s?후\s?착용\s?사용자(?:\s?수)?", "new7"), (r"보유\s?사용자(?:\s?수)?", None),
                 (r"착용\s?사용자(?:\s?수)?", "wear_users"), (r"착용\s?횟수", "wear_count"), (r"착용자(?:\s?수)?", "wear_users")]


def _item_sentence(sent, base, iid, name, loc, source, used) -> list[Claim]:
    out = []
    for pattern, metric in _ITEM_METRICS:
        for m in re.finditer(pattern, sent):
            if _overlaps(used, m.start(), m.end()):
                continue
            c = _CONNECT.match(sent, m.end())
            v = _value_at(sent, c.end())
            used.append((m.start(), (v.end() if v else m.end())))
            if not metric or not v or not v.group("unit"):
                continue
            prev = _prev_word_before(sent, m.start())
            key = f"item.{iid}.new7" if metric == "new7" else f"item.{iid}.{'previous' if prev else 'current'}.{metric}"
            out.append(Claim(key, metric, v.group(0), unit_norm(v.group("unit")), location=f"{loc} '{name}' {m.group(0)}",
                             source=source, span=(base + v.start(), base + v.end())))
            if metric == "wear_users":
                t = re.match(r"\s*[\(（]\s*" + _PREV_WORDS + r"\s*[:：]?\s*", sent[v.end():])
                if t:
                    v2 = _value_at(sent, v.end() + t.end())
                    if v2 and unit_norm(v2.group("unit")) == "명":
                        out.append(Claim(f"item.{iid}.previous.wear_users", "wear_users", v2.group(0), "명",
                                         location=f"{loc} '{name}' 비교 기간 착용 사용자", source=source,
                                         span=(base + v2.start(), base + v2.end())))
                        used.append((v2.start(), v2.end()))
    return out


def _item_positions(sent: str, names: dict) -> list[tuple[int, int, str]]:
    """문장 안 아이템 이름 위치 (겹치면 긴 이름 우선)."""
    hits = sorted(((m.start(), m.end(), n) for n in names for m in re.finditer(re.escape(n), sent)),
                  key=lambda x: (x[0], -(x[1] - x[0])))
    out, last_end = [], -1
    for s0, e0, n in hits:
        if s0 >= last_end:
            out.append((s0, e0, n))
            last_end = e0
    return out


def _nearest_item(found, start: int, end: int, sent: str = "", reach: int = 15) -> str | None:
    """'N위' 에 해당하는 아이템: 'X가 1위'(바로 앞, 조사만 사이) → '1위 X'(바로 뒤) → 가까운 앞 순."""
    for s0, e0, n in found:
        if e0 <= start and re.fullmatch(r"\s*(?:\([^()]*\))?\s*(?:이|가|은|는|도|의|:)?\s*(?:인기\s?)?", sent[e0:start]):
            return n
    after = [(s0 - end, n) for s0, _, n in found if 0 <= s0 - end <= reach]
    if after:
        return min(after)[1]
    before = [(start - e0, n) for _, e0, n in found if 0 <= start - e0 <= reach]
    return min(before)[1] if before else None


def _rank_sentence(sent, base, names, loc, source, ctx) -> list[Claim]:
    out = []
    scope = "all" if re.search(r"전체\s?아이템|무료\s?(?:아이템\s?)?포함|기본\s?지급\s?포함", sent) else "paid"
    if re.search(r"비인기|하위", sent):
        return out
    found = _item_positions(sent, names)
    for m in re.finditer(r"(?:인기\s?)?(\d{1,2})\s?위", sent):
        rank = int(m.group(1))
        item = _nearest_item(found, m.start(), m.end(), sent)
        if item and ("인기" in sent or "순위" in sent or "TOP" in sent.upper()):
            out.append(Claim(f"rank.{scope}", "rank", m.group(0), location=f"{loc} 순위", source=source, kind="rank",
                             rank=rank, item_id=names[item], extra={"name": item}))
    if not out:
        m = re.search(r"가장\s?인기\s?(?:있는|많은|높은)?\s*(유료\s?)?(?:아이템|옷)", sent)
        item = _match_item(sent[m.end():], names) if m else None
        if item:
            out.append(Claim(f"rank.{scope}", "rank", "1위", location=f"{loc} 순위", source=source, kind="rank",
                             rank=1, item_id=names[item], extra={"name": item}))
    return out


def markdown_claims(text: str, ctx: dict, source: str = "draft") -> list[Claim]:
    """리포트 초안·답변 → Claim. ctx: period, compare_period, buckets, item_names, mode."""
    out: list[Claim] = []
    lines = text.splitlines()
    offsets, pos = [], 0
    for line in lines:
        offsets.append(pos)
        pos += len(line) + 1
    i, rank_ctx = 0, False
    while i < len(lines):
        line = lines[i]
        if line.lstrip().startswith("|"):
            block = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                block.append((i + 1, lines[i]))
                i += 1
            out.extend(_table_claims(block, {**ctx, "rank_scope": "paid"}, source))
            continue
        stripped = line.strip()
        if _PERIOD_LINE.match(_strip_md(stripped)):
            i += 1
            continue  # 기간 줄은 period 검사에서 따로 본다
        if re.match(r"^#{1,6}\s|^\*\*.*\*\*\s*:?\s*$|^[-*]\s+\*\*.+\*\*\s*:?\s*$", stripped):
            rank_ctx = bool(re.search(r"TOP|인기\s?(?:아이템|순위)|순위", stripped, re.I)) and not re.search(r"비인기", stripped)
        # 번호 목록 순위: '1. 산타 원피스 (set) — 착용 사용자 69명'
        nm = re.match(r"^\s*(\d{1,2})[.)]\s+(.*)$", line)
        body = _strip_md(nm.group(2)) if nm else _strip_md(re.sub(r"^\s*[-*+]\s+", "", line))
        body_off = offsets[i] + (line.index(nm.group(2)) if nm else 0)
        if nm and rank_ctx:
            item = _match_item(body.split("—")[0].split(":")[0], ctx.get("item_names", {}))
            if item:
                out.append(Claim("rank.paid", "rank", nm.group(1), location=f"{_src(source)} {i + 1}행 순위 목록",
                                 source=source, kind="rank", rank=int(nm.group(1)),
                                 item_id=ctx["item_names"][item], extra={"name": item}))
        out.extend(_prose_claims(body, body_off, i + 1, ctx, source))
        i += 1
    return out


def period_lines(text: str) -> list[tuple[int, str, list[str]]]:
    """맨 위 기간 줄: (행 번호, 종류, [날짜 범위...]). 종류 = 제안 대상 / 기간 / 비교."""
    out = []
    for n, line in enumerate(text.splitlines()[:12], 1):
        clean = _strip_md(line).strip()
        m = re.match(r"^\s*(제안\s?대상|분석\s?기간|기간)\s*[:：]", clean)
        if not m:
            continue
        ranges = re.findall(r"\d{4}-\d{1,3}-\d{1,3}\s*~\s*\d{4}-\d{1,3}-\d{1,3}", clean)
        out.append((n, m.group(1).replace(" ", ""), [re.sub(r"\s+", " ", r) for r in ranges]))
    return out


def interpretive(text: str) -> bool:
    """원인·해석이 섞인 답변인지 (숫자만 고쳐 쓰면 결론이 달라질 수 있는 답변)."""
    return bool(_INTERPRET.search(text))
