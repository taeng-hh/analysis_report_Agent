"""Rule checks grounded in a CSV reference; optional semantic AI review."""
from __future__ import annotations
import json
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Callable
from .runtime import (InputContractError, ResponseContractError, ReviewFailure,
                      bounded_call, digest, execution_error, failed_result)

from .weekly import (LABELS, UNITS, SMALL, PRIVATE, UNAVAILABLE, analysis_cells, draft_cells,
                     expected_value, private_groups, review_analysis, review_context)

PII = {
    "이메일": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "휴대전화": re.compile(r"(?<!\d)01[016789]-?\d{3,4}-?\d{4}(?!\d)"),
    "주민등록번호": re.compile(r"(?<!\d)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])-?[1-8]\d{6}(?!\d)"),
    "카드번호": re.compile(r"(?<!\d)\d{4}(?:-?\d{4}){3}(?!\d)"),
    "사용자 ID": re.compile(r"\buser_\d+\b"),
    "IPv4 주소": re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    "API 비밀값": re.compile(r"\b(?:AQ\.[A-Za-z0-9_-]{30,}|AIza[A-Za-z0-9_-]{30,}|sk-[A-Za-z0-9_-]{16,})\b"),
}
RULE_SECTIONS = ["VC-01", "VC-02", "VC-03", "VC-04", "VC-05", "VC-06", "VC-07"]


def redact(text: str) -> str:
    for label, pattern in PII.items():
        text = pattern.sub(f"[{label} 삭제]", text)
    return text


def has_pii(value) -> list[str]:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return [label for label, pattern in PII.items() if pattern.search(text)]


@dataclass
class Issue:
    rule_id: str
    area: str
    location: str
    message: str
    fix: str
    route: str = "revise"
    expected: object = None
    actual: object = None

    def feedback(self) -> str:
        return redact(f"[{self.rule_id}] {self.location} — {self.message} — {self.fix}")


def observations(draft):
    """Legacy numeric observation interface used by callers."""
    found = []
    for cell in draft_cells(draft):
        value, unit = cell.parsed()
        if value is not None:
            found.append((cell.key, value, unit or cell.declared_unit, cell.location))
    return found


def _period_issues(draft, reference, sources):
    pattern = r"(\d{4}-\d\d-\d\d\s*~\s*\d{4}-\d\d-\d\d)"
    clean = draft.replace("**", "")
    for field, heading in (("period", r"(?m)^\s*(?:보고서\s*)?기간"),
                           ("compare_period", r"비교(?:\s*기간)?")):
        expected = str(reference.get(field, "")).replace(" ", "")
        for name, source in sources:
            if source.get(field) and str(source[field]).replace(" ", "") != expected:
                yield Issue("VC-01-3", "원본 기간", f"{name}.{field}", "분석 실행과 기준 기간 불일치",
                            "같은 기간의 CSV와 분석 결과를 전달", "need_data")
        for match in re.finditer(heading + r"\s*[:：]\s*" + pattern, clean):
            if match[1].replace(" ", "") != expected:
                yield Issue("VC-01-3", "기간", "보고서 기간", "원본과 보고서 기간 불일치",
                            str(reference.get(field, "")), expected=reference.get(field), actual=match[1])


