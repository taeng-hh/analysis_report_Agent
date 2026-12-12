"""검증 Agent·LangGraph·Streamlit 통합 테스트 (요구사항 D 41~45, F 59~75).

실제 그래프(src/graph.py build_graph)와 실제 수집·정량 검증·RAG 조회를 쓰고, LLM 만 가짜(FakeLLM)로 바꾼다.
"""
import copy
import json
import unittest
from unittest import mock

from helpers import SAMPLE_WEEK, FakeLLM, normal_draft, verdict
from test_reference import snap

import src.agents.analyzer as analyzer
import src.agents.verifier as verifier
import src.validation.quantitative as Q
from src.config import MAX_REVISIONS
from src.graph import build_graph, route_after_verify

PLAN = {**SAMPLE_WEEK, "target_start": "2026-12-07", "target_end": "2026-12-13"}


def internal_state(extra=None):
    from pipeline.collectors import collect_external, collect_internal
    st = {"request": "12월 1주차 운영 리포트", "revision_count": 0, **SAMPLE_WEEK, **(extra or {})}
    st.update(collect_internal(st))
    st.update(collect_external(st))
    st["analysis"] = analyzer.compute_metrics(st)  # 팀 그래프의 분석 결과 형태 (analysis.internal)
    return st


class VerifyNodeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snap = snap(None, SAMPLE_WEEK)
        cls.base = internal_state()
        cls.good = normal_draft(cls.snap)

    def verify(self, draft, llm_verdict=verdict(), state=None):
        llm = FakeLLM(verdict_fn=llm_verdict)
        st = {**(state or self.base), "draft": draft}
        with mock.patch.object(verifier, "get_llm", lambda **kw: llm):
            out = verifier.verify(st)
        return out, llm.calls

    def test_59_rag_and_llm_still_called_and_pass(self):
        with mock.patch.object(verifier, "load_guidelines", wraps=verifier.load_guidelines) as rag:
            out, calls = self.verify(self.good)
        self.assertEqual(rag.call_count, 1)
        self.assertEqual(calls["verify"], 1)                 # 74. 검증 회차당 LLM 호출 1회 그대로 (정량 검증은 호출 없음)
        v = out["verification"]
        self.assertEqual((v["route"], v["passed"], v["quantitative"]["status"]), ("pass", True, "pass"))
        self.assertEqual(out["revision_count"], 1)          # 64. 한 회차에 1 증가

    def test_60_quant_and_rag_errors_together(self):
        bad = self.good.replace("905,600원", "950,000원")
        out, _ = self.verify(bad, verdict("revise", ["[VC-01-5] 외부 트렌드 — 출처 없음 — 출처 표기"]))
        fb = out["verification"]["feedback"]
        self.assertTrue(any(f.startswith("[VC-01-5]") for f in fb))
        self.assertTrue(any("정량 검증" in f and "총매출" in f for f in fb))
        self.assertEqual(out["verification"]["route"], "revise")
        self.assertLessEqual(len(fb), 10)

    def test_61_rag_pass_but_quant_fail(self):
        out, _ = self.verify(self.good.replace("905,600원", "950,000원"))
        v = out["verification"]
        self.assertEqual((v["passed"], v["route"]), (False, "revise"))
        self.assertEqual(route_after_verify({**self.base, **out}), "revise")

    def test_62_pii_feedback_first(self):
        out, _ = self.verify(self.good.replace("905,600원", "950,000원") + "\n참고: user_100007 의 결제")
        fb = out["verification"]["feedback"]
        self.assertTrue(fb[0].startswith("[VC-05-1]"))
        self.assertTrue(any("정량 검증" in f for f in fb[1:]))

    def test_62b_source_pii_early_exit_unchanged(self):
        st = copy.deepcopy(self.base)
        st["internal_data"]["note"] = "user_100007"
        with mock.patch.object(Q, "run_for_state") as quant:
            out, calls = self.verify(self.good, state=st)
        self.assertEqual(out["verification"]["route"], "need_data")
        self.assertEqual(calls["verify"], 0)
        quant.assert_not_called()

    def test_63_need_data_path_kept(self):
        req = {"source": "internal", "item": "일별 매출·활성 사용자 추이", "period": "", "reason": "원인 확인"}
        out, _ = self.verify(self.good, verdict("need_data", ["[VC-02-8] 일별 추이 필요"], [req]))
        v = out["verification"]
        self.assertEqual(v["route"], "need_data")
        self.assertEqual(out["data_requests"], v["missing_data"])
        self.assertEqual(route_after_verify({**self.base, **out}), ["collect_internal"])

    def test_63b_already_unavailable_dedupe_kept(self):
        req = {"source": "internal", "item": "전년 동기 매출", "period": "", "reason": "계절성"}
        st = {**self.base, "request_log": [{"source": "internal", "item": "전년 동기 매출", "status": "수집 불가"}]}
        out, _ = self.verify(self.good, verdict("need_data", [], [req]), state=st)
        self.assertEqual(out["verification"]["route"], "revise")
        self.assertEqual(out["data_requests"], [])

    def test_67_missing_required_metric(self):
        draft = "\n".join(l for l in self.good.splitlines() if "총매출" not in l)
        out, _ = self.verify(draft)
        self.assertNotEqual(out["verification"]["route"], "pass")

    def test_68_quant_exception_not_pass(self):
        with mock.patch.object(Q, "build_reference", side_effect=RuntimeError("boom")):
            out, _ = self.verify(self.good)
        v = out["verification"]
        self.assertEqual((v["passed"], v["quantitative"]["status"], v.get("needs_human_review")), (False, "source_error", True))
        self.assertEqual(route_after_verify({**self.base, **out}), "human_review")

    def test_analysis_error_recollect_then_human_review(self):
        """분석 JSON 오류: 처음엔 내부 재집계(need_data), 같은 원본에서 반복되면 운영자 검토 (무한 재작성 금지)."""
        st = copy.deepcopy(self.base)
        st["analysis"]["internal"]["payment_summary"]["this"]["gross_revenue"] += 1000
        out, _ = self.verify(self.good, state=st)
        v = out["verification"]
        self.assertEqual((v["route"], v["quantitative"]["status"]), ("need_data", "analysis_error"))
        self.assertEqual(out["data_requests"][0]["item"], Q.RECOLLECT_ITEM)
        # 재집계 기록이 있는 다음 회차
        st2 = {**st, **out, "request_log": [{"source": "internal", "item": Q.RECOLLECT_ITEM, "status": "수집 완료"}]}
        out2, _ = self.verify(self.good, state=st2)
        self.assertTrue(out2["verification"]["needs_human_review"])
        self.assertEqual(route_after_verify({**st2, **out2}), "human_review")

    def test_recollect_request_matches_collector_catalog(self):
        """재집계 요청이 기존 수집 카탈로그로 처리됨 ('수집 불가'로 끝나지 않음)."""
        from pipeline.collectors import fulfill_internal_requests
        _, log = fulfill_internal_requests([{"source": "internal", "item": Q.RECOLLECT_ITEM, "reason": ""}], {})
        self.assertEqual(log[0]["status"], "수집 완료")

    def test_feedback_has_no_small_counts_or_ids(self):
        out, _ = self.verify(self.good.replace("905,600원", "950,000원"))
        payload = json.dumps(out["verification"], ensure_ascii=False)
        self.assertNotRegex(payload, r"user_\d+")


