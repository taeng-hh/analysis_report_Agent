"""Read weekly KPI claims using the column headings in the team report."""
import re
from dataclasses import dataclass
from decimal import Decimal

from .reference import change, rounded

LABELS = {
    "revenue": ("총매출", "순매출"), "refund_count": ("환불 건수",),
    "refund_amount": ("환불 금액",), "payment_count": ("결제 건수",),
    "paying_users": ("결제 사용자 수",), "active_users": ("활성 사용자 수",),
    "arppu": ("ARPPU",), "conversion_pct": ("결제 전환율",),
    "revenue_change_pct": ("매출 증감률",),
}
UNITS = {"revenue": "원", "refund_count": "건", "refund_amount": "원", "payment_count": "건",
         "paying_users": "명", "active_users": "명", "arppu": "원", "conversion_pct": "%",
         "revenue_change_pct": "%"}
COLUMNS = {"이번 기간": "current", "비교 기간": "previous", "증감": "delta"}
NUMBER = re.compile(r"([+\-−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(억|만|천)?\s*(%p|%|원|명|건)?", re.I)
LABEL = re.compile(r"(.+?)(?:\s*\(([^()]*)\))?$")
KEYS = {name.casefold(): key for key, names in LABELS.items() for name in names}
SMALL = re.compile(r"(?<![\d.,])[1-4]\s*명(?!\s*(?:이상|미만|이하|초과))")
PRIVATE = "5명 미만"
UNAVAILABLE = {"-", "—", "비교 불가", "계산 불가", "N/A", "자료 없음"}


@dataclass
class Cell:
    key: str
    period: str
    value: object
    declared_unit: str
    location: str

    def parsed(self):
        raw = str(self.value).strip().removeprefix("(").removesuffix(")").strip()
        match = NUMBER.fullmatch(raw)
        if not match:
            return None, ""
        scale = {None: 1, "천": 1000, "만": 10000, "억": 100000000}[match[2]]
        return Decimal(match[1].replace(",", "").replace("−", "-")) * scale, match[3] or ""

    @property
    def unit(self):
        if self.period == "delta":
            return "%p" if self.key == "conversion_pct" else "%"
        return UNITS[self.key]


def table_cells(label, values, location):
    match = LABEL.fullmatch(str(label).strip())
    key = KEYS.get(match[1].strip().casefold()) if match else None
    if key:
        for heading, value in values:
            if heading in COLUMNS:
                yield Cell(key, COLUMNS[heading], value, match[2] or "", f"{location} {heading}")


def draft_cells(draft):
    headings = []
    for n, line in enumerate(draft.replace("**", "").replace(chr(96), "").splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("|"):
            fields = [s.strip() for s in stripped.strip("|").split("|")]
            if fields[0] == "지표":
                headings = fields[1:]
            elif len(fields) > 1:
                columns = headings or ["이번 기간"]
                yield from table_cells(fields[0], zip(columns, fields[1:] + [""] * len(columns)), f"초안 표 {n}행")
            continue
        headings = []
        for name, key in {**KEYS, "전주 매출": "revenue"}.items():
            pattern = re.escape(name) + r"(?:\s*\([^)]*\))?\s*[:：]\s*"
            for label in re.finditer(pattern, line, re.I):
                value = NUMBER.match(line[label.end():])
                if value:
                    period = "previous" if name == "전주 매출" else "current"
                    yield Cell(key, period, value[0], "", f"초안 {n}행")


def analysis_cells(analysis):
    for key in LABELS:
        if key in analysis and not isinstance(analysis[key], dict):
            yield Cell(key, "current", analysis[key], "", f"analysis.{key}")
    revenue = analysis.get("revenue")
    if isinstance(revenue, dict):
        if "revenue_change_pct" in revenue:
            yield Cell("revenue_change_pct", "current", revenue["revenue_change_pct"], "", "analysis.revenue.revenue_change_pct")
        for n, row in enumerate(revenue.get("table", []), 1):
            yield from table_cells(row.get("지표"), row.items(), f"analysis.revenue.table[{n}]")


def expected_value(cell, reference):
    if cell.key == "revenue_change_pct":
        return reference.get(cell.key)
    if cell.period != "delta":
        return reference.get(cell.period, {}).get(cell.key)
    current = reference["current"].get(cell.key)
    previous = reference.get("previous", {}).get(cell.key)
    if current is None or previous is None:
        return None
    if cell.key == "conversion_pct":
        return rounded(Decimal(str(current)) - Decimal(str(previous)))
    return change(current, previous)


def private_groups(reference):
    return any(isinstance(n, (int, float)) and 0 < n < 5 for period in ("current", "previous")
               for key in ("paying_users", "active_users") for n in [reference.get(period, {}).get(key)])


def review_analysis(analysis):
    """Share only the weekly numeric claims that passed the deterministic checks."""
    checked = []
    for cell in analysis_cells(analysis):
        value, unit = cell.parsed()
        if value is not None:
            checked.append({"metric": cell.key, "period": cell.period, "value": float(value),
                            "unit": unit or cell.unit})
    return {"checked_metrics": checked} if checked else {}


def review_context(reference):
    """Only independently checked aggregates and publishable ranking cells go to the model."""
    result = {key: reference[key] for key in ("period", "compare_period", "as_of", "dataset", "policy",
              "revenue_change_pct") if key in reference}
    result["external"] = []
    for row in reference.get("external", []):
        source = {key: row[key] for key in ("id", "kind", "name", "source", "url", "grade", "published", "content")
                  if key in row}
        if not any(SMALL.search(str(value)) or PRIVATE in str(value) for value in source.values()):
            result["external"].append(source)
    for period in ("current", "previous"):
        result[period] = {k: v for k, v in reference.get(period, {}).items() if k in LABELS}
    result["rankings"] = {
        scope: [{k: row[k] for k in ("item_id", "name", "wear_users", "wear_count") if k in row}
                for row in rows if row.get("wear_users", 0) >= 5]
        for scope, rows in reference.get("rankings", {}).items()
    }
    return result