def _weekly_checks(draft, analysis, reference, request, issues, checks):
    cells = list(draft_cells(draft))
    if not any(c.key == "revenue" and c.period == "current" for c in cells):
        issues.append(Issue("VC-04-2", "가독성", "매출 분석", "대조할 이번 기간 총매출 표기가 없음",
                            "총매출을 지표 표 또는 이름과 값으로 명시"))
    cells.extend(analysis_cells(analysis))
    small = private_groups(reference)
    disclosed = SMALL.search(draft) or SMALL.search(request)
    derived = any(PRIVATE in line and re.search(r"[\d,]+(?:\.\d+)?\s*(?:원|%|회|건)", line)
                  for line in (draft + "\n" + request).splitlines())
    bare_counts = any(c.unit == "명" and c.parsed()[0] in (1, 2, 3, 4) for c in cells)
    private = small or disclosed or derived or bare_counts
    if private:
        issues.append(Issue("VC-05-3", "개인정보", "소수 인원 집계",
                            "소수 집단의 수치 또는 역산 가능한 지표가 포함될 수 있음",
                            "인원과 관련 지표를 함께 가리거나 더 큰 집단으로 합쳐 재검토",
                            "need_data" if small else "revise"))
    for period in ("current", "previous"):
        metrics = reference.get(period, {})
        if metrics.get("active_users") in (0, None):
            issues.append(Issue("VC-01-8", "원본 누락", period, "활동 기록이 없어 활성 인원과 전환율 확인 불가",
                                "해당 기간의 세션 수집 여부 확인", "need_data"))
    if private:
        return
    for cell in cells:
        expected = expected_value(cell, reference)
        actual, unit = cell.parsed()
        if expected is None and (str(cell.value).strip() in UNAVAILABLE or cell.value is None):
            continue
        if actual is None or expected is None or actual != Decimal(str(expected)):
            issues.append(Issue("VC-01-1", "수치", cell.location,
                                f"{LABELS[cell.key][0]}이 독립 집계와 다르거나 표기를 읽을 수 없음",
                                f"{expected:,}{cell.unit}로 수정" if expected is not None else "계산 불가로 표기",
                                expected=expected, actual=float(actual) if actual is not None else None))
        if ((cell.declared_unit and cell.declared_unit != UNITS[cell.key])
                or (unit and unit.lower() != cell.unit.lower())
                or (cell.period == "delta" and actual is not None and not unit)):
            issues.append(Issue("VC-02-9", "논리", cell.location, f"{LABELS[cell.key][0]} 단위 오류",
                                f"{cell.unit} 단위로 표시", expected=cell.unit, actual=unit or cell.declared_unit))
        checks.append({"check": cell.key, "period": cell.period, "location": cell.location,
                       "expected": expected, "observed": float(actual) if actual is not None else None})


def _validated_ai_result(result) -> dict:
    from .semantic import known_rule_ids
    if (not isinstance(result, dict) or type(result.get("passed")) is not bool
            or not isinstance(result.get("issues"), list) or len(result["issues"]) > 30):
        raise ResponseContractError("AI 응답 형식 오류")
    if SMALL.search(json.dumps(result, ensure_ascii=False)):
        raise ResponseContractError("AI 응답에 소수 인원 노출")
    required = ("rule_id", "area", "location", "message", "fix")
    for item in result["issues"]:
        if not isinstance(item, dict) or item.get("route") not in ("revise", "need_data"):
            raise ResponseContractError("AI 응답 경로 오류")
        if any(not isinstance(item.get(k), str) or not item[k].strip() for k in required):
            raise ResponseContractError("AI 응답 필드 오류")
        if (not re.fullmatch(r"(?:VC|BL)-\d{2}(?:-\d+)?", item["rule_id"])
                or item["rule_id"] not in known_rule_ids()):
            raise ResponseContractError("AI 응답 기준 ID 오류")
    if result["passed"] != (len(result["issues"]) == 0):
        raise ResponseContractError("AI 응답 판정과 오류 목록 모순")
    expected_route = "pass" if result["passed"] else (
        "need_data" if any(i["route"] == "need_data" for i in result["issues"]) else "revise")
    if "route" in result and result["route"] != expected_route:
        raise ResponseContractError("AI 응답 route와 passed 모순")
    return result


