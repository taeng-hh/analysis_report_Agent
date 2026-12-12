"""Repeatable demo cases and a local HTML output."""
from __future__ import annotations

import copy
import hashlib
import html
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path

from .core import verify_report, redact

KST = timezone(timedelta(hours=9))
ROUTES = {"pass": "코드 검사 통과", "revise": "수정 필요", "need_data": "자료 보완 필요", "human_review": "실행 미완료 · 운영자 확인"}


def normal_draft(reference: dict) -> str:
    cur, prev = reference["current"], reference["previous"]
    top = reference["rankings"]["paid"][0]
    source = next(s for s in reference["external"] if s["source"] and s["url"] and s["grade"] in ("A", "B"))
    rate = reference["revenue_change_pct"]
    delta = f"{rate:+.1f}%" if rate is not None else "비교 불가(전 기간 0)"
    active = f"{cur['active_users']}명" if cur["active_users"] is not None else "자료 없음"
    arppu = f"{cur['arppu']:,.0f}원" if cur["arppu"] is not None else "계산 불가"
    conversion = f"{cur['conversion_pct']:.1f}%" if cur["conversion_pct"] is not None else "계산 불가"
    return (
        "[사내 한정]\n# 포켓트윈 주간 운영 보고서 · 샘플\n\n"
        f"기간: {reference['period']}\n비교 기간: {reference['compare_period']}\n\n"
        "## 1. 요약\n"
        f"- 매출 증감률: {delta}\n"
        "- 실적의 차이를 확인했습니다. 변화의 원인은 추가 확인이 필요합니다.\n"
        "- 최우선 제안은 인기 아이템 노출 시험입니다.\n\n"
        "## 2. 매출·결제 분석\n"
        f"총매출: {cur['revenue']:,}원\n전주 매출: {prev['revenue']:,}원\n"
        f"결제 사용자 수: {cur['paying_users']}명\n활성 사용자 수: {active}\n"
        f"ARPPU: {arppu}\n결제 전환율: {conversion}\n"
        "계산 근거: 완료 금액 합계에서 환불 금액 차감 (BL-03-1).\n\n"
        "## 3. 아이템 이용 분석\n"
        f"인기 1위(유료): {top['name']}\n"
        f"착용 사용자 {top['wear_users']}명, 착용 {top['wear_count']}회.\n"
        "유료 아이템만 비교했고 무료 기본 아이템은 제외했습니다 (BL-04-5, MVP 범위).\n\n"
        "## 4. 외부 자료\n"
        f"외부근거: {source['name']} | 출처: {source['source']}, {source['published'] or '날짜 미상'}"
        f" | 링크: {source['url']} | 구분: 과거 참고 자료 (현재 유행으로 단정하지 않음)\n\n"
        "## 5. 운영 제안\n"
        f"- 근거: 유료 아이템 착용 사용자 순위 1위 {top['name']} (BL-04-5).\n"
        f"- 액션: 다음 주 추천 영역의 한 슬롯에서 {top['name']} 노출 시험.\n"
        "- 기대 효과: 해당 아이템의 착용률 개선 가능성. 실제 효과는 시험 후 비교.\n"
        "- 우선순위: 높음.\n\n"
        "## 6. 주의사항\n"
        "- 내부 데이터는 가상 샘플입니다. 실제 서비스의 매출이 아닙니다.\n"
        "- 코드 검사는 일부 지표와 형식만 확인합니다. 외부 원문과 인과관계는 사람이 확인해야 합니다.\n"
        "- 캐릭터·브랜드 관련 기획에는 라이선스 확인 필요.\n"
    )