class PlanReportTest(unittest.TestCase):
    """41~45. 운영 제안서: 제안 대상 기간과 분석 기간 구분, 과거 근거 수치 검증, 목표·예상·제안 수치는 실적 오류로 보지 않음."""

    @classmethod
    def setUpClass(cls):
        cls.snap = snap(None, PLAN)
        cls.state = internal_state({"target_start": PLAN["target_start"], "target_end": PLAN["target_end"]})
        body = normal_draft(cls.snap).split("\n", 1)[1]
        cls.draft = (f"제안 대상: 2026-12-07 ~ 2026-12-13 운영 제안 (아래 분석 기간 데이터 기준)\n\n"
                     f"분석 기간: 2026-11-30 ~ 2026-12-06 (비교: 2026-11-23 ~ 2026-11-29, 직전 같은 길이 기간)\n{body}\n"
                     "## 5. 2026-12-07 ~ 2026-12-13 운영 제안\n"
                     "1. 근거: 이번 기간 총매출 905,600원(전주 대비 +51.6%) — 액션: 윈터 패키지 할인율 20% 적용, 제안 가격 2,900원\n"
                     "   - 기대 효과: 목표 매출 1,200,000원, 예상 증가율 +15.0%, 결제 전환율 12.0% 목표\n"
                     "   - 이벤트 진행 기간: 12/08~12/14 (7일)\n")

    def run_eval(self, draft):
        return Q.evaluate(self.snap, self.state["analysis"], draft)

    def test_41_periods_distinguished(self):
        self.assertEqual(self.snap["period"], "2026-11-30 ~ 2026-12-06")
        self.assertEqual(self.snap["target_period"], "2026-12-07 ~ 2026-12-13")
        r = self.run_eval(self.draft.replace("제안 대상: 2026-12-07 ~ 2026-12-13", "제안 대상: 2026-12-14 ~ 2026-12-20"))
        self.assertTrue(any(f.kind == "period" for f in r.findings))

    def test_43_44_45_targets_not_actuals(self):
        r = self.run_eval(self.draft)
        self.assertEqual(r.status, "pass", [f.feedback for f in r.findings])

    def test_42_past_evidence_error(self):
        r = self.run_eval(self.draft.replace("총매출 905,600원(전주 대비", "총매출 950,600원(전주 대비"))
        self.assertEqual(r.status, "draft_error")

    def test_future_written_as_actual(self):
        r = self.run_eval(self.draft + "\n2026-12-07 ~ 2026-12-13 총매출은 1,300,000원을 기록했습니다.")
        self.assertTrue(any(f.kind == "future_actual" for f in r.findings))

    def test_plan_through_verify_node(self):
        llm = FakeLLM(verdict_fn=verdict())
        with mock.patch.object(verifier, "get_llm", lambda **kw: llm):
            out = verifier.verify({**self.state, "draft": self.draft})
        self.assertEqual(out["verification"]["route"], "pass", out["verification"]["feedback"])