def _verify_report(draft: str, reference: dict, *, analysis: dict | None = None,
                   internal_data: dict | None = None, external_data: dict | None = None,
                   request: str = "", use_ai: bool = False, ai_reviewer: Callable | None = None,
                   requested_period=None, max_ai_attempts: int = 1) -> dict:
    issues: list[Issue] = []
    checks: list[dict] = []
    analysis = analysis or {}
    source_pii = (has_pii(reference) + has_pii(analysis) + has_pii(internal_data or {})
                  + has_pii(external_data or {}) + has_pii(request))
    if source_pii:
        issues.append(Issue("VC-05", "개인정보", "입력 데이터", "원본 또는 분석 입력에 개인정보 패턴 포함",
                            "개인정보를 제거한 집계값을 다시 전달", "need_data"))
    for label in has_pii(draft):
        issues.append(Issue("VC-05-1", "개인정보", "초안", f"{label} 패턴 검출",
                            "해당 식별자를 삭제하고 집계 통계로 표현"))
    current = reference.get("current", {})
    if not isinstance(current, dict) or current.get("revenue") is None or not reference.get("period"):
        issues.append(Issue("VC-01-8", "원본 누락", "기준 데이터", reference.get("missing_reason", "매출 또는 분석 기간이 없음"),
                            "동일 실행의 원본 CSV로 기준값 생성", "need_data"))
    else:
        _weekly_checks(draft, analysis, reference, request, issues, checks)
        revenue = analysis.get("revenue")
        shares = revenue.get("product_type_share_this") if isinstance(revenue, dict) else None
        if isinstance(shares, dict) and shares:
            weights = [r.get("비중(%)") if isinstance(r, dict) else None for r in shares.values()]
            if all(type(weight) in (int, float) for weight in weights):
                total = sum(Decimal(str(weight)) for weight in weights)
                if total > 100 + len(weights) * Decimal("0.05"):
                    issues.append(Issue("VC-01-1", "수치", "analysis.revenue.product_type_share_this",
                                        "상품 유형별 매출 비중의 합이 반올림 오차를 넘어 100%를 초과",
                                        "상품별 매출과 총매출에 같은 환불 기준을 적용해 다시 계산"))
        issues.extend(_period_issues(draft, reference, (("analysis", analysis), ("internal_data", internal_data or {}),
                                                        ("request", requested_period or {}))))
        ranking = reference.get("rankings", {})
        for match in re.finditer(r"인기\s*1위\s*(?:\((전체|유료)\))?\s*[:：]\s*([^\n|]+)", draft):
            scope = "all" if match.group(1) == "전체" else "paid"
            candidates = ranking.get(scope, [])
            if not candidates:
                issues.append(Issue("VC-01-8", "원본 누락", "인기 아이템", "순위를 확인할 집계값 없음",
                                    "착용 사용자 수·횟수 집계 필요", "need_data"))
            elif match.group(2).strip() != candidates[0]["name"]:
                issues.append(Issue("VC-02-3", "아이템 순위", "인기 1위", "착용 사용자 수 기준 순위와 불일치",
                                    f"{candidates[0]['name']}로 수정 (BL-04-5)",
                                    expected=candidates[0]["name"], actual=None if SMALL.search(match.group(2)) else match.group(2).strip()))
            checks.append({"check": "top_item", "scope": scope})

    known_sources = {row.get("url"): row for row in reference.get("external", [])
                     if row.get("url") and row.get("source")}
    for url in re.findall(r"https?://[^\s<>|)\]]+", draft):
        url = url.rstrip(".,，")
        if url not in known_sources:
            issues.append(Issue("VC-01-5", "출처", "외부 자료", "입력 자료에서 확인되지 않은 URL",
                                "입력에 있는 출처로 교체하거나 해당 주장을 제거"))
    for line in draft.splitlines():
        if "외부근거:" not in line and "외부 근거:" not in line:
            continue
        links = re.findall(r"https?://[^\s<>|)\]]+", line)
        valid = [known_sources[u.rstrip(".,，")] for u in links if u.rstrip(".,，") in known_sources]
        if not valid:
            issues.append(Issue("VC-01-5", "출처", "외부근거", "제공된 자료로 확인할 출처가 없음",
                                "근거 자료를 연결하거나 주장을 삭제"))
        else:
            if all(r.get("grade") == "C" for r in valid):
                issues.append(Issue("VC-01-7", "출처", "외부근거", "C등급 출처만 단독 사용",
                                    "A/B등급 근거를 함께 제공"))
            positive_line = line.replace("현재 유행으로 단정하지 않음", "")
            if any(w in positive_line for w in ("최신", "현재 유행", "요즘 유행")):
                from datetime import date
                for row in valid:
                    try:
                        age = (date.fromisoformat(reference["as_of"]) - date.fromisoformat(row["published"])).days
                    except (KeyError, ValueError):
                        age = None
                    if age is None or age < 0 or age > 30:
                        issues.append(Issue("VC-01-9", "출처", "외부근거", "시점이 확인되지 않거나 오래된 자료를 최신으로 표현",
                                            "게시일을 확인하고 과거 자료 또는 날짜 미상으로 구분"))
    if not draft.strip():
        issues.append(Issue("VC-04-1", "가독성", "초안", "보고서가 비어 있음", "초안 작성 후 검증"))
    if "[사내 한정]" not in draft:
        issues.append(Issue("VC-03-1", "보안", "보고서 상단", "내부 실적의 공유 범위 표시 누락", "[사내 한정] 표시"))
    if any(token in draft for token in ("반드시 매출 상승", "100% 효과", "무조건 성공")):
        issues.append(Issue("VC-03-7", "보안", "운영 제안", "확정적 성과를 보장하는 표현",
                            "근거에 맞춰 기대 효과와 한계로 표현"))
    checks.extend([{"check": "pii_patterns", "types": list(PII)},
                   {"check": "source_membership", "known_sources": len(known_sources)}])

    ai_status = "not_requested"
    ai_rules = []
    ai_attempts = 0
    rules_passed = not issues
    if use_ai:
        if issues:
            ai_status = "skipped_due_to_rule_errors"
        else:
            try:
                if ai_reviewer is None:
                    from .semantic import review
                    ai_reviewer = review
                result, ai_attempts = bounded_call(
                    lambda: _validated_ai_result(ai_reviewer(draft, review_context(reference), review_analysis(analysis), request)),
                    stage="ai_review", max_attempts=max_ai_attempts)
                for item in result["issues"]:
                    required = ("rule_id", "area", "location", "message", "fix")
                    issues.append(Issue(**{k: redact(item[k]) for k in required}, route=item["route"]))
                ai_status = "completed"
                ai_rules = RULE_SECTIONS
            except ReviewFailure as exc:
                failure = failed_result(exc.detail, draft=draft, checks=checks)
                failure["rule_checks_passed"] = rules_passed
                return failure
            except Exception as exc:
                failure = failed_result(execution_error(exc, "ai_review"), draft=draft, checks=checks)
                failure["rule_checks_passed"] = rules_passed
                return failure

    unique = {}
    for issue in issues:
        unique.setdefault((issue.rule_id, issue.location, issue.message, str(issue.actual)), issue)
    issues = list(unique.values())
    route = "need_data" if any(i.route == "need_data" for i in issues) else "revise" if issues else "pass"
    missing_data = [{"source": "external" if i.area == "출처" else "internal", "item": i.message,
                     "period": reference.get("period", ""), "reason": i.fix}
                    for i in issues if i.route == "need_data"]
    return {
        "passed": route == "pass", "route": route, "feedback": [i.feedback() for i in issues],
        "rule_checks_passed": rules_passed,
        "issues": [{k: redact(v) if isinstance(v, str) else v for k, v in asdict(i).items()}
                   for i in issues], "checks": checks,
        "scope": "rules_and_ai" if ai_status == "completed" else "rules_only",
        "ai_status": ai_status, "ai_rule_sections": ai_rules,
        "ai_attempts": ai_attempts,
        "full_automated_verification": ai_status == "completed" and route == "pass",
        "verification_status": "passed" if route == "pass" and ai_status == "completed" else
                               "rules_passed" if route == "pass" else "data_required" if route == "need_data" else "revision_required",
        "next_action": "operator_confirmation" if route == "pass" else "provide_data" if route == "need_data" else "revise_report",
        "human_review": "pending", "human_review_required": True,
        "missing_data": missing_data, "execution_failure": None,
        "draft_sha256": digest(draft), "reference_sha256": digest(reference),
        "run_id": uuid.uuid4().hex,
        "checked_at": datetime.now(timezone(timedelta(hours=9))).isoformat(),
        "coverage_note": "코드 검사는 지정된 지표 표기·순위·URL·식별자 패턴에 한정됩니다. 자유 문장의 모든 사실·논리는 AI와 사람이 확인해야 합니다.",
    }


