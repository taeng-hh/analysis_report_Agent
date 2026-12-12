"""기간 검증 테스트 (요구사항 C 그룹 27~40) — 주간·단기·장기·월간·2월/윤년·전년 동기·비교 없음·구간 중복 제거."""
import copy
import tempfile
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from helpers import basic_dataset, write_dataset
from test_quantitative import real_analysis
from test_reference import snap, v

from src.validation import period as P
from src.validation.extractors import markdown_claims
from src.validation.quantitative import check_claims, evaluate, extraction_context


def spec(s, e, basis="previous", first=None):
    return P.spec_for(date.fromisoformat(s), date.fromisoformat(e), basis, first)


class PolicyTest(unittest.TestCase):
    def test_constants_match_collectors(self):
        """기간 정책 상수가 수집 단계와 같은지 (어긋나면 검증 기준이 달라짐)."""
        import pipeline.collectors as col
        self.assertEqual((P.LONG_MIN_DAYS, P.WEEKLY_BUCKET_MAX_DAYS, P.PARTIAL_BUCKET_RATIO),
                         (col.LONG_MIN_DAYS, col.WEEKLY_BUCKET_MAX_DAYS, col.PARTIAL_BUCKET_RATIO))

    def test_same_policy_as_collectors_on_many_periods(self):
        """독립 구현이 기존 날짜 정책(compare_of·buckets_of)과 같은 결과를 내는지 — 여러 시작일·길이·비교 기준."""
        import pipeline.collectors as col
        for start in (date(2027, 1, 1) + timedelta(days=k * 37) for k in range(12)):
            for length in (1, 7, 13, 14, 28, 29, 30, 31, 56, 57, 90, 120):
                end = start + timedelta(days=length - 1)
                for basis in ("previous", "yoy"):
                    self.assertEqual(P.compare_period(start, end, basis), col.compare_of((start, end), basis))
                unit, buckets = P.split_buckets(start, end)
                cu, cb = col.buckets_of((start, end))
                self.assertEqual(unit, cu)
                self.assertEqual([(b.label, b.start, b.end, b.std_days) for b in buckets], cb)
        self.assertEqual(P.minus_year(date(2028, 2, 29)), col._minus_year(date(2028, 2, 29)))


