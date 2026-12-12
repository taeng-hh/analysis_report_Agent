import copy
import json
import unittest

from verifier.core import make_verifier, safe_finalize, verify_report, verify_state
from verifier.demo import normal_draft
from verifier.reference import build_reference


class WeeklyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ref = build_reference()
        cls.draft = normal_draft(cls.ref)

    def result(self, draft=None, **kwargs):
        return verify_report(draft or self.draft, self.ref, **kwargs)

    def test_previous_revenue(self):
        bad = self.draft.replace("전주 매출: 597,300원", "전주 매출: 597,301원")
        self.assertEqual(self.result(bad)["route"], "revise")

    def test_reordered_table_columns_and_parentheses(self):
        text = "[사내 한정]\n| 지표 | 비교 기간 | 증감 | 이번 기간 |\n| 총매출(원) | (597,300원) | +51.6% | 905,600원 |"
        self.assertEqual(self.result(text)["route"], "pass")
        for original, wrong in [("597,300", "597,301"), ("51.6%", "51.6%p"),
                                ("+51.6%", "-51.6%"), ("(597,300원)", "오타")]:
            with self.subTest(wrong=wrong):
                self.assertEqual(self.result(text.replace(original, wrong))["route"], "revise")

    def test_analysis_delta_units(self):
        cur = self.ref["current"]["conversion_pct"]
        prev = self.ref["previous"]["conversion_pct"]
        delta = round(cur - prev, 1)
        row = {"지표": "결제 전환율(%)", "이번 기간": cur, "비교 기간": prev, "증감": f"{delta}%p"}
        analysis = {"revenue": {"table": [row]}}
        self.assertEqual(self.result(analysis=analysis)["route"], "pass")
        row["증감"] = f"{delta}%"
        self.assertEqual(self.result(analysis=analysis)["route"], "revise")

    def test_count_and_refund_metrics(self):
        for key, label in (("refund_count", "환불 건수(건)"), ("payment_count", "결제 건수(건)"),
                           ("refund_amount", "환불 금액(원)")):
            row = {"지표": label, "비교 기간": self.ref["previous"][key] + 1}
            with self.subTest(label=label):
                self.assertEqual(self.result(analysis={"revenue": {"table": [row]}})["route"], "revise")

    def test_reference_period_and_requested_period(self):
        bad = "2026-01-01 ~ 2026-01-07"
        self.assertEqual(self.result(self.draft.replace(self.ref["compare_period"], bad))["route"], "revise")
        self.assertEqual(self.result(analysis={"compare_period": bad})["route"], "need_data")
        state = {"draft": self.draft, "period_start": "2026-01-01", "period_end": "2026-01-07"}
        self.assertEqual(verify_state(state, self.ref)["route"], "need_data")

    def test_missing_activity_blocks_approval(self):
        ref = copy.deepcopy(self.ref)
        ref["previous"].update(active_users=None, conversion_pct=None)
        result = verify_report(self.draft, ref)
        self.assertEqual(result["route"], "need_data")
        self.assertIsNone(result["execution_failure"])

    def test_small_group_and_ratios_never_echo(self):
        ref = copy.deepcopy(self.ref)
        ref["previous"].update(paying_users=3, arppu=123456789)
        draft = self.draft + "\n비교 집단 3명, ARPPU: 123456789원"
        result = verify_report(draft, ref, use_ai=True, ai_reviewer=lambda *a: self.fail())
        self.assertEqual(result["route"], "need_data")
        payload = json.dumps(result, ensure_ascii=False)
        for value in ("3명", "123456789"):
            self.assertNotIn(value, payload)
        self.assertEqual(self.result(self.draft + "\n집단 3명")["route"], "revise")

    def test_semantic_payload_omits_small_rank_and_unchecked_aggregates(self):
        ref = copy.deepcopy(self.ref)
        ref["rankings"]["all"].append({"item_id": "private-cell", "wear_users": 3, "wear_count": 123456789})
        def inspect(draft, reference, analysis, request):
            payload = json.dumps([reference, analysis], ensure_ascii=False)
            self.assertNotIn("private-cell", payload)
            self.assertNotIn("123456789", payload)
            return {"passed": True, "issues": []}
        result = verify_report(self.draft, ref, analysis={"segments": [{"arppu": 123456789}]},
                               use_ai=True, ai_reviewer=inspect)
        self.assertTrue(result["full_automated_verification"])

    def test_share_over_100_requires_revision(self):
        shares = {"item": {"비중(%)": 51.0}, "package": {"비중(%)": 52.0}}
        self.assertEqual(self.result(analysis={"revenue": {"product_type_share_this": shares}})["route"], "revise")

    def test_timeout_handoff_blocks_final(self):
        def timeout(*args):
            raise TimeoutError()
        state = {"draft": self.draft}
        result = make_verifier(self.ref, ai_reviewer=timeout)(state)
        self.assertEqual(result["verification"]["execution_failure"]["code"], "timeout")
        self.assertTrue(result["needs_human_review"])
        self.assertNotIn(self.draft, safe_finalize({**state, **result})["final_report"])