def verify_report(draft, reference, *, analysis=None, internal_data=None, external_data=None,
                  request="", use_ai=False, ai_reviewer=None, max_ai_attempts=1, requested_period=None) -> dict:
    """Never promote missing input or an execution error to a successful check."""
    try:
        if not isinstance(draft, str):
            raise InputContractError("분석 보고서 문자열이 없습니다.")
        if not draft.strip():
            return failed_result({"stage": "analysis_output", "code": "missing_output", "retryable": False,
                                  "attempts": 1, "exception_type": None, "http_status": None})
        if not isinstance(reference, dict):
            raise InputContractError("기준 데이터는 객체여야 합니다.")
        period = reference.get("period")
        if period:
            start, end = (date.fromisoformat(p.strip()) for p in period.split("~"))
            if end < start:
                raise InputContractError("분석 기간 오류")
            if (end - start).days + 1 >= 14:
                result = failed_result({"stage": "input_validation", "code": "unsupported_scope"}, draft=draft)
                reason = "14일 이상 보고서는 장기 지표를 운영자가 확인해야 합니다."
                result.update(verification_status="unsupported_scope", execution_failure=None,
                              feedback=[reason], handoff_reason=reason, reference_sha256=digest(reference))
                result["issues"][0].update(area="지원 범위", message=reason, fix="장기 지표를 직접 검수")
                return result
        for value in (analysis, internal_data, external_data, requested_period):
            if value is not None and not isinstance(value, dict):
                raise InputContractError("분석·집계 입력은 객체여야 합니다.")
        if not isinstance(request, str) or type(use_ai) is not bool:
            raise InputContractError("요청 또는 AI 설정 형식 오류")
        if "current" in reference and not isinstance(reference["current"], dict):
            raise InputContractError("기준 집계 형식 오류")
        if not isinstance(reference.get("external", []), list) or any(
                not isinstance(row, dict) for row in reference.get("external", [])):
            raise InputContractError("외부 자료 목록 형식 오류")
        revenue = (analysis or {}).get("revenue")
        if isinstance(revenue, dict) and (not isinstance(revenue.get("table", []), list) or any(
                not isinstance(row, dict) for row in revenue.get("table", []))):
            raise InputContractError("분석 지표 표 형식 오류")
        if type(max_ai_attempts) is not int or not 1 <= max_ai_attempts <= 3:
            raise InputContractError("허용된 재시도 범위가 아닙니다.")
        # Reject NaN/Infinity and non-JSON values before any numeric comparisons or AI call.
        json.dumps([reference, analysis, internal_data, external_data], allow_nan=False)
    except Exception as exc:
        return failed_result(execution_error(InputContractError(), "input_validation"), draft=draft)
    try:
        return _verify_report(draft, reference, analysis=analysis, internal_data=internal_data,
                              external_data=external_data, request=request, use_ai=use_ai,
                              ai_reviewer=ai_reviewer, max_ai_attempts=max_ai_attempts, requested_period=requested_period)
    except Exception as exc:
        return failed_result(execution_error(exc, "rule_checks"), draft=draft)


