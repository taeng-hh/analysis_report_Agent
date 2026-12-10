"""LLM 프롬프트에 넣는 분석 결과(JSON)의 토큰을 줄인다. 내용(값)은 바꾸지 않는다.

1) 공백 제거: 들여쓰기·줄바꿈 없이 직렬화 (separators=(",", ":"))
2) 표 압축: 같은 형태의 dict 목록은 {"columns": [...], "rows": [[...], ...]} 로 바꿔
   행마다 반복되던 긴 키(예: "착용 사용자 수(명)")를 한 번만 쓴다
3) 검증용 축소(select_for_verify): 표의 행 중 초안에 언급된 행만 남긴다.
   단일 값(기간·판정·증감률 등)은 그대로 두어 필수 항목 누락 검사에 쓰이게 한다.
"""
import json
import re
from typing import Any

MIN_TABLE_ROWS = 2  # 1행짜리 목록은 표로 바꿔도 이득이 없어 그대로 둔다


def _is_table(value: Any) -> bool:
    return (isinstance(value, list) and len(value) >= MIN_TABLE_ROWS
            and all(isinstance(r, dict) for r in value))


def _to_table(rows: list[dict]) -> dict:
    columns: list[str] = []
    for r in rows:
        columns += [k for k in r if k not in columns]
    return {"columns": columns, "rows": [[compact(r.get(c)) for c in columns] for r in rows]}


def compact(obj: Any) -> Any:
    """dict 목록을 표 형태로 바꾼 구조를 반환 (재귀)."""
    if _is_table(obj):
        return _to_table(obj)
    if isinstance(obj, dict):
        return {k: compact(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [compact(v) for v in obj]
    return obj


def to_prompt_json(obj: Any) -> str:
    """프롬프트용 직렬화: 표 압축 + 공백 제거."""
    return json.dumps(compact(obj), ensure_ascii=False, separators=(",", ":"), default=str)


# ── 검증용 축소 ────────────────────────────────────────────────────────────
def _norm(text: str) -> str:
    return re.sub(r"[\s,]", "", text)


def _number_forms(n: float) -> set[str]:
    """초안에 쓰였을 수 있는 숫자 표기 (쉼표 유무는 _norm 이 처리)."""
    if isinstance(n, bool):
        return set()
    if float(n).is_integer():
        n = int(n)
        return {str(n)} if abs(n) >= 10 else set()  # 한 자리 수는 어디에나 나와 판단 근거가 안 됨
    return {str(n), f"{n:.1f}"}


def _cell_forms(value: Any) -> set[str]:
    if isinstance(value, str):
        v = _norm(value)
        return {v} if len(v) >= 2 else set()
    if isinstance(value, (int, float)):
        return _number_forms(value)
    if isinstance(value, list):
        return set().union(*(_cell_forms(v) for v in value)) if value else set()
    return set()


def _row_mentioned(row: dict, draft: str) -> bool:
    return any(form in draft for v in row.values() for form in _cell_forms(v))


def _filter(obj: Any, draft: str, stats: list[int]) -> Any:
    if _is_table(obj):
        kept = [r for r in obj if _row_mentioned(r, draft)]
        stats[0] += len(obj)
        stats[1] += len(kept)
        return kept
    if isinstance(obj, dict):
        return {k: _filter(v, draft, stats) for k, v in obj.items()}
    return obj


def select_for_verify(analysis: dict, draft: str) -> tuple[dict, str]:
    """초안에 언급된 표 행만 남긴 분석 결과와 요약 메모를 반환.
    초안에 없는 행은 사실 대조 대상이 아니므로 빼고, 단일 값은 모두 유지한다."""
    stats = [0, 0]  # [전체 행, 남긴 행]
    selected = _filter(analysis, _norm(draft), stats)
    note = (f"표 형태 데이터 {stats[0]}행 중 초안에 언급된 {stats[1]}행만 포함 "
            "(기간·판정·증감률 등 단일 값은 전부 포함)")
    return selected, note