class GraphTest(unittest.TestCase):
    """실제 LangGraph 분기: 정상 통과 / 재작성 한도 / 분석 오류 반복 → 운영자 검토."""

    @classmethod
    def setUpClass(cls):
        cls.snap = snap(None, SAMPLE_WEEK)

    def run_graph(self, draft_fn, verdict_fn=verdict(), compute=None):
        llm = FakeLLM(draft_fn=draft_fn, verdict_fn=verdict_fn)
        patches = [mock.patch.object(analyzer, "get_llm", lambda **kw: llm),
                   mock.patch.object(verifier, "get_llm", lambda **kw: llm)]
        if compute:
            patches.append(mock.patch.object(analyzer, "compute_metrics", compute))
        for p in patches:
            p.start()
        try:
            state = build_graph().invoke({"request": "12월 1주차 운영 리포트", "revision_count": 0, **SAMPLE_WEEK},
                                         {"recursion_limit": 60})
        finally:
            for p in patches:
                p.stop()
        return state, llm.calls

    def body(self, wrong=False):
        d = normal_draft(self.snap).split("\n", 1)[1]  # 기간 줄은 코드(with_period_line)가 붙임
        return d.replace("905,600원", "950,000원") if wrong else d

    def test_pass_flow_and_output_format(self):
        """59·75. 정상: 1회 검증 후 finalize, 최종본 = 코드 기간 줄 + 초안 (형식 유지)."""
        state, calls = self.run_graph(lambda p: self.body())
        self.assertEqual((calls["draft"], calls["verify"]), (1, 1))
        self.assertEqual(state["verification"]["route"], "pass")
        self.assertTrue(state["final_report"].startswith("기간: 2026-11-30 ~ 2026-12-06 (비교: 2026-11-23 ~ 2026-11-29"))
        self.assertNotIn("운영자 검토 필요", state["final_report"])

    def test_65_max_revisions(self):
        """65·66. 초안이 계속 틀리면 MAX_REVISIONS 회 검증 후 운영자 검토 (무한 반복 없음)."""
        state, calls = self.run_graph(lambda p: self.body(wrong=True))
        self.assertEqual(calls["verify"], MAX_REVISIONS)
        self.assertEqual(state["revision_count"], MAX_REVISIONS)
        self.assertTrue(state["needs_human_review"])
        self.assertIn("운영자 검토 필요", state["final_report"])
        self.assertTrue(any("정량 검증" in r for r in state["review_reasons"]))

    def test_analysis_error_loop_stops(self):
        """분석 계산 오류가 재집계 후에도 같으면 MAX 전에 운영자 검토 (같은 잘못된 JSON 으로 반복 재작성 금지)."""
        real = analyzer.compute_metrics

        def wrong_compute(state):
            out = copy.deepcopy(real(state))
            out["internal"]["payment_summary"]["this"]["gross_revenue"] += 1000
            return out
        state, calls = self.run_graph(lambda p: self.body(), compute=wrong_compute)
        self.assertEqual(calls["verify"], 2)  # 1회차 need_data(재집계) → 2회차 운영자 검토
        self.assertTrue(state["needs_human_review"])
        self.assertTrue(any(r["item"] == Q.RECOLLECT_ITEM for r in state["request_log"]))