def fixture_cases(reference: dict) -> list[dict]:
    good = normal_draft(reference)
    cur = reference["current"]
    wrong_number = good.replace(f"총매출: {cur['revenue']:,}원", f"총매출: {cur['revenue'] + 100000:,}원")
    wrong_rank = good.replace(reference["rankings"]["paid"][0]["name"], reference["rankings"]["paid"][-1]["name"])
    unsupported = "\n외부근거: 미확인 스타일이 요즘 유행 | 출처: 없음\n"
    fake_pii = "\n검증용 가짜 식별자: user_999999, demo-person@example.invalid\n"
    missing = copy.deepcopy(reference)
    del missing["current"]["revenue"]
    combined = wrong_number.replace(reference["rankings"]["paid"][0]["name"],
                                    reference["rankings"]["paid"][-1]["name"]) + unsupported + fake_pii
    return [
        {"id": "normal", "title": "정상 보고서", "draft": good, "expected_route": "pass",
         "description": "원본 계산값과 같은 보고서. 지정된 코드 검사 범위에서 통과합니다."},
        {"id": "wrong_number", "title": "매출 숫자 오류", "draft": wrong_number, "expected_route": "revise",
         "required_rules": ["VC-01-1"], "description": "매출을 100,000원 부풀렸습니다."},
        {"id": "wrong_rank", "title": "인기 아이템 순위 오류", "draft": wrong_rank, "expected_route": "revise",
         "required_rules": ["VC-02-3"], "description": "유료 아이템 인기 1위를 하위 아이템으로 바꿨습니다."},
        {"id": "unsupported_source", "title": "출처 없는 외부 주장", "draft": good + unsupported,
         "expected_route": "revise", "required_rules": ["VC-01-5"],
         "description": "샘플 자료에 근거가 없는 유행을 덧붙였습니다."},
        {"id": "privacy", "title": "개인정보 패턴", "draft": good + fake_pii, "expected_route": "revise",
         "required_rules": ["VC-05-1"], "description": "테스트용 가짜 사용자 ID와 이메일을 넣었습니다."},
        {"id": "missing_data", "title": "원본 집계 누락", "draft": good, "reference_override": missing,
         "expected_route": "need_data", "required_rules": ["VC-01-8"],
         "description": "비교할 매출 기준값이 없으므로 추측하거나 통과시키지 않습니다."},
        {"id": "combined", "title": "여러 오류가 있는 초안", "draft": combined, "expected_route": "revise",
         "required_rules": ["VC-01-1", "VC-02-3", "VC-01-5", "VC-05-1"],
         "description": "숫자·순위·출처·개인정보 오류를 한 초안에서 확인합니다."},
        {"id": "repaired", "title": "피드백 반영 후 재검증", "draft": good, "expected_route": "pass",
         "description": "시연용 정답 템플릿으로 재작성했습니다. 실제 분석 AI가 수정한 결과는 아닙니다."},
    ]


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def run_demo(reference: dict, output: Path, *, use_ai: bool = False) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / "reference.json", reference)
    cases, events = [], []
    run_id = datetime.now(KST).strftime("%Y%m%dT%H%M%S%f")
    for case in fixture_cases(reference):
        result = verify_report(case["draft"], case.get("reference_override", reference), use_ai=use_ai,
                               request=f"{reference['period']} 주간 운영 보고서")
        rules = {item["rule_id"] for item in result["issues"]}
        expected_ok = result["route"] == case["expected_route"] and set(case.get("required_rules", [])) <= rules
        record = {k: v for k, v in case.items() if k != "reference_override"}
        record.update({"verification": result, "expectation_met": expected_ok,
                       "report_sha256": hashlib.sha256(case["draft"].encode("utf-8")).hexdigest()})
        cases.append(record)
        case_dir = output / "cases" / case["id"]
        write_json(case_dir / "verification.json", result)
        write_json(case_dir / "reference.json", case.get("reference_override", reference))
        write_json(case_dir / "input.json", {"request": reference["period"], "draft": case["draft"],
                                            "analysis": {}, "reference_file": "reference.json"})
        (case_dir / "draft.md").write_text(case["draft"], encoding="utf-8")
        events.append({"run_id": run_id, "timestamp": datetime.now(KST).isoformat(), "stage": "verify",
                       "case": case["id"], "route": result["route"], "issue_count": len(result["issues"]),
                       "ai_status": result["ai_status"]})
    repaired = next(c for c in cases if c["id"] == "repaired")
    events.extend([
        {"run_id": run_id, "stage": "mock_revision", "from_case": "combined", "to_case": "repaired",
         "method": "deterministic_reference_template_not_analysis_ai"},
        {"run_id": run_id, "stage": "human_review", "status": "pending", "case": "repaired"},
    ])
    bundle = {"run_id": run_id, "generated_at": datetime.now(KST).isoformat(), "reference": reference,
              "mode": "rules_and_optional_ai" if use_ai else "rules_only",
              "fixture_expectations_are_for": "rules_only", "cases": cases,
              "summary": {"total": len(cases), "expectation_met": sum(c["expectation_met"] for c in cases),
                          "human_review": "pending"}}
    write_json(output / "bundle.json", bundle)
    write_json(output / "approvals.json", [])
    (output / "events.jsonl").write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8")
    (output / "review_ready.md").write_text("[운영자 확인 대기]\n\n" + repaired["draft"], encoding="utf-8")
    render_html(bundle, output, [])
    return bundle


