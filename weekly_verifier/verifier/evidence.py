"""Reproducible offline evidence. Injected model replies are always labeled mock."""
from __future__ import annotations

import html
import importlib.util
import json
import sys
import time
from pathlib import Path

from .core import make_verifier, verify_report
from .demo import fixture_cases, normal_draft, write_json
from .reference import DEFAULT_DATA, build_reference
from .supervisor import supervise_analysis, supervise_verification


class SimulatedAPIError(Exception):
    def __init__(self, status_code: int):
        super().__init__("SIMULATED_SECRET_DO_NOT_RECORD")
        self.status_code = status_code


def generate_evidence(output: Path, data_dir: Path = DEFAULT_DATA) -> dict:
    reference = build_reference(data_dir)
    draft = normal_draft(reference)
    rows = []

    def record(name, purpose, actual, *, route, code=None, rules=()):
        observed_rules = {i["rule_id"] for i in actual.get("issues", [])}
        failure = actual.get("execution_failure") or {}
        matched = actual["route"] == route and set(rules) <= observed_rules
        if code is not None:
            matched = matched and failure.get("code") == code
        rows.append({"case": name, "purpose": purpose, "expected_route": route,
                     "expected_code": code, "matched": matched, "result": actual})

    for case in fixture_cases(reference):
        result = verify_report(case["draft"], case.get("reference_override", reference))
        record(case["id"], case["description"], result, route=case["expected_route"],
               rules=case.get("required_rules", []))

    for code in (400, 401, 403, 404, 429, 503):
        def fail(*args, status=code):
            raise SimulatedAPIError(status)
        expected = {400: "invalid_request", 401: "authentication_error", 403: "authentication_error",
                    404: "model_not_found", 429: "rate_limited", 503: "service_unavailable"}[code]
        record(f"api_{code}", f"모의 API {code} 오류. 실제 API 호출 없음.",
               verify_report(draft, reference, use_ai=True, ai_reviewer=fail), route="human_review", code=expected)

    def timed_out(*args):
        raise TimeoutError("SIMULATED_SECRET_DO_NOT_RECORD")
    record("verifier_timeout", "검증 AI 시간 초과를 모의 주입",
           verify_report(draft, reference, use_ai=True, ai_reviewer=timed_out), route="human_review", code="timeout")
    invalid = lambda *args: {"passed": False, "issues": []}
    record("invalid_ai_response", "AI가 실패라고 하면서 오류는 없다고 응답하는 모순",
           verify_report(draft, reference, use_ai=True, ai_reviewer=invalid),
           route="human_review", code="invalid_ai_response")
    record("missing_draft", "분석 결과가 없는 입력",
           verify_report(None, reference), route="human_review", code="invalid_input")
    record("invalid_analysis", "분석 JSON 표의 행 형식이 깨짐",
           verify_report(draft, reference, analysis={"revenue": {"table": [None]}}),
           route="human_review", code="invalid_input")

    invalid_worker = supervise_analysis([sys.executable, "-c", "print('not json')"], reference, timeout=10)
    record("analysis_invalid_json", "실제 자식 프로세스가 잘못된 JSON을 출력", invalid_worker,
           route="human_review", code="invalid_output")
    record("analysis_no_output", "실제 자식 프로세스가 결과 없이 종료",
           supervise_analysis([sys.executable, "-c", "pass"], reference, timeout=10),
           route="human_review", code="missing_output")
    record("analysis_process_failed", "실제 자식 프로세스가 비정상 종료 (종료 코드 7)",
           supervise_analysis([sys.executable, "-c", "raise SystemExit(7)"], reference, timeout=10),
           route="human_review", code="process_failed")
    start = time.monotonic()
    stopped = supervise_analysis([sys.executable, "-c", "import time; time.sleep(5)"], reference, timeout=0.3)
    stopped["elapsed_seconds"] = round(time.monotonic() - start, 3)
    record("analysis_hung", "실제 자식 프로세스의 시간 한도 초과·중단", stopped,
           route="human_review", code="timeout")
    record("verification_hung", "검증 작업도 실제 프로세스 시간 한도로 중단",
           supervise_verification([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.3),
           route="human_review", code="timeout")

    mock_ok = lambda *args: {"passed": True, "issues": []}
    capped = make_verifier(reference, use_ai=True, max_revisions=3, ai_reviewer=mock_ok)(
        {"draft": draft, "analysis": {}, "revision_count": 3})["verification"]
    record("revision_limit", "횟수를 다 쓴 뒤에는 AI를 다시 호출하지 않음", capped, route="human_review")
    corrected_analysis = verify_report(draft, reference, analysis={"revenue": 12345})
    record("wrong_analysis_json", "초안 숫자가 맞아도 분석 JSON의 계산 오류를 잡음", corrected_analysis,
           route="revise", rules=["VC-01-1"])

    comparison = []
    before_path = Path(__file__).resolve().parents[1] / "review_20261212/before/verifier/core.py"
    if before_path.exists():
        spec = importlib.util.spec_from_file_location("_verifier_before_review", before_path)
        before = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = before
        spec.loader.exec_module(before)
        cases = [("missing_draft", {"draft": None}),
                 ("invalid_analysis", {"analysis": {"revenue": {"table": [None]}}}),
                 ("invalid_reference", {"reference": None}),
                 ("verifier_timeout", {"use_ai": True, "ai_reviewer": timed_out})]
        for name, changed in cases:
            args = {"draft": draft, "reference": reference, **changed}
            try:
                old = before.verify_report(**args)
                previous = {"route": old["route"], "ai_status": old["ai_status"]}
            except Exception as exc:
                previous = {"uncaught_exception": type(exc).__name__}
            new = verify_report(**args)
            comparison.append({"case": name, "before": previous,
                               "after": {"route": new["route"], "failure": new.get("execution_failure")}})
    result = {"real_ai_api_called": False, "model_evidence": "fault-injection test doubles, not live model accuracy",
              "total": len(rows), "matched": sum(r["matched"] for r in rows), "cases": rows,
              "before_after": comparison, "operator_approved": False}
    output.mkdir(parents=True, exist_ok=True)
    team_audits = []
    for filename in ("team_demo_test.json", "team_date_by_date_report.json"):
        path = output / filename
        if path.exists():
            team_audits.append({"file": filename, **json.loads(path.read_text(encoding="utf-8"))})
    result["team_audits"] = team_audits
    write_json(output / "evidence.json", result)
    body = "".join(
        f'<tr><td>{html.escape(r["case"])}</td><td>{html.escape(r["purpose"])}</td>'
        f'<td>{html.escape(r["result"]["route"])}</td><td>{"일치" if r["matched"] else "불일치"}</td></tr>'
        for r in rows)
    previous_rows = "".join(
        f'<tr><td>{html.escape(r["case"])}</td><td>{html.escape(str(r["before"]))}</td>'
        f'<td>{html.escape(r["after"]["route"])}</td></tr>' for r in comparison)
    team_section = '<h2>팀원 코드와 비교</h2><p>같은 오류를 모의 모델 응답과 함께 넣어 확인했습니다. 실제 모델이 항상 오류를 놓친다는 뜻은 아닙니다.</p>'
    team_section += "".join(f'<p><a href="{html.escape(a["file"])}">{html.escape(a["team_dir_name"])} 코드 검사 원본 JSON</a></p>' for a in team_audits)
    team_section += ('<ul><li>숫자·출처 오류: 모델이 놓쳤을 때 별도 코드 대조가 없어 통과 가능.</li>'
                     '<li>검증 API 시간 초과: 검증 함수 밖으로 예외 전달.</li>'
                     '<li>개인정보 패턴: 오류는 잡지만 해당 초안이 모의 모델로 전달됨.</li>'
                     '<li>미통과 초안: 운영자 검토 경고를 붙여 본문을 그대로 출력.</li></ul>') if team_audits else ''
    page = ('<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            '<title>검증 파트 · 실행 실패 대응 증거</title><style>'
            'body{font:15px/1.8 "Malgun Gothic",sans-serif;max-width:1100px;margin:40px auto;padding:0 20px;color:#18313a}'
            'table{border-collapse:collapse;width:100%;font-size:13px}td,th{border-bottom:1px solid #dbe5e6;padding:10px;text-align:left}'
            '.note{background:#edf5f2;padding:18px;border-left:4px solid #08705f}h1{font-size:28px}</style>'
            '<h1>틀린 보고서와 멈춘 에이전트, 어떻게 처리했나</h1>'
            f'<p class="note">예상 결과 {result["matched"]}/{result["total"]}건 일치. 실제 AI API는 호출하지 않았습니다. '
            'API 오류는 모의 주입했고, 분석 프로그램 중단·비정상 종료는 실제 자식 프로세스로 시험했습니다. 운영자 승인은 하지 않았습니다.</p>'
            '<p>숫자·출처·개인정보 오류는 수정 요청, 데이터 부족은 보완 요청, 실행 실패는 운영자 검토로 분리합니다.</p>'
            '<p><a href="../report.html">기존 숫자·출처·개인정보 데모</a></p>' + team_section +
            '<h2>수정 전후</h2><table><tr><th>상황</th><th>수정 전 실제 관찰</th><th>수정 후</th></tr>'
            + previous_rows + '</table><h2>시험 결과</h2><table><tr><th>사례</th><th>무엇을 확인했나</th><th>판정</th><th>기대와 비교</th></tr>'
            + body + '</table><p><a href="evidence.json">전체 증거 JSON</a></p>'
            '<p>이 증거는 코드의 오류 처리·검출 동작을 확인합니다. 실제 모델의 문장 이해 정확도나 외부 원문 진위를 증명하지는 않습니다.</p></html>')
    (output / "report.html").write_text(page, encoding="utf-8")
    return result