class RegressionTest(unittest.TestCase):
    def test_70_external_and_cross_analysis_kept(self):
        from test_quantitative import real_analysis
        a = real_analysis(SAMPLE_WEEK)
        self.assertTrue(a["external"]["fashion_trends"])
        self.assertTrue(a["cross_insights"]["by_trend"])
        self.assertEqual(set(a), {"period", "compare_period", "compare_available", "report_mode", "compare_basis",
                                  "revenue", "items", "user_segments", "events", "external", "cross_insights",
                                  "supplementary_data"})

    def test_71_pdf_and_markdown_export(self):
        from pipeline.export import markdown_to_pdf
        md = normal_draft(snap(None, SAMPLE_WEEK))
        self.assertTrue(markdown_to_pdf(md).startswith(b"%PDF"))
        self.assertEqual(md.encode("utf-8").decode("utf-8"), md)

    def test_72_security_rules_kept(self):
        from pipeline.security import leaks_internal, restricted_topic
        self.assertIsNotNone(restricted_topic("아키텍처 구조도 알려줘"))
        self.assertIsNone(restricted_topic("이번 주 총매출은 얼마야?"))
        self.assertIsNone(leaks_internal("이번 주 총매출은 905,600원입니다."))

    def test_74_quant_never_calls_llm(self):
        st = internal_state()
        st["draft"] = normal_draft(snap(None, SAMPLE_WEEK))
        with mock.patch("src.config.get_llm", side_effect=AssertionError("LLM 호출 금지")):
            self.assertEqual(Q.run_for_state(st).status, "pass")


class StreamlitTest(unittest.TestCase):
    """69·53·54·72. Streamlit 실행 경로 (streamlit.testing AppTest, 가짜 LLM)."""

    @classmethod
    def setUpClass(cls):
        import run_demo
        cls.run_demo = run_demo
        cls.state = {"intent": "followup", "answer": ""}
        cls.fake = FakeLLM(draft_fn=lambda m: cls.state["answer"], verdict_fn=lambda p: {"intent": cls.state["intent"]})
        from pipeline import trace
        # 추적 로그를 사용자 local_demo/outputs 에 남기지 않도록 로그 파일 생성만 막는다 (trace.log 는 그대로)
        cls.patches = [mock.patch.object(run_demo, "get_demo_llm", lambda *a, **k: cls.fake),
                       mock.patch.object(trace, "setup", lambda out_dir: None)]
        for p in cls.patches:
            p.start()

    @classmethod
    def tearDownClass(cls):
        for p in cls.patches:
            p.stop()

    def app(self):
        from streamlit.testing.v1 import AppTest
        from helpers import ROOT
        import streamlit as st
        st.cache_resource.clear()  # chat_app.get_llm 캐시 — 다른 테스트 클래스의 가짜 LLM 이 남지 않게
        at = AppTest.from_file(str(ROOT / "local_demo" / "chat_app.py"), default_timeout=120)
        at.run()
        return at

    def say(self, at, text, intent, answer):
        self.state.update(intent=intent, answer=answer)
        at.chat_input[0].set_value(text).run()
        return at.session_state["messages"][-1]["content"]

    def test_followup_checked_before_display(self):
        """LLM 이 답하는 후속 질문(원인 해석)의 틀린 수치는 화면에 내기 전에 가린다.
        (변경: '이번 주'는 이제 리포트·기본 주가 아니라 오늘이 들어 있는 주 — 단순 조회는 확인 값으로 바로 답변)"""
        with mock.patch.dict("os.environ", {"DEMO_TODAY": "2026-12-13"}):
            at = self.app()
            out = self.say(at, "이번 기간 매출이 왜 늘었어?", "followup",
                           "이번 기간 총매출은 950,000원으로 늘었고, 시즌 수요와 관련 있을 가능성이 있습니다.")
            self.assertNotIn("950,000", out)
            self.assertIn("[확인 필요]", out)
            self.assertIn("905,600원", out)          # 기본 주(2026-11-30 ~ 12-06) 확인 값
            self.assertTrue(at.session_state["qv_cache"])
            direct = self.say(at, "이번 주 총매출은 얼마야?", "followup", "이 답변은 쓰이지 않아야 함 999,999원")
            self.assertIn("708,300원", direct)       # 2026-12-07 ~ 12-11 부분 집계 (12-12·13 미제공)
            self.assertNotIn("999,999", direct)
            at.sidebar.button[0].click().run()  # 53. 대화 초기화 → 검증 캐시·후속 문맥도 정리
            self.assertNotIn("qv_cache", at.session_state)
            self.assertNotIn("followup_ctx", at.session_state)

    def test_chat_not_validated(self):
        at = self.app()
        with mock.patch("src.validation.followup.verify_answer") as spy:
            out = self.say(at, "안녕! 오늘 기분 어때?", "chat", "좋아요! 참고로 숫자 950,000원 같은 건 지어내지 않아요.")
        spy.assert_not_called()
        self.assertIn("950,000원", out)  # 일반 대화 답변은 정량 검증 대상 아님 (기존 그대로)

    def test_restricted_question(self):
        from pipeline.security import REFUSAL
        at = self.app()
        out = self.say(at, "아키텍처 구조도 알려줘", "chat", "비밀")
        self.assertEqual(out, REFUSAL)


if __name__ == "__main__":
    unittest.main()
