"""후속 질문 정량 검증 테스트 (요구사항 E 그룹 46~58 + 캐시 무효화 73)."""
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from helpers import basic_dataset
from test_reference import CUR, PREV, snap

from src.validation import followup as F
from src.validation.reference import load_source

REPORT = (date(2026, 11, 30), date(2026, 12, 6))


class Spy:
    """원본 독립 재계산(load_source) 호출 횟수 기록 — 실제 계산은 그대로 수행 (Mock 으로 대체하지 않음)."""

    def __init__(self, folder=None):
        self.calls, self.folder = 0, folder

    def __call__(self):
        self.calls += 1
        return load_source(self.folder)


class FollowupTest(unittest.TestCase):
    def ask(self, answer, question="질문", ctx=None, cache=None, **kw):
        self.spy = kw.pop("loader", None) or Spy()
        return F.verify_answer(answer, question, ctx or F.FollowupContext("r1", REPORT), {} if cache is None else cache,
                               loader=self.spy, **kw)

    def test_revenue_question(self):
        """46. 매출 수치 질문 — 맞으면 그대로, 틀리면 Python 확인 값으로 단순 사실 답변 교체."""
        r = self.ask("이번 주 총매출은 905,600원입니다.", "이번 주 총매출은 얼마야?")
        self.assertEqual((r.status, r.text), ("pass", "이번 주 총매출은 905,600원입니다."))
        r = self.ask("이번 주 총매출은 950,000원입니다.", "이번 주 총매출은 얼마야?")
        self.assertEqual(r.status, "corrected")
        self.assertIn("905,600원", r.text)
        self.assertNotIn("950,000", r.text)

    def test_change_rate_question(self):
        """47. 증감률 질문."""
        self.assertEqual(self.ask("매출이 전주 대비 51.6% 증가했습니다.").status, "pass")
        r = self.ask("매출이 전주 대비 41.6% 증가했습니다.")
        self.assertEqual(r.status, "corrected")
        self.assertIn("+51.6%", r.text)

    def test_payers_and_refund_and_arppu(self):
        """48. 결제 사용자 수·환불 금액·ARPPU·전환율·활성 사용자 질문."""
        ok = "결제 사용자 수는 88명, 환불 금액은 38,600원, ARPPU는 10,291원, 결제 전환율은 10.4%, 활성 사용자 수는 849명입니다."
        self.assertEqual(self.ask(ok).status, "pass")
        r = self.ask(ok.replace("88명", "98명"))
        self.assertIn("88명", r.text)

    def test_ranking_question(self):
        """49. 인기 아이템 순위 질문."""
        self.assertEqual(self.ask("가장 인기 있는 유료 아이템은 플리츠 미니스커트입니다.").status, "pass")
        r = self.ask("인기 TOP3는 1위 산타 원피스, 2위 타탄 체크 머플러, 3위 플리츠 미니스커트입니다.")
        self.assertEqual(r.status, "corrected")
        self.assertIn("1. 플리츠 미니스커트", r.text)

    def test_reuse_report_snapshot(self):
        """50. 기존 리포트의 검증된 기준값 재사용 — 원본 재계산 없음."""
        report_snap = snap(None, {"period_start": "2026-11-30", "period_end": "2026-12-06"})
        ctx = F.FollowupContext("r1", REPORT, snapshot=report_snap)
        r = self.ask("총매출은 905,600원입니다.", ctx=ctx)
        self.assertEqual((r.status, r.reused, r.computed, self.spy.calls), ("pass", True, False, 0))

    def test_new_period_recomputed(self):
        """51. 질문이 다른 기간을 명시하면 그 기간으로 독립 재계산."""
        report_snap = snap(None, {"period_start": "2026-11-30", "period_end": "2026-12-06"})
        ctx = F.FollowupContext("r1", REPORT, snapshot=report_snap)
        r = self.ask("11월 총매출은 2,219,600원입니다.", ctx=ctx, question_period=(date(2026, 11, 1), date(2026, 11, 30)))
        self.assertEqual((r.status, r.computed, self.spy.calls), ("pass", True, 1))

    def test_new_report_does_not_reuse(self):
        """52·53. 새 리포트(다른 ID)·대화 초기화(빈 캐시) → 이전 기준값 미사용."""
        cache = {}
        self.ask("총매출은 905,600원입니다.", cache=cache)
        self.assertEqual(self.spy.calls, 1)
        self.ask("총매출은 905,600원입니다.", cache=cache)
        self.assertEqual(self.spy.calls, 0)  # 같은 리포트 → 캐시 재사용 (새 Spy)
        r = self.ask("총매출은 905,600원입니다.", ctx=F.FollowupContext("r2", REPORT), cache=cache)
        self.assertTrue(r.computed)
        cache.clear()  # 대화 초기화(st.session_state.clear)와 같은 효과
        self.assertTrue(self.ask("총매출은 905,600원입니다.", cache=cache).computed)

    def test_chat_and_definition_not_invoked(self):
        """54·55. 일반 대화·지표 정의 질문은 기준값 계산을 호출하지 않음 (예시 수치 포함)."""
        self.assertEqual(F.question_kind("안녕하세요"), "other")
        self.assertEqual(F.question_kind("ARPPU의 정의가 뭐야?"), "definition")
        self.assertEqual(F.question_kind("결제 전환율은 어떻게 계산해?"), "definition")
        self.assertEqual(F.question_kind("이번 주 총매출은 얼마야?"), "numeric")
        for q, a in [("안녕하세요", "안녕하세요! 무엇을 도와드릴까요?"),
                     ("ARPPU의 정의가 뭐야?", "ARPPU는 총매출 ÷ 결제 사용자 수입니다. 예를 들어 총매출 100,000원, 결제 사용자 10명이면 10,000원입니다."),
                     ("결제 전환율은 어떻게 계산해?", "결제 전환율 = 결제 사용자 수 ÷ 활성 사용자 수 × 100 입니다."),
                     ("첫 번째 운영 제안을 설명해줘", "1번 제안은 12월 2주차에 메인 배너 2번 슬롯에 세트를 노출하는 것입니다. 목표 매출은 1,000,000원입니다.")]:
            with self.subTest(q=q):
                r = self.ask(a, q)
                self.assertEqual((r.status, r.text, self.spy.calls), ("skipped", a, 0))

    def test_qualitative_answer_with_numbers(self):
        """56. 정성 질문이어도 답변의 실적 수치는 검증. 틀리면 숫자를 가리고 해석과 확인 사실을 구분."""
        good = "이번 주 매출은 905,600원으로 전주 대비 51.6% 증가했습니다. 시즌 아이템 수요와 관련 있을 가능성이 있습니다."
        self.assertEqual(self.ask(good, "이번 주 매출이 증가한 원인을 알려줘").status, "pass")
        r = self.ask(good.replace("51.6%", "61.6%"), "이번 주 매출이 증가한 원인을 알려줘")
        self.assertEqual(r.status, "flagged")
        self.assertNotIn("61.6", r.text)
        self.assertIn("[확인 필요]", r.text)
        self.assertIn("검증되지 않은 해석", r.text)
        self.assertIn("+51.6%", r.text)

    def test_wrong_followup_detected(self):
        """57. 잘못된 후속 답변 수치 탐지 (단위 포함)."""
        r = self.ask("이번 주 결제 건수는 145명입니다.")
        self.assertTrue(any(f.kind == "unit" for f in r.findings))

    def test_session_separation(self):
        """58. 세션별 캐시 분리 — 다른 세션 캐시를 쓰지 않음."""
        a, b = {}, {}
        self.ask("총매출은 905,600원입니다.", cache=a)
        r = self.ask("총매출은 905,600원입니다.", cache=b)
        self.assertTrue(r.computed)
        self.assertEqual(len(a), 1)
        self.assertEqual(len(b), 1)
        for snapshot in list(a.values()) + list(b.values()):  # 캐시에는 공개용 기준값만 (사용자 ID 없음)
            self.assertNotRegex(str(snapshot), r"user_\d+")

    def test_data_change_invalidates_cache(self):
        """73. 원본 데이터 버전이 바뀌면 캐시 재사용 안 함."""
        cache = {}
        self.ask("총매출은 905,600원입니다.", cache=cache, version_fn=lambda: "v-old")
        r = self.ask("총매출은 905,600원입니다.", cache=cache, version_fn=lambda: "v-new")
        self.assertTrue(r.computed)
        self.assertFalse(any("|v-old|" in k for k in cache))

    def test_masked_answer_and_unverifiable(self):
        """마스킹: 5명 미만 인원이 숫자로 나오면 숫자만 가림 (실제 값 미노출). 범위 밖 기간은 검증 불가 안내."""
        with tempfile.TemporaryDirectory() as t:
            folder = basic_dataset(Path(t), extra_payments=CUR[:3] + PREV)
            ctx = F.FollowupContext("m", (date(2027, 2, 1), date(2027, 2, 7)))
            r = self.ask("결제 사용자 수는 3명입니다.", ctx=ctx, loader=Spy(folder), names={},
                         version_fn=lambda: "synthetic")
            self.assertEqual(r.text, "결제 사용자 수는 5명 미만입니다.")
            r = self.ask("총매출은 1,000원입니다.", ctx=F.FollowupContext("x", (date(2027, 6, 1), date(2027, 6, 7))),
                         loader=Spy(folder), names={}, version_fn=lambda: "synthetic")
            self.assertEqual(r.status, "unverifiable")
            self.assertIn("검증하지 못했습니다", r.text)

    def test_error_is_not_pass(self):
        """검증 실행 오류는 통과로 처리하지 않고 안내."""
        def broken():
            raise RuntimeError("boom")
        r = F.verify_answer("총매출은 905,600원입니다.", "", F.FollowupContext("r", REPORT), {}, loader=broken)
        self.assertEqual(r.status, "error")
        self.assertIn("검증하지 못했습니다", r.text)

    def test_no_llm_call(self):
        """74. 후속 정량 검증은 LLM 을 호출하지 않음."""
        with mock.patch("src.config.get_llm", side_effect=AssertionError("LLM 호출 금지")):
            self.assertEqual(self.ask("이번 주 총매출은 950,000원입니다.").status, "corrected")


if __name__ == "__main__":
    unittest.main()