def verify_state(state, reference, **options):
    if not isinstance(state, dict):
        state = {}
    requested = {}
    for field, start, end in (("period", "period_start", "period_end"),
                              ("compare_period", "compare_start", "compare_end")):
        if state.get(start) or state.get(end):
            requested[field] = f"{state.get(start)} ~ {state.get(end)}"
    return verify_report(state.get("draft"), reference, analysis=state.get("analysis", {}),
                         internal_data=state.get("internal_data", {}), external_data=state.get("external_data", {}),
                         request=state.get("request", ""), requested_period=requested, **options)


def make_verifier(reference: dict, *, use_ai: bool = True, max_revisions: int = 3,
                  allow_data_collection: bool = False, ai_reviewer=None):
    """Node for the team's demo/date graphs, which already support human_review."""
    if type(max_revisions) is not int or max_revisions < 1:
        raise ValueError("max_revisions는 양수여야 합니다.")
    def verify(state: dict) -> dict:
        if not isinstance(state, dict):
            state = {}
        previous = state.get("revision_count", 0)
        log = state.get("request_log", [])
        valid_meta = type(previous) is int and previous >= 0 and isinstance(log, list)
        count = min(previous + 1, max_revisions) if valid_meta else 1
        if not valid_meta or previous >= max_revisions:
            detail = ({"stage": "verification_entry", "code": "revision_limit", "retryable": False,
                       "attempts": 0, "exception_type": None, "http_status": None} if valid_meta
                      else execution_error(InputContractError(), "verification_entry"))
            result = failed_result(detail, draft=state.get("draft", ""))
            result["handoff_reason"] = "재작성 한도 도달" if valid_meta else "실행 상태 형식 오류"
        else:
            result = verify_state(state, reference, use_ai=use_ai, ai_reviewer=ai_reviewer)
        unavailable = any(done.get("status") == "수집 불가" and
                          done.get("source") == req.get("source") and done.get("item") == req.get("item")
                          for done in (log if isinstance(log, list) else []) if isinstance(done, dict)
                          for req in result["missing_data"])
        if result["route"] != "human_review" and ((count >= max_revisions and result["route"] != "pass")
                or (result["route"] == "need_data" and (not allow_data_collection or unavailable))
                or (result["route"] == "pass" and not result["full_automated_verification"])):
            reason = ("AI 검토 미완료 · 코드 검사만 완료" if result["route"] == "pass" else
                      "고정 샘플에서 필요한 데이터 보완 불가" if result["route"] == "need_data" else
                      "재작성 한도 도달")
            result = {**result, "passed": False, "route": "human_review", "next_action": "operator_review",
                      "verification_status": "human_review_required", "handoff_reason": reason}
        handoff = result["route"] == "human_review"
        return {"verification": result, "revision_count": count,
                "data_requests": result["missing_data"] if result["route"] == "need_data" else [],
                "needs_human_review": handoff,
                "review_reasons": result["feedback"] or ([result.get("handoff_reason", "운영자 확인 필요")] if handoff else [])}
    return verify


def safe_finalize(state: dict) -> dict:
    """Even a forced graph exit never publishes a failed draft."""
    if not isinstance(state, dict):
        state = {}
    verification = state.get("verification", {})
    if not isinstance(verification, dict):
        verification = {}
    draft = state.get("draft", "")
    if (verification.get("passed") is not True or verification.get("route") != "pass"
            or not verification.get("full_automated_verification") or not isinstance(draft, str)
            or verification.get("draft_sha256") != digest(draft) or has_pii(draft)):
        return {"final_report": "# 검증 미완료 · 운영자 확인 필요\n\n초안은 최종 보고서로 확정하지 않았습니다.\n"}
    return {"final_report": "[운영자 확인 대기]\n\n" + draft}
