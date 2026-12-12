import copy
import csv
import json
import tempfile
import unittest
from pathlib import Path

from verifier.core import has_pii, make_verifier, observations, safe_finalize, verify_report
from verifier.demo import approve, normal_draft, run_demo
from verifier.reference import build_reference, change
from verifier.semantic import guideline_context


class VerificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reference = build_reference()
        cls.good = normal_draft(cls.reference)

    def rules(self, text=None, reference=None, **kwargs):
        return verify_report(text if text is not None else self.good,
                             reference if reference is not None else self.reference, **kwargs)

    def test_real_sample_totals(self):
        self.assertEqual(self.reference["current"]["revenue"], 905600)
        self.assertEqual(self.reference["previous"]["revenue"], 597300)
        self.assertEqual(self.reference["current"]["paying_users"], 88)
        self.assertEqual(self.reference["rankings"]["paid"][0]["item_id"], "I010")
        self.assertFalse(has_pii(self.reference))

    def test_normal_is_rules_only_and_human_pending(self):
        result = self.rules()
        self.assertEqual(result["route"], "pass")
        self.assertFalse(result["full_automated_verification"])
        self.assertEqual(result["human_review"], "pending")

    def test_wrong_number_with_korean_scale(self):
        result = self.rules(self.good.replace("총매출: 905,600원", "총매출: 100만원"))
        self.assertEqual(result["route"], "revise")
        issue = next(i for i in result["issues"] if i["rule_id"] == "VC-01-1")
        self.assertEqual(issue["actual"], 1000000)
        self.assertEqual(issue["expected"], 905600)

    def test_wrong_analysis_json_detected_even_if_draft_correct(self):
        result = self.rules(analysis={"revenue": 999999})
        self.assertEqual(result["route"], "revise")
        self.assertTrue(any(i["location"] == "analysis.revenue" for i in result["issues"]))

    def test_upstream_analysis_table(self):
        analysis = {"revenue": {"table": [{"지표": "총매출(원)", "이번 기간": 905600}],
                                "revenue_change_pct": self.reference["revenue_change_pct"]}}
        self.assertEqual(self.rules(analysis=analysis)["route"], "pass")
        analysis["revenue"]["table"][0]["이번 기간"] = 1
        self.assertEqual(self.rules(analysis=analysis)["route"], "revise")

    def test_markdown_table_number_checked(self):
        table = "[사내 한정]\n| 지표 | 이번 기간 | 비교 기간 |\n| 총매출(원) | 123 | 597300 |"
        self.assertEqual(self.rules(table)["route"], "revise")

    def test_missing_reference_has_priority_over_revise(self):
        reference = copy.deepcopy(self.reference)
        reference["current"].pop("revenue")
        result = self.rules(self.good + "\nuser_999999", reference=reference)
        self.assertEqual(result["route"], "need_data")

    def test_zero_revenue_is_not_missing(self):
        reference = copy.deepcopy(self.reference)
        reference["current"]["revenue"] = 0
        result = self.rules(self.good.replace("총매출: 905,600원", "총매출: 0원"), reference=reference)
        self.assertFalse(any(i["rule_id"] == "VC-01-8" for i in result["issues"]))

    def test_previous_zero_does_not_make_up_change(self):
        self.assertIsNone(change(100, 0))
        reference = copy.deepcopy(self.reference)
        reference["revenue_change_pct"] = None
        self.assertEqual(self.rules(reference=reference)["route"], "revise")

    def test_wrong_rank(self):
        draft = self.good.replace("인기 1위(유료): 플리츠 미니스커트", "인기 1위(유료): 없는 아이템")
        self.assertTrue(any(i["rule_id"] == "VC-02-3" for i in self.rules(draft)["issues"]))

    def test_source_membership_and_old_source(self):
        draft = self.good + "\n외부근거: 새 유행 | 출처: https://example.invalid/fake"
        self.assertEqual(self.rules(draft)["route"], "revise")
        draft = self.good.replace("과거 참고 자료 (현재 유행으로 단정하지 않음)", "최신 유행")
        self.assertTrue(any(i["rule_id"] == "VC-01-9" for i in self.rules(draft)["issues"]))

    def test_pii_feedback_never_echoes_identifiers(self):
        draft = self.good + "\nuser_999999, tester@example.invalid, 010-1234-5678, 900101-1234567"
        result = self.rules(draft)
        self.assertEqual(result["route"], "revise")
        output = json.dumps(result, ensure_ascii=False)
        for raw in ("user_999999", "tester@example.invalid", "010-1234-5678", "900101-1234567"):
            self.assertNotIn(raw, output)

    def test_source_pii_blocks_ai_call(self):
        def forbidden(*args):
            self.fail("AI must not receive private input")
        result = self.rules(internal_data={"user_id": "user_12345"}, use_ai=True, ai_reviewer=forbidden)
        self.assertEqual(result["route"], "need_data")

    def test_api_failure_never_passes_or_leaks_exception(self):
        def broken(*args):
            raise RuntimeError("SENSITIVE_API_KEY")
        result = self.rules(use_ai=True, ai_reviewer=broken)
        self.assertEqual(result["route"], "human_review")
        self.assertEqual(result["ai_status"], "failed")
        self.assertNotIn("SENSITIVE_API_KEY", json.dumps(result))

    def test_mock_ai_success_and_semantic_failure(self):
        success = lambda *args: {"passed": True, "issues": []}
        result = self.rules(use_ai=True, ai_reviewer=success)
        self.assertTrue(result["full_automated_verification"])
        fail = lambda *args: {"passed": False, "issues": [{"rule_id": "VC-02-4", "area": "논리",
                                "location": "요약", "message": "근거 없는 인과 단정", "fix": "추정으로 수정", "route": "revise"}]}
        self.assertEqual(self.rules(use_ai=True, ai_reviewer=fail)["route"], "revise")

    def test_inconsistent_ai_response_fails_closed(self):
        bad = lambda *args: {"passed": False, "issues": []}
        self.assertEqual(self.rules(use_ai=True, ai_reviewer=bad)["ai_status"], "failed")

    def test_all_required_guidelines_are_loaded(self):
        context = guideline_context()
        for n in range(1, 8):
            self.assertIn(f"## [VC-{n:02d}]", context)

    def test_graph_node_contract_and_safe_finalize(self):
        state = {"draft": self.good, "analysis": {}, "revision_count": 2}
        result = make_verifier(self.reference, use_ai=False)(state)
        self.assertTrue({"verification", "revision_count", "data_requests", "needs_human_review"} <= set(result))
        self.assertEqual(result["revision_count"], 3)
        blocked = safe_finalize({"draft": "user_12345", "verification": {"passed": False, "route": "revise"}})
        self.assertNotIn("user_12345", blocked["final_report"])
        self.assertIn("검증 미완료", safe_finalize({**state, **result})["final_report"])

    def test_fixture_flow_approval_and_tamper_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            bundle = run_demo(self.reference, output)
            self.assertEqual(bundle["summary"]["expectation_met"], 8)
            self.assertEqual(json.loads((output / "approvals.json").read_text()), [])
            with self.assertRaises(ValueError):
                approve(output, "combined", "approved", "운영 담당")
            record = approve(output, "repaired", "approved", "운영 담당")
            self.assertEqual(record["decision"], "approved")
            draft = output / "cases/repaired/draft.md"
            draft.write_text(draft.read_text(encoding="utf-8") + "변경", encoding="utf-8")
            with self.assertRaises(ValueError):
                approve(output, "repaired", "approved", "운영 담당")


