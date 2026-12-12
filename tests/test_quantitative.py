"""A(원본 독립 재계산) ↔ B(analysis JSON) ↔ C(초안) 대조 테스트 — 테스트 요구사항 A·B 그룹, Case 1~7."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from helpers import SAMPLE_WEEK, basic_dataset, normal_draft
from test_reference import CUR, PREV, WEEK, snap

from src.validation.quantitative import evaluate, run_for_state
from src.validation.reference import SourceDataError


def real_analysis(state):
    """실제 분석 Agent 경로(수집 + 지표 계산)로 만든 analysis JSON — 검증 기준값에는 쓰지 않는다."""
    from pipeline.collectors import collect_external, collect_internal
    from pipeline.metrics import compute_metrics
    st = dict(state)
    st.update(collect_internal(st))
    st.update(collect_external(st))
    return compute_metrics(st)


def set_row(analysis, label, col, value):
    a = copy.deepcopy(analysis)
    for r in a["revenue"]["table"]:
        if r["지표"] == label:
            r[col] = value
    return a


class SampleWeekTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = snap(None, SAMPLE_WEEK)
        cls.a = real_analysis(SAMPLE_WEEK)
        cls.draft = normal_draft(cls.s)

    def run_eval(self, draft=None, analysis=None):
        return evaluate(self.s, self.a if analysis is None else analysis, self.draft if draft is None else draft)

    def test_case1_normal_passes(self):
        """1. 정상 보고서 (Case 1: A=B=C) — 목표·예상 수치는 실적 오류로 보지 않음."""
        r = self.run_eval()
        self.assertEqual(r.status, "pass", [f.feedback for f in r.findings])
        self.assertGreater(r.checked, 50)

    def test_wrong_values_detected(self):
        """2~10. 매출·환불 금액·환불 건수·결제 건수·결제 사용자·활성 사용자·ARPPU·전환율·매출 증감률 오류."""
        cases = [("905,600원", "950,000원", "current.revenue"), ("38,600원", "38,700원", "current.refund_amount"),
                 ("| 환불 건수(건) |", None, "current.refund_count"), ("145건", "146건", "current.payment_count"),
                 ("| 88명 |", "| 90명 |", "current.paying_users"), ("849명", "850명", "current.active_users"),
                 ("10,291원", "10,500원", "current.arppu"), ("10.4%", "11.4%", "current.conversion_pct"),
                 ("+51.6%", "+41.6%", "delta.revenue")]
        for old, new, key in cases:
            with self.subTest(key=key):
                if new is None:  # 환불 건수 행 값 바꾸기
                    line = next(l for l in self.draft.splitlines() if l.startswith(old))
                    cells = line.split("|")
                    cells[2] = " 99건 "
                    draft = self.draft.replace(line, "|".join(cells))
                else:
                    self.assertIn(old, self.draft)
                    draft = self.draft.replace(old, new, 1)
                r = self.run_eval(draft)
                self.assertEqual(r.status, "draft_error")
                self.assertIn(key, {f.key for f in r.findings})

    def test_wrong_ranking(self):
        """11. 인기 순위 오류 (1·2위 바꿈)."""
        r0, r1 = self.s["ranking_paid"][0]["name"], self.s["ranking_paid"][1]["name"]
        draft = self.draft.replace(f"1. {r0}", "1. @@").replace(f"2. {r1}", f"2. {r0}").replace("1. @@", f"1. {r1}")
        r = self.run_eval(draft)
        self.assertEqual(r.status, "draft_error")
        self.assertTrue(any(f.kind == "rank" for f in r.findings))

    def test_free_item_in_paid_ranking(self):
        """26. 기본 지급(무료) 아이템이 유료 인기 순위에 들어가면 오류."""
        free = next(r["name"] for r in self.s["ranking_all"] if not r["paid"])
        r0 = self.s["ranking_paid"][0]["name"]
        r = self.run_eval(self.draft.replace(f"1. {r0}", f"1. {free}"))
        self.assertTrue(any("무료" in f.feedback for f in r.findings))

    def test_wrong_units(self):
        """12. 단위 오류 (숫자가 같아도 의미·단위가 다르면 불일치)."""
        for old, new in [("총매출은 905,600원", "총매출은 905,600건"), ("| 88명 |", "| 88원 |"), ("+51.6%", "+51.6%p")]:
            with self.subTest(new=new):
                r = self.run_eval(self.draft.replace(old, new, 1))
                self.assertTrue(any(f.kind == "unit" for f in r.findings), [f.feedback for f in r.findings])

    def test_case2_draft_only_wrong(self):
        """14. 분석 JSON 정상, 초안만 틀림 → draft_error (revise)."""
        r = self.run_eval(self.draft.replace("905,600원", "950,000원"))
        self.assertEqual(r.status, "draft_error")
        self.assertFalse(any(f.source == "analysis" for f in r.findings))

    def test_case3_analysis_and_draft_same_wrong(self):
        """13. 분석 JSON 과 초안이 똑같이 틀림 (B=C≠A) → 분석 단계 오류로 실패."""
        a = set_row(self.a, "총매출(원)", "이번 기간", 950000)
        r = self.run_eval(self.draft.replace("905,600원", "950,000원"), a)
        self.assertEqual(r.status, "analysis_error")
        self.assertTrue(any(f.source == "analysis" and f.key == "current.revenue" for f in r.findings))

    def test_case4_analysis_only_wrong(self):
        """15. 분석 JSON 만 틀림 (C=A≠B) → 초안이 맞아도 분석 오류 감지."""
        r = self.run_eval(analysis=set_row(self.a, "총매출(원)", "이번 기간", 950000))
        self.assertEqual(r.status, "analysis_error")

    def test_analysis_rank_and_rate_errors(self):
        a = copy.deepcopy(self.a)
        a["items"]["top10"][0]["순위"], a["items"]["top10"][1]["순위"] = 2, 1
        a["revenue"]["revenue_change_pct"] = 50.6
        r = self.run_eval(analysis=a)
        self.assertEqual(r.status, "analysis_error")
        self.assertTrue({"rank.paid", "delta.revenue"} <= {f.key for f in r.findings})

    def test_rounding(self):
        """16·23. 정상 반올림은 통과, 버림·큰 차이는 실패 (허용 오차를 크게 두지 않음)."""
        ok = ["총매출은 약 90.6만원", "총매출은 91만원", "총매출 증감률은 +51.62%", "총매출 증감률은 +52%",
              "ARPPU는 10,291원", "결제 전환율은 10.37%"]
        bad = ["총매출은 89만원", "ARPPU는 10,290원", "총매출 증감률은 +51.4%", "결제 전환율은 10.3%", "결제 전환율은 10.36%"]
        for text in ok + bad:
            with self.subTest(text=text):
                r = self.run_eval(self.draft + "\n- " + text + "입니다.")
                self.assertEqual(r.status == "pass", text in ok, [f.feedback for f in r.findings])

    def test_prose_forms(self):
        """리스트·본문 표기: '총매출(원): N원 (전주 M원, +x%)', 'N원으로 전주 대비 x% 증가'."""
        lines = ["- 총매출(원): 905,600원 (전주 597,300원, +51.6%)",
                 "이번 주 매출은 905,600원으로 전주 대비 51.6% 증가했습니다.",
                 "- 결제 전환율(%): 10.4% (전주 8.5%, +1.8%p)"]
        for line in lines:
            with self.subTest(line=line):
                r = self.run_eval(normal_draft(self.s, with_table=False) + "\n" + line)
                self.assertEqual(r.status, "pass", [f.feedback for f in r.findings])
        for wrong in ["- 총매출(원): 905,600원 (전주 597,301원, +51.6%)", "- 총매출(원): 905,600원 (전주 597,300원, −51.6%)",
                      "이번 주 매출은 905,600원으로 전주 대비 51.6% 감소했습니다."]:
            with self.subTest(wrong=wrong):
                self.assertEqual(self.run_eval(normal_draft(self.s, with_table=False) + "\n" + wrong).status, "draft_error")

    def test_prose_false_positive_guards(self):
        """기준·조건·범위 표현과 다른 지표는 실적으로 보지 않고, 실제 틀린 파생 지표는 잡는다."""
        base = normal_draft(self.s, with_table=False) + "\n"
        ok = ["- 활성 사용자 수가 30명 미만이면 표본 부족으로 표기합니다.", "- 결제 사용자 수가 100명 이상으로 늘었습니다.",
              "- 패키지 매출 178,800원, 일평균 매출 129,371원", "- 결제 전환율이 1%p 이상 변하면 주목합니다.",
              "- 지난주 대비 총매출 +51.6%로 상승했습니다."]
        bad = ["- 결제 사용자 88명, ARPPU 10,291원(+21.1%)", "- 지난주 대비 총매출 +61.6%로 상승했습니다.",
               "- 결제 사용자 수는 5명 미만입니다.", "- 총매출 905,600명"]
        for text in ok + bad:
            with self.subTest(text=text):
                r = self.run_eval(base + text)
                self.assertEqual(r.status == "pass", text in ok, [f.feedback for f in r.findings])

    def test_case6_required_metric_missing(self):
        """67. 필수 지표(이번 기간 총매출) 누락 → 통과 금지."""
        draft = "\n".join(l for l in self.draft.splitlines() if "총매출" not in l)
        r = self.run_eval(draft)
        self.assertNotEqual(r.status, "pass")
        self.assertIn("current.revenue", {f.key for f in r.findings if f.kind == "missing"})

    def test_case7_nothing_extracted(self):
        """Case 7. 추출 0건 / 빈 분석 결과는 성공 처리하지 않음."""
        self.assertNotEqual(self.run_eval("## 1. 요약\n- 매출이 늘었습니다.").status, "pass")
        self.assertEqual(evaluate(self.s, {}, self.draft).status, "analysis_error")

    def test_case5_source_unavailable(self):
        """Case 5·68. 원본 로드 실패·실행 예외 → source_error (통과 아님)."""
        def broken():
            raise SourceDataError("missing_file", "필수 원본 파일 없음: payments.csv")
        st = {**SAMPLE_WEEK, "analysis": self.a, "draft": self.draft}
        self.assertEqual(run_for_state(st, loader=broken).status, "source_error")
        self.assertEqual(run_for_state(st, loader=lambda: 1 / 0).status, "source_error")

    def test_period_mismatch_in_analysis_and_draft(self):
        a = copy.deepcopy(self.a)
        a["compare_period"] = "2026-11-16 ~ 2026-11-22"
        self.assertEqual(self.run_eval(analysis=a).status, "analysis_error")
        r = self.run_eval(self.draft.replace("2026-11-23 ~ 2026-11-29", "2026-11-22 ~ 2026-11-28", 1))
        self.assertTrue(any(f.kind == "period" for f in r.findings))


class MaskingTest(unittest.TestCase):
    """23·24. 5명 미만 마스킹: 정상 표기는 통과, 숫자 노출은 오류 — 피드백에 실제 값을 쓰지 않음."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        folder = basic_dataset(Path(cls.tmp.name), extra_payments=CUR[:3] + PREV)  # 결제 사용자 3명
        cls.s = snap(folder, WEEK)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_masked_display_ok(self):
        r = evaluate(self.s, None, normal_draft(self.s))
        self.assertEqual(r.status, "pass", [f.feedback for f in r.findings])
        self.assertIn("5명 미만", normal_draft(self.s))

    def test_exposed_small_count_and_derived(self):
        draft = normal_draft(self.s)
        bad = draft.replace("| 결제 사용자 수(명) | 5명 미만", "| 결제 사용자 수(명) | 3명").replace(
            "| ARPPU(원) | 5명 미만", "| ARPPU(원) | 3,233원")
        r = evaluate(self.s, None, bad)
        kinds = {(f.key, f.kind) for f in r.findings}
        self.assertIn(("current.paying_users", "privacy"), kinds)
        self.assertIn(("current.arppu", "privacy"), kinds)
        payload = json.dumps([f.feedback for f in r.findings] + [r.summary()], ensure_ascii=False)
        self.assertNotIn("3명", payload)
        self.assertNotIn("3,233", payload)
        self.assertNotIn("3233", payload)

    def test_real_zero_is_not_masked(self):
        folder = basic_dataset(Path(self.tmp.name) / "zero", extra_payments=CUR)
        s = snap(folder, WEEK)
        r = evaluate(s, None, normal_draft(s).replace("| 결제 사용자 수(명) | 5명 | 0명 |", "| 결제 사용자 수(명) | 5명 | 5명 미만 |"))
        self.assertTrue(any(f.key == "previous.paying_users" for f in r.findings))


if __name__ == "__main__":
    unittest.main()