def approve(output: Path, case_id: str, decision: str, reviewer: str) -> dict:
    bundle = json.loads((output / "bundle.json").read_text(encoding="utf-8"))
    case = next((c for c in bundle["cases"] if c["id"] == case_id), None)
    if case is None:
        raise ValueError("해당 사례가 없습니다.")
    if decision not in ("approved", "rejected"):
        raise ValueError("승인 결정이 잘못됐습니다.")
    if decision == "approved" and not case["verification"]["passed"]:
        raise ValueError("미해결 오류가 있는 보고서는 승인할 수 없습니다.")
    disk_draft = (output / "cases" / case_id / "draft.md").read_text(encoding="utf-8")
    digest = hashlib.sha256(disk_draft.encode("utf-8")).hexdigest()
    if digest != case["report_sha256"]:
        raise ValueError("검증 후 보고서가 변경됐습니다. 다시 검증하세요.")
    if not reviewer.strip():
        raise ValueError("검토자 역할명을 입력하세요.")
    entry = {"run_id": bundle["run_id"], "case": case_id, "decision": decision,
             "reviewer_role": redact(reviewer), "timestamp": datetime.now(KST).isoformat(),
             "report_sha256": digest, "verification_scope": case["verification"]["scope"]}
    path = output / "approvals.json"
    history = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    history.append(entry)
    write_json(path, history)
    with (output / "events.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"stage": "human_review", **entry}, ensure_ascii=False) + "\n")
    render_html(bundle, output, history)
    return entry


def render_html(bundle: dict, output: Path, approvals: list[dict]) -> None:
    esc = lambda value: html.escape(str(value), quote=True)
    reference = bundle["reference"]
    current = reference["current"]
    cases = bundle["cases"]
    approval_map = {a["case"]: a["decision"] for a in approvals if a["run_id"] == bundle["run_id"]}
    cards = []
    for case in cases:
        result = case["verification"]
        badge = "전체 자동 검사 통과" if result["full_automated_verification"] else ROUTES[result["route"]]
        findings = "".join(
            f'<li><b>{esc(i["rule_id"])} · {esc(i["area"])}</b><span>{esc(i["message"])}</span>'
            f'<small>고치는 방법: {esc(i["fix"])}</small></li>' for i in result["issues"])
        if not findings:
            findings = '<li><b>수행한 검사에서 오류 없음</b><span>외부 원문과 최종 운영 판단은 사람이 확인하세요.</span></li>'
        ai_text = {"not_requested": "AI 미실행", "completed": "AI 검토 완료", "failed": "AI 검토 실패",
                   "skipped_due_to_rule_errors": "코드 오류 해결 후 AI 검토"}[result["ai_status"]]
        status = {"approved": "운영자가 승인함", "rejected": "운영자가 반려함"}.get(approval_map.get(case["id"]), "운영자 확인 대기")
        cards.append(
            f'<article class="case" id="{esc(case["id"])}"><header><div><p class="eyebrow">{esc(case["id"])}</p>'
            f'<h3>{esc(case["title"])}</h3></div><span class="badge {esc(result["route"])}">{badge}</span></header>'
            f'<p>{esc(case["description"])}</p><div class="comparison"><section><h4>검사한 보고서</h4>'
            f'<pre>{esc(case["draft"])}</pre></section><section><h4>검증 결과</h4><ul class="findings">{findings}</ul>'
            f'<p class="meta">{ai_text} · {status}</p>'
            f'<a href="cases/{esc(case["id"])}/verification.json">검증 JSON 열기</a> · '
            f'<a href="cases/{esc(case["id"])}/draft.md">초안 파일 열기</a></section></div></article>')
    fact_cards = [("이번 주 매출", f'{current["revenue"]:,}원'),
                  ("전주 매출", f'{reference["previous"]["revenue"]:,}원'),
                  ("매출 증감률", f'{reference["revenue_change_pct"]:+.1f}%' if reference["revenue_change_pct"] is not None else "비교 불가"),
                  ("유료 아이템 인기 1위", reference["rankings"]["paid"][0]["name"])]
    facts = "".join(f'<div class="fact"><span>{esc(k)}</span><strong>{esc(v)}</strong></div>' for k, v in fact_cards)
    file_rows = "".join(f'<tr><td>{esc(r["file"])}</td><td>{r["rows"]:,}</td><td><code>{esc(r["sha256"][:16])}…</code></td></tr>'
                        for r in reference["files"])
    page = (Path(__file__).resolve().parents[1] / "templates/report.html").read_text(encoding="utf-8")
    card_map = {c["id"]: card for c, card in zip(cases, cards)}
    replacements = {
        "__FACTS__": '<div class="facts">' + facts + "</div>",
        "__PERIOD__": esc(reference["period"]), "__COMPARE__": esc(reference["compare_period"]),
        "__TIME__": esc(bundle["generated_at"]), "__SOURCE__": esc(reference["source_url"]),
        "__FEATURED__": card_map["combined"] + card_map["repaired"],
        "__OTHERS__": "".join(card_map[c["id"]] for c in cases if c["id"] not in ("combined", "repaired")),
        "__MATCHED__": str(bundle["summary"]["expectation_met"]), "__TOTAL__": str(len(cases)),
        "__FILE_ROWS__": file_rows,
    }
    for key, value in replacements.items():
        page = page.replace(key, value)
    (output / "report.html").write_text(page, encoding="utf-8")