class PeriodTypesTest(unittest.TestCase):
    def test_weekly_7_days(self):
        """27. 7일 주간: 비교 = 직전 7일."""
        s = spec("2026-11-30", "2026-12-06")
        self.assertEqual((s.mode, s.compare), ("weekly", (date(2026, 11, 23), date(2026, 11, 29))))

    def test_short_13_days(self):
        """28. 13일 단기: 주간 모드, 비교 = 직전 13일, 구간 없음."""
        s = spec("2026-11-24", "2026-12-06")
        self.assertEqual((s.mode, s.compare[0], s.buckets), ("weekly", date(2026, 11, 11), ()))

    def test_long_14_days_boundary(self):
        """29. 14일 경계: 장기 모드, 7일 구간 2개."""
        s = spec("2026-11-23", "2026-12-06")
        self.assertEqual(s.mode, "long")
        self.assertEqual([b.status for b in s.buckets], ["전체", "전체"])

    def test_long_30_days_partial(self):
        """30·38. 30일: 주별 5구간, 마지막 2일은 부분 구간."""
        s = spec("2026-11-01", "2026-11-30")
        self.assertEqual(len(s.buckets), 5)
        self.assertEqual(s.buckets[-1].status, "부분 구간(2일)")
        self.assertEqual(P.check_buckets(s), [])

    def test_monthly_keeps_same_length_compare(self):
        """31. 월간 요청이어도 비교 기간을 임의로 이전 달로 바꾸지 않음 (기존 정책: 직전 같은 길이)."""
        s = spec("2026-11-01", "2026-11-30")
        self.assertEqual(s.compare, (date(2026, 10, 2), date(2026, 10, 31)))
        self.assertNotEqual(s.compare, (date(2026, 10, 1), date(2026, 10, 31)))

    def test_february_28_29(self):
        """32. 2월 28일·29일 (윤년)."""
        a, b = spec("2027-02-01", "2027-02-28"), spec("2028-02-01", "2028-02-29")
        self.assertEqual((a.days, len(a.buckets), a.compare), (28, 4, (date(2027, 1, 4), date(2027, 1, 31))))
        self.assertEqual((b.days, len(b.buckets), b.buckets[-1].status), (29, 5, "부분 구간(1일)"))

    def test_months_30_31_and_monthly_buckets(self):
        """33. 30일·31일 달, 56일 초과면 달력 월별 구간 (월 기준 일수는 그 달 일수)."""
        self.assertEqual(spec("2027-04-01", "2027-04-30").days, 30)
        self.assertEqual(spec("2027-03-01", "2027-03-31").days, 31)
        s = spec("2027-01-15", "2027-04-30")
        self.assertEqual(s.unit, "월")
        self.assertEqual([(b.label, b.std_days, b.status) for b in s.buckets],
                         [("2027년 1월", 31, "부분 구간(17일)"), ("2027년 2월", 28, "전체"), ("2027년 3월", 31, "전체"),
                          ("2027년 4월", 30, "전체")])

    def test_yoy(self):
        """34·35. 전년 동기 (윤년 2/29 → 전년 2/28), 직전 기간으로 바꾸지 않음."""
        self.assertEqual(spec("2026-11-01", "2026-11-30", "yoy").compare, (date(2025, 11, 1), date(2025, 11, 30)))
        self.assertEqual(spec("2028-02-01", "2028-02-29", "yoy").compare, (date(2027, 2, 1), date(2027, 2, 28)))
        self.assertEqual(spec("2028-02-29", "2028-03-06", "yoy").compare, (date(2027, 2, 28), date(2027, 3, 6)))

    def test_no_compare(self):
        """36. 비교 기간 데이터가 없으면 compare=None (0 으로 대체하지 않음)."""
        s = spec("2026-10-01", "2026-11-30", first=date(2026, 10, 1))
        self.assertIsNone(s.compare)
        self.assertEqual(s.wanted_compare[1], date(2026, 9, 30))


class SyntheticLongYoyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        # 37. 구간별 사용자 중복: 1주차 u1~u20, 2주차 u1~u21 (u21 새로 접속) → 전체 21명, 구간 20·21명
        sessions = ([(f"u{n}", d) for d in (date(2027, 1, 4) + timedelta(days=i) for i in range(7)) for n in range(1, 21)]
                    + [(f"u{n}", d) for d in (date(2027, 1, 11) + timedelta(days=i) for i in range(7)) for n in range(1, 22)]
                    + [(f"u{n}", d) for d in (date(2026, 12, 21) + timedelta(days=i) for i in range(14)) for n in range(1, 11)])
        pays = [(f"P{k}", f"u{k % 6 + 1}", "1000", "완료", f"2027-01-{4 + k:02d}", "item") for k in range(10)]
        cls.long_folder = write_dataset(root / "long", payments=pays, sessions=sessions)
        # 34·35. 전년 동기: 2026-11 / 2027-11 결제, 접속은 2026-11-01 ~ 2027-11-30 매일 20명
        yoy_pay = [("A1", "u1", "5000", "완료", "2026-11-03", "item"), ("A2", "u2", "5000", "완료", "2026-11-04", "item"),
                   ("B1", "u1", "4000", "완료", "2027-11-03", "item"), ("B2", "u2", "4000", "완료", "2027-11-05", "item"),
                   ("B3", "u3", "4000", "완료", "2027-11-06", "item"), ("B4", "u4", "4000", "완료", "2027-11-07", "item"),
                   ("B5", "u5", "4000", "완료", "2027-11-08", "item")]
        cls.yoy_folder = basic_dataset(root / "yoy", start=date(2026, 11, 1), end=date(2027, 11, 30), extra_payments=yoy_pay)
        leap_pay = [("L1", "u1", "1000", "완료", "2027-02-28", "item"), ("L2", "u2", "1000", "완료", "2028-02-29", "item")]
        cls.leap_folder = basic_dataset(root / "leap", start=date(2027, 2, 1), end=date(2028, 3, 31), extra_payments=leap_pay)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_bucket_user_dedup(self):
        """37. 전체 기간 활성 사용자 = 고유 user_id (구간 값의 합이 아님)."""
        s = snap(self.long_folder, {"period_start": "2027-01-04", "period_end": "2027-01-17"})
        self.assertEqual(v(s, "current.active_users"), 21)
        self.assertEqual([b["active_users"]["value"] for b in s["buckets"]], ["20", "21"])
        draft = "기간: 2027-01-04 ~ 2027-01-17\n## 2. 기간 전체 지표\n- 활성 사용자 수: 41명"  # 구간 합산 오류
        r = evaluate(s, None, draft)
        self.assertIn("current.active_users", {f.key for f in r.findings})

    def test_bucket_table_and_week_avg(self):
        """장기 리포트 구간 표·주 평균 검증 (VC-09-1)."""
        s = snap(self.long_folder, {"period_start": "2027-01-04", "period_end": "2027-01-17"})
        b1, b2 = s["buckets"]
        table = ["| 구간 | 기간 | 총매출(원) | 결제 사용자 수(명) | 활성 사용자 수(명) |", "|---|---|---|---|---|",
                 f"| {b1['label']} | {b1['period']} | 7,000 | 6 | 20 |", f"| {b2['label']} | {b2['period']} | 3,000 | 5명 미만 | 21 |"]
        claims = markdown_claims("\n".join(table), extraction_context(s), "draft")
        checked, matched, _, findings = check_claims(claims, s)
        self.assertEqual((checked, matched), (6, 6), [f.feedback for f in findings])
        bad = "\n".join(table).replace("| 7,000 |", "| 8,000 |")
        _, _, _, findings = check_claims(markdown_claims(bad, extraction_context(s), "draft"), s)
        self.assertTrue(any(f.feedback.startswith("[VC-09-1]") for f in findings))
        self.assertEqual(Decimal(s["values"]["week_avg.current.revenue"]["value"]), 5000)  # 10,000원 ÷ 2주

    def test_yoy_reference(self):
        """34. 전년 동기 매출·증감률."""
        s = snap(self.yoy_folder, {"period_start": "2027-11-01", "period_end": "2027-11-30", "compare_basis": "yoy"})
        self.assertEqual(s["compare_period"], "2026-11-01 ~ 2026-11-30")
        self.assertEqual((v(s, "current.revenue"), v(s, "previous.revenue")), (20000, 10000))
        self.assertEqual(v(s, "delta.revenue"), 100)
        self.assertEqual(v(s, "previous.paying_users"), "masked")  # 2명 → 가림
        prev = snap(self.yoy_folder, {"period_start": "2027-11-01", "period_end": "2027-11-30"})
        self.assertNotEqual(prev["compare_period"], s["compare_period"])  # 40. 비교 기준이 바뀌면 기준값도 바뀜

    def test_yoy_leap(self):
        """35. 윤년 2/29 기간의 전년 동기 = 2/28 (기존 정책)."""
        s = snap(self.leap_folder, {"period_start": "2028-02-29", "period_end": "2028-02-29", "compare_basis": "yoy"})
        self.assertEqual(s["compare_period"], "2027-02-28 ~ 2027-02-28")
        self.assertEqual((v(s, "current.revenue"), v(s, "previous.revenue")), (1000, 1000))

    def test_yoy_missing_not_replaced(self):
        """전년 동기 데이터가 없으면 직전 기간·0 으로 대체하지 않음 (no_compare)."""
        s = snap(self.yoy_folder, {"period_start": "2027-03-01", "period_end": "2027-03-31", "compare_basis": "yoy"})
        self.assertIsNone(s["compare_period"])
        self.assertEqual(v(s, "previous.revenue"), "no_compare")
        r = evaluate(s, None, "기간: 2027-03-01 ~ 2027-03-31\n- 총매출: 0원 (전년 동기 0원, +0.0%)")
        self.assertTrue(any(f.key in ("previous.revenue", "delta.revenue") for f in r.findings))

    def test_reference_follows_period_change(self):
        """39. 분석 기간이 바뀌면 기준값도 다시 계산된다."""
        a = snap(self.long_folder, {"period_start": "2027-01-04", "period_end": "2027-01-10"})
        b = snap(self.long_folder, {"period_start": "2027-01-11", "period_end": "2027-01-17"})
        self.assertNotEqual(v(a, "current.revenue"), v(b, "current.revenue"))
        self.assertEqual(v(a, "current.revenue") + v(b, "current.revenue"), 10000)


