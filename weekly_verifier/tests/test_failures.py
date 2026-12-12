import copy
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from verifier.core import make_verifier, safe_finalize, verify_report
from verifier.demo import normal_draft
from verifier.evidence import SimulatedAPIError
from verifier.reference import build_reference
from verifier.storage import save_verification
from verifier.runtime import MissingAPIKeyError, digest
from verifier.supervisor import supervise_analysis, supervise_verification


class FailureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reference = build_reference()
        cls.good = normal_draft(cls.reference)

    def verify(self, **changes):
        return verify_report(**{"draft": self.good, "reference": self.reference, **changes})

    def test_missing_and_malformed_input_returns_handoff(self):
        for changes in ({"draft": None}, {"draft": ""}, {"reference": None}, {"analysis": []},
                        {"reference": {"current": []}}, {"analysis": {"revenue": {"table": [None]}}},
                        {"external_data": []}, {"analysis": {"value": float("nan")}}):
            with self.subTest(changes=changes):
                result = self.verify(**changes)
                self.assertEqual(result["route"], "human_review")
                self.assertFalse(result["passed"])

    def test_provider_failures_classified_without_retry_by_default(self):
        for status, code in [(400, "invalid_request"), (404, "model_not_found"), (401, "authentication_error"), (403, "authentication_error"),
                             (429, "rate_limited"), (503, "service_unavailable")]:
            count = []
            def broken(*args):
                count.append(1)
                raise SimulatedAPIError(status)
            result = self.verify(use_ai=True, ai_reviewer=broken)
            self.assertEqual(result["route"], "human_review")
            self.assertEqual(result["execution_failure"]["code"], code)
            self.assertEqual(len(count), 1)
            self.assertNotIn("SIMULATED_SECRET", json.dumps(result))

    def test_explicit_retry_is_bounded_and_only_transient(self):
        calls = []
        def transient(*args):
            calls.append(1)
            if len(calls) == 1:
                raise SimulatedAPIError(503)
            return {"passed": True, "issues": []}
        result = self.verify(use_ai=True, ai_reviewer=transient, max_ai_attempts=2)
        self.assertTrue(result["full_automated_verification"])
        self.assertEqual(result["ai_attempts"], 2)
        calls.clear()
        def denied(*args):
            calls.append(1)
            raise SimulatedAPIError(401)
        self.verify(use_ai=True, ai_reviewer=denied, max_ai_attempts=3)
        self.assertEqual(len(calls), 1)

    def test_invalid_responses_cannot_become_pass(self):
        for response in (None, "pass", {"passed": "true", "issues": []},
                         {"passed": False, "issues": []},
                         {"passed": True, "issues": [], "route": "revise"},
                         {"passed": True, "issues": [{"route": "pass"}]}):
            result = self.verify(use_ai=True, ai_reviewer=lambda *args: response)
            self.assertEqual(result["route"], "human_review")
            self.assertEqual(result["execution_failure"]["code"], "invalid_ai_response")

    def test_external_input_and_request_pii_prevent_ai_call(self):
        def forbidden(*args):
            self.fail("PII must not be sent to the model")
        for changes in ({"request": "user_123456"}, {"external_data": {"author": "test@example.invalid"}},
                        {"draft": self.good + "\nuser_123456"}):
            result = self.verify(use_ai=True, ai_reviewer=forbidden, **changes)
            self.assertNotEqual(result["route"], "pass")

    def test_integer_metrics_are_exact(self):
        result = self.verify(draft=self.good.replace("총매출: 905,600원", "총매출: 905600.4원"))
        self.assertEqual(result["route"], "revise")

    def test_different_run_period_requires_correct_reference(self):
        result = self.verify(analysis={"period": "2025-11-30 ~ 2025-12-06"})
        self.assertEqual(result["route"], "need_data")

    def test_finalizer_rejects_changed_or_incomplete_draft(self):
        ok = self.verify(use_ai=True, ai_reviewer=lambda *args: {"passed": True, "issues": []})
        self.assertIn(self.good, safe_finalize({"draft": self.good, "verification": ok})["final_report"])
        self.assertNotIn(self.good, safe_finalize({"draft": self.good + " changed", "verification": ok})["final_report"])
        rules = self.verify()
        self.assertNotIn(self.good, safe_finalize({"draft": self.good, "verification": rules})["final_report"])

    def test_node_keeps_details_and_stops_at_limit(self):
        def forbidden(*args):
            self.fail("No more model calls after the revision budget is exhausted")
        node = make_verifier(self.reference, ai_reviewer=forbidden)
        result = node({"draft": self.good, "revision_count": 3})
        self.assertEqual(result["verification"]["route"], "human_review")
        self.assertIn("execution_failure", result["verification"])
        self.assertTrue(result["needs_human_review"])
        code_only = make_verifier(self.reference, use_ai=False)({"draft": self.good})
        self.assertEqual(code_only["verification"]["route"], "human_review")

    def test_cli_failure_replaces_stale_success_artifact(self):
        from run_demo import main
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "result.json"
            output.write_text('{"passed":true}', encoding="utf-8")
            code = main(["verify", "--state", str(Path(tmp) / "missing.json"), "--output", str(output)])
            stored = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(code, 2)
            self.assertFalse(stored["passed"])
            self.assertEqual(stored["execution_failure"]["stage"], "input_load")
            self.assertTrue(output.with_name("result_handoff.md").exists())

    def test_worker_exit_empty_invalid_and_timeout(self):
        cases = [("raise SystemExit(9)", "process_failed"), ("pass", "missing_output"),
                 ("print('not-json')", "invalid_output"), ("print('[]')", "invalid_output")]
        for script, expected in cases:
            result = supervise_analysis([sys.executable, "-c", script], self.reference, timeout=10)
            self.assertEqual(result["execution_failure"]["code"], expected)
            self.assertEqual(result["route"], "human_review")
        start = time.monotonic()
        result = supervise_analysis([sys.executable, "-c", "import time; time.sleep(5)"],
                                    self.reference, timeout=0.2)
        self.assertEqual(result["execution_failure"]["code"], "timeout")
        self.assertLess(time.monotonic() - start, 4)

    def test_worker_success_reaches_real_rule_checks(self):
        state = json.dumps({"draft": self.good, "analysis": {}}, ensure_ascii=True)
        worker = [sys.executable, "-c", f"print({state!r})"]
        result = supervise_analysis(worker, self.reference, timeout=10)
        self.assertTrue(result["passed"])
        self.assertFalse(result["full_automated_verification"])

    def test_verification_worker_has_independent_wall_deadline(self):
        start = time.monotonic()
        result = supervise_verification([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.2)
        self.assertEqual(result["execution_failure"]["stage"], "verification")
        self.assertEqual(result["execution_failure"]["code"], "timeout")
        self.assertLess(time.monotonic() - start, 4)

    def test_verification_worker_rejects_unstructured_success(self):
        worker = [sys.executable, "-c", "print('{\"passed\":true,\"route\":\"pass\"}')"]
        result = supervise_verification(worker, timeout=10)
        self.assertEqual(result["route"], "human_review")
        self.assertEqual(result["execution_failure"]["code"], "invalid_output")

    def test_unknown_rule_id_is_an_invalid_ai_response(self):
        reply = {"passed": False, "issues": [{"rule_id": "VC-98-99", "area": "test", "location": "test",
                 "message": "test", "fix": "test", "route": "revise"}]}
        result = self.verify(use_ai=True, ai_reviewer=lambda *args: reply)
        self.assertEqual(result["execution_failure"]["code"], "invalid_ai_response")

    def test_missing_api_key_has_actionable_failure_category(self):
        def no_key(*args):
            raise MissingAPIKeyError()
        result = self.verify(use_ai=True, ai_reviewer=no_key)
        self.assertEqual(result["execution_failure"]["code"], "missing_api_key")

    def test_real_verification_worker_protocol_without_ai(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "state.json").write_text(json.dumps({"draft": self.good}), encoding="utf-8")
            (path / "reference.json").write_text(json.dumps(self.reference), encoding="utf-8")
            command = [sys.executable, "-m", "verifier.worker", "--state", str(path / "state.json"),
                       "--reference", str(path / "reference.json")]
            result = supervise_verification(command, cwd=root, timeout=10,
                                            expected_draft_sha256=digest(self.good),
                                            expected_reference_sha256=digest(self.reference))
            self.assertEqual(result["route"], "pass")
            self.assertFalse(result["full_automated_verification"])
            changed = supervise_verification(command, cwd=root, timeout=10,
                                             expected_draft_sha256="different")
            self.assertEqual(changed["execution_failure"]["code"], "invalid_output")

    def test_imported_semantic_reviewer_uses_process_guard(self):
        from verifier.semantic import review
        failure = self.verify(draft=None)
        with patch("verifier.supervisor._run_json_worker", return_value=(None, failure)) as guarded:
            result = self.verify(use_ai=True, ai_reviewer=review)
        self.assertEqual(result["route"], "human_review")
        self.assertEqual(guarded.call_args.kwargs["timeout"], 75)

    def test_revision_limit_and_known_unavailable_request_stop_loops(self):
        bad = self.good.replace("총매출: 905,600원", "총매출: 1원")
        node = make_verifier(self.reference, use_ai=False)
        result = node({"draft": bad, "revision_count": 2})
        self.assertEqual(result["verification"]["route"], "human_review")
        self.assertEqual(result["revision_count"], 3)
        missing = copy.deepcopy(self.reference)
        del missing["current"]["revenue"]
        initial = verify_report(self.good, missing)
        req = initial["missing_data"][0]
        node = make_verifier(missing, use_ai=False, allow_data_collection=True)
        unknown = node({"draft": self.good, "request_log": []})
        self.assertEqual(unknown["verification"]["route"], "need_data")
        done = node({"draft": self.good, "request_log": [{**req, "status": "수집 불가"}]})
        self.assertEqual(done["verification"]["route"], "human_review")

    def test_long_report_does_not_claim_weekly_verification(self):
        reference = copy.deepcopy(self.reference)
        reference["period"] = "2026-11-23 ~ 2026-12-06"
        result = verify_report(self.good, reference)
        self.assertIsNone(result["execution_failure"])
        self.assertEqual(result["verification_status"], "unsupported_scope")
        self.assertEqual(result["route"], "human_review")


if __name__ == "__main__":
    unittest.main()
