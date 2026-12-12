"""Run a demo, inspect an analyzer state, or record human review."""
from __future__ import annotations
import argparse
import json
import sys
from tempfile import TemporaryDirectory
from pathlib import Path
from verifier.core import verify_state
from verifier.demo import approve, run_demo, write_json
from verifier.reference import DEFAULT_DATA, build_reference, reference_for_state
from verifier.runtime import InputContractError, digest, execution_error, failed_result
from verifier.storage import save_verification

ROOT = Path(__file__).resolve().parent


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="포켓트윈 보고서 검증 데모")
    commands = parser.add_subparsers(dest="command")
    demo = commands.add_parser("demo", help="샘플 CSV로 오류 사례 8개 실행")
    demo.add_argument("--ai", action="store_true", help="코드 검사 후 실제 AI 검토도 요청")
    demo.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    demo.add_argument("--output", type=Path, default=ROOT / "outputs")
    for name, default in [("start", "2026-11-30"), ("end", "2026-12-06"),
                          ("compare-start", "2026-11-23"), ("compare-end", "2026-11-29")]:
        demo.add_argument("--" + name, default=default)
    check = commands.add_parser("verify", help="분석 담당자의 state JSON 검증")
    check.add_argument("--state", required=True, type=Path)
    ref_source = check.add_mutually_exclusive_group()
    ref_source.add_argument("--reference", type=Path)
    ref_source.add_argument("--data-dir", type=Path, help="요청 기간과 직전 같은 길이 기간을 팀 CSV에서 독립 집계")
    check.add_argument("--output", type=Path, default=ROOT / "outputs/custom_verification.json")
    check.add_argument("--ai", action="store_true")
    check.add_argument("--deadline", type=float, default=75, help="AI 검사 프로세스의 최대 경과 시간(초)")
    proof = commands.add_parser("evidence", help="실제 API 없이 오류·실행 실패 대응 증거 생성")
    proof.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    proof.add_argument("--output", type=Path, default=ROOT / "outputs/evidence")
    watch = commands.add_parser("watch", help="분석 작업의 실행 시간과 결과를 감시")
    watch.add_argument("--reference", type=Path, default=ROOT / "outputs/reference.json")
    watch.add_argument("--output", type=Path, default=ROOT / "outputs/watched_verification.json")
    watch.add_argument("--timeout", type=float, default=30)
    watch.add_argument("worker", nargs=argparse.REMAINDER, help="-- 다음에 분석 작업 argv 지정")
    approval = commands.add_parser("approve", help="사람의 승인 또는 반려 기록")
    approval.add_argument("--case", default="repaired")
    approval.add_argument("--decision", choices=["approved", "rejected"], required=True)
    approval.add_argument("--reviewer", required=True, help="실명 대신 담당 역할")
    approval.add_argument("--output", type=Path, default=ROOT / "outputs")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:] or ["demo"])
    if args.command is None:
        parser.print_help()
        return 0
    try:
        if args.command == "demo":
            reference = build_reference(args.data_dir.resolve(), start=args.start, end=args.end,
                                        compare_start=args.compare_start, compare_end=args.compare_end)
            result = run_demo(reference, args.output.resolve(), use_ai=args.ai)
            for case in result["cases"]:
                v = case["verification"]
                print(f"{case['id']:20} {v['route']:10} issues={len(v['issues'])} ai={v['ai_status']}")
            print(f"\nCSV revenue: {reference['current']['revenue']:,} KRW / previous: {reference['previous']['revenue']:,} KRW")
            print(f"Fixture expectations: {result['summary']['expectation_met']}/{result['summary']['total']}")
            print("Open:", args.output.resolve() / "report.html")
            if args.ai:
                return 0 if all(c["verification"]["ai_status"] != "failed" for c in result["cases"]) else 2
            return 0 if all(c["expectation_met"] for c in result["cases"]) else 1
        if args.command == "verify":
            try:
                state = json.loads(args.state.read_text(encoding="utf-8-sig"))
                if not isinstance(state, dict):
                    raise InputContractError()
                if args.data_dir:
                    reference = reference_for_state(args.data_dir, state)
                else:
                    reference_path = args.reference or (args.state.parent / state["reference_file"]
                                                       if state.get("reference_file") else ROOT / "outputs/reference.json")
                    reference = json.loads(reference_path.read_text(encoding="utf-8-sig"))
                if args.ai:
                    from verifier.supervisor import supervise_verification
                    with TemporaryDirectory() as tmp:
                        reference_path = Path(tmp) / "reference.json"
                        write_json(reference_path, reference)
                        worker = [sys.executable, "-m", "verifier.worker", "--state", str(args.state.resolve()),
                                  "--reference", str(reference_path), "--ai"]
                        expected = digest(state["draft"]) if isinstance(state.get("draft"), str) else None
                        result = supervise_verification(worker, timeout=args.deadline, cwd=ROOT,
                                                        expected_draft_sha256=expected,
                                                        expected_reference_sha256=digest(reference))
                else:
                    result = verify_state(state, reference)
            except Exception as exc:
                result = failed_result(execution_error(InputContractError(), "input_load"))
            save_verification(args.output, result)
            print(f"route={result['route']} / issues={len(result['issues'])} / ai={result['ai_status']}")
            print(args.output.resolve())
            return 0 if result["passed"] else 2
        if args.command == "evidence":
            from verifier.evidence import generate_evidence
            result = generate_evidence(args.output.resolve(), args.data_dir)
            print(f"Evidence: {result['matched']}/{result['total']} checks matched")
            print(args.output.resolve() / "report.html")
            return 0 if result["matched"] == result["total"] else 1
        if args.command == "watch":
            from verifier.supervisor import supervise_analysis
            try:
                reference = json.loads(args.reference.read_text(encoding="utf-8-sig"))
                worker = args.worker[1:] if args.worker[:1] == ["--"] else args.worker
                result = supervise_analysis(worker, reference, timeout=args.timeout)
            except Exception:
                result = failed_result(execution_error(InputContractError(), "input_load"))
            save_verification(args.output, result)
            print(f"route={result['route']} / passed={result['passed']}")
            return 0 if result["passed"] else 2
        record = approve(args.output.resolve(), args.case, args.decision, args.reviewer)
        print(f"Human review recorded: {record['case']} -> {record['decision']}")
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