class SampleLongTest(unittest.TestCase):
    """실제 샘플 데이터: 30일 장기·비교 없는 장기·전년 동기(샘플에는 전년 접속 데이터가 없어 비교 없음)."""

    def test_long_reports_against_real_analysis(self):
        for st in ({"period_start": "2026-11-01", "period_end": "2026-11-30"},
                   {"period_start": "2026-10-01", "period_end": "2026-11-30"},
                   {"period_start": "2026-11-01", "period_end": "2026-11-30", "compare_basis": "yoy"}):
            with self.subTest(st=st):
                s, a = snap(None, st), real_analysis(st)
                r = evaluate(s, a, None)
                self.assertEqual(r.status, "pass", [f.feedback for f in r.findings])
                self.assertGreater(len([1 for c in [k for k in s["values"] if k.startswith("week_avg")]]), 0)

    def test_bucket_prose_per_claim(self):
        """장기 리포트 본문: 한 문장에 여러 구간('10월 …, 11월 …', '1주차 …, 4주차 …')이 있어도 값마다 자기 구간과 대조."""
        s = snap(None, {"period_start": "2026-10-01", "period_end": "2026-11-30"})
        d = ("기간: 2026-10-01 ~ 2026-11-30 (비교: 없음 — 비교 기간 데이터가 없어 기간 안 구간 추이로 판단)\n"
             "- 총매출(원): 4,061,700원\n- 10월 총매출은 1,842,100원, 11월 총매출은 2,219,600원으로 상승했습니다.")
        self.assertEqual(evaluate(s, None, d).status, "pass")
        self.assertEqual(evaluate(s, None, d.replace("2,219,600원으로", "2,319,600원으로")).status, "draft_error")
        s2 = snap(None, {"period_start": "2026-11-01", "period_end": "2026-11-30"})
        d2 = ("기간: 2026-11-01 ~ 2026-11-30 (비교: 2026-10-02 ~ 2026-10-31, 직전 같은 길이 기간)\n"
              "- 총매출(원): 2,219,600원 (비교 기간 1,806,100원, +22.9%)\n"
              "- 1주차(11/01~11/07) 총매출 470,800원, 4주차 총매출 596,200원으로 증가했습니다.")
        r = evaluate(s2, None, d2)
        self.assertEqual((r.status, r.checked), ("pass", 5))

    def test_partial_bucket_status_and_bucket_list(self):
        """38. 부분 구간 표기·구간 목록 변경 감지."""
        st = {"period_start": "2026-11-01", "period_end": "2026-11-30"}
        s, a = snap(None, st), real_analysis(st)
        bad = copy.deepcopy(a)
        bad["trend"]["구간"][-1]["구간 상태"] = "전체"
        self.assertEqual(evaluate(s, bad, None).status, "analysis_error")
        bad2 = copy.deepcopy(a)
        bad2["trend"]["구간"].pop()
        self.assertTrue(any(f.key == "buckets" for f in evaluate(s, bad2, None).findings))


if __name__ == "__main__":
    unittest.main()