class ReferenceTests(unittest.TestCase):
    def test_refund_and_distinct_users_from_small_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = {
                "internal/payments.csv": (["payment_id", "user_id", "amount_krw", "status", "paid_at"], [
                    ["P1", "u1", "100", "완료", "2026-11-30"], ["P2", "u1", "200", "완료", "2026-12-01"],
                    ["P3", "u2", "50", "환불", "2026-12-01"], ["P4", "u1", "100", "완료", "2026-11-23"]]),
                "internal/sessions.csv": (["user_id", "login_at"], [["u1", "2026-11-30"], ["u1", "2026-12-01"], ["u2", "2026-12-01"], ["u1", "2026-11-23"]]),
                "internal/items.csv": (["item_id", "item_name", "price_krw"], [["I1", "니트", "100"]]),
                "internal/outfit_logs.csv": (["user_id", "item_id", "worn_at"], [["u1", "I1", "2026-11-30"], ["u1", "I1", "2026-12-01"]]),
                "external/fashion_trends.csv": (["trend_id", "keyword", "source_name", "source_url", "published_date"], []),
                "external/popular_characters.csv": (["char_id", "character_name", "source_name", "source_url", "published_date"], []),
            }
            for name, (header, records) in data.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("w", encoding="utf-8", newline="") as f:
                    writer = csv.writer(f)
                    writer.writerow(header)
                    writer.writerows(records)
            reference = build_reference(root)
            self.assertEqual(reference["current"]["revenue"], 250)
            self.assertEqual(reference["current"]["paying_users"], 1)
            self.assertEqual(reference["current"]["active_users"], 2)
            self.assertEqual(reference["rankings"]["paid"][0]["wear_users"], 1)
            self.assertEqual(reference["rankings"]["paid"][0]["wear_count"], 2)


if __name__ == "__main__":
    unittest.main()
