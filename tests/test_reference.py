"""원본 CSV 독립 재계산(reference.py) 테스트 — 합성 데이터(손 계산 정답) + 실제 샘플 데이터."""
import ast
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

from helpers import ROOT, SAMPLE_WEEK, basic_dataset, write_dataset

from src.validation.period import spec_from_state
from src.validation.reference import (SourceDataError, build_reference, data_version, load_source)

WEEK = {"period_start": "2027-02-01", "period_end": "2027-02-07"}
CUR = [("P1", "u1", "3900", "완료", "2027-02-01", "item"), ("P2", "u2", "2900", "완료", "2027-02-02", "item"),
       ("P3", "u3", "2900", "완료", "2027-02-03", "item"), ("P4", "u4", "1900", "완료", "2027-02-04", "item"),
       ("P5", "u5", "3900", "완료", "2027-02-05", "package"), ("P6", "u1", "2900", "환불", "2027-02-06", "item")]
PREV = [("P7", "u6", "3900", "완료", "2027-01-26", "item"), ("P8", "u7", "3900", "완료", "2027-01-27", "item"),
        ("P9", "u8", "2900", "완료", "2027-01-28", "item"), ("P10", "u9", "2900", "완료", "2027-01-29", "item"),
        ("P11", "u10", "1900", "완료", "2027-01-30", "pass")]


def snap(folder, state=WEEK):
    src = load_source(folder)
    return build_reference(spec_from_state(state, src.activity_first), src).snapshot


def v(s, key):
    e = s["values"][key]
    return Decimal(e["value"]) if e["status"] == "ok" else e["status"]


class SampleDataTest(unittest.TestCase):
    """27. 기존 샘플 데이터 기준 (2026-11-30 ~ 2026-12-06, 비교 2026-11-23 ~ 2026-11-29)."""

    @classmethod
    def setUpClass(cls):
        cls.s = snap(None, SAMPLE_WEEK)

    def test_sample_week_values(self):
        s = self.s
        self.assertEqual(s["compare_period"], "2026-11-23 ~ 2026-11-29")
        self.assertEqual(v(s, "current.gross_revenue"), 944200)
        self.assertEqual(v(s, "current.refund_amount"), 38600)
        self.assertEqual(v(s, "current.revenue"), 905600)
        self.assertEqual(v(s, "previous.revenue"), 597300)
        self.assertEqual(v(s, "current.payment_count"), 145)
        self.assertEqual(v(s, "current.paying_users"), 88)
        self.assertEqual(v(s, "current.active_users"), 849)
        self.assertEqual(round(v(s, "delta.revenue"), 1), Decimal("51.6"))

    def test_no_user_ids_in_snapshot(self):
        import json
        self.assertNotRegex(json.dumps(self.s, ensure_ascii=False), r"user_\d+")


class SyntheticTest(unittest.TestCase):
    """손으로 계산한 정답과 비교 (총매출 = 완료 합계 − 환불 합계, ARPPU = 총매출 ÷ 결제 사용자, 전환율 = 결제 ÷ 활성 × 100)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = basic_dataset(Path(self.tmp.name), extra_payments=CUR + PREV)

    def tearDown(self):
        self.tmp.cleanup()

    def test_formulas(self):
        s = snap(self.folder)
        self.assertEqual(v(s, "current.gross_revenue"), 15500)
        self.assertEqual(v(s, "current.refund_amount"), 2900)
        self.assertEqual(v(s, "current.refund_count"), 1)
        self.assertEqual(v(s, "current.revenue"), 12600)
        self.assertEqual(v(s, "current.payment_count"), 5)
        self.assertEqual(v(s, "current.paying_users"), 5)          # 경계값 5명은 공개
        self.assertEqual(v(s, "current.active_users"), 20)
        self.assertEqual(v(s, "current.arppu"), 2520)
        self.assertEqual(v(s, "current.conversion_pct"), 25)
        self.assertEqual(v(s, "previous.revenue"), 15500)
        self.assertEqual(round(v(s, "delta.revenue"), 1), Decimal("-18.7"))
        self.assertEqual(v(s, "delta.conversion_pct"), 0)
        self.assertEqual(v(s, "current.product.package"), 3900)
        self.assertEqual(round(v(s, "current.share.package"), 1), Decimal("31.0"))  # 3900 / 12600 (기존 정책: 분모 총매출)

    def test_masked_small_groups_and_derived(self):
        """23·24. 결제 사용자 1~4명 → 인원·ARPPU·전환율·증감 모두 masked (실제 값 미보관)."""
        folder = basic_dataset(Path(self.tmp.name) / "m", extra_payments=CUR[:3] + PREV)
        s = snap(folder)
        for key in ("current.paying_users", "current.arppu", "current.conversion_pct", "delta.paying_users",
                    "delta.arppu", "delta.conversion_pct"):
            self.assertEqual(v(s, key), "masked", key)
        self.assertNotIn("value", s["values"]["current.paying_users"])
        self.assertEqual(v(s, "current.revenue"), 9700)  # 금액은 가리지 않음

    def test_zero_denominators(self):
        """17. 비교 기간 결제 0건 → 증감률 '비교 불가'(na), 결제 0명 ARPPU·전환율 0 (기존 정책)."""
        folder = basic_dataset(Path(self.tmp.name) / "z", extra_payments=CUR)
        s = snap(folder)
        self.assertEqual(v(s, "previous.revenue"), 0)
        self.assertEqual(v(s, "delta.revenue"), "na")
        self.assertEqual(v(s, "previous.arppu"), 0)
        self.assertEqual(v(s, "previous.conversion_pct"), 0)

    def test_missing_vs_zero(self):
        """22. 데이터 범위 안 결제 0건 = 실제 0, 활동 데이터 범위 밖 = unknown(0 으로 확정하지 않음)."""
        folder = basic_dataset(Path(self.tmp.name) / "r", start=date(2027, 2, 1), end=date(2027, 2, 7), extra_payments=CUR)
        s = snap(folder, {"period_start": "2027-02-01", "period_end": "2027-02-07"})
        self.assertEqual(s["compare_period"], None)                        # 비교 기간 데이터 없음
        self.assertEqual(v(s, "previous.revenue"), "no_compare")
        s2 = snap(folder, {"period_start": "2027-02-03", "period_end": "2027-02-20"})  # 끝이 범위 밖
        self.assertEqual(v(s2, "current.revenue"), "unknown")
        folder3 = basic_dataset(Path(self.tmp.name) / "q", extra_payments=())
        self.assertEqual(v(snap(folder3), "current.revenue"), 0)          # 범위 안 결제 없음 = 실제 0

    def test_gap_day_is_not_zero_activity(self):
        """접속 기록이 하루도 없는 날이 있으면 활성 사용자 수는 검증 불가(unknown)."""
        sessions = [(f"u{n}", d) for d in (date(2027, 1, 20) + __import__("datetime").timedelta(days=i) for i in range(30))
                    for n in range(1, 21) if d != date(2027, 2, 3)]
        folder = write_dataset(Path(self.tmp.name) / "g", payments=CUR, sessions=sessions)
        s = snap(folder)
        self.assertEqual(v(s, "current.active_users"), "unknown")
        self.assertEqual(v(s, "current.revenue"), 12600)

    def test_ranking_ties_masked_and_free(self):
        """25·26. 동점 그룹, 가린 인원 4.5 정렬(기존 정책), 무료 아이템은 유료 순위에서 제외."""
        d = "2027-02-02"
        logs = ([(f"u{n}", "I010", d) for n in range(1, 7)] + [(f"u{n}", "I011", d) for n in range(1, 7)]
                + [(f"u{n % 3 + 1}", "I012", d) for n in range(9)] + [(f"u{n}", "I013", d) for n in range(1, 5)]
                + [(f"u{n}", "I001", d) for n in range(1, 21)])
        folder = basic_dataset(Path(self.tmp.name) / "k", extra_payments=CUR, extra_logs=logs)
        s = snap(folder)
        paid = [(r["item_id"], r["group"]) for r in s["ranking_paid"]]
        self.assertEqual([i for i, _ in paid], ["I010", "I011", "I012", "I013"])
        self.assertEqual(paid[0][1], paid[1][1])                 # I010·I011 동점
        self.assertNotEqual(paid[2][1], paid[3][1])              # 가린 값끼리는 착용 횟수(9 > 4)로 정렬
        self.assertEqual(s["ranking_all"][0]["item_id"], "I001")  # 전체 순위에는 무료 포함
        self.assertNotIn("I001", [i for i, _ in paid])
        self.assertEqual(s["values"]["item.I012.current.wear_users"]["status"], "masked")


class SourceValidationTest(unittest.TestCase):
    """18~21. 필수 CSV·컬럼, 중복 payment_id, 금액·상태·날짜 형식."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def assertCode(self, code, **kw):
        folder = write_dataset(self.root / code, sessions=[("u1", "2027-02-01")], **kw)
        with self.assertRaises(SourceDataError) as cm:
            load_source(folder)
        self.assertEqual(cm.exception.code, code)
        self.assertNotIn("u1", str(cm.exception))  # 오류 문구에 사용자 값 없음

    def test_missing_file(self):
        self.assertCode("missing_file", skip_files=("payments.csv",))

    def test_missing_column(self):
        self.assertCode("missing_column", drop_columns={"payments.csv": ("amount_krw",)})

    def test_duplicate_payment_id(self):
        self.assertCode("duplicate_payment_id", payments=[("P1", "u1", "100", "완료", "2027-02-01", "item")] * 2)

    def test_bad_amount(self):
        self.assertCode("bad_amount", payments=[("P1", "u1", "1,000", "완료", "2027-02-01", "item")])

    def test_bad_status(self):
        self.assertCode("bad_status", payments=[("P1", "u1", "1000", "취소", "2027-02-01", "item")])

    def test_bad_date(self):
        self.assertCode("bad_date", payments=[("P1", "u1", "1000", "완료", "2027/02/01", "item")])


class IndependenceTest(unittest.TestCase):
    def test_does_not_use_analyzer_code(self):
        """독립 계산: reference.py 는 pandas·수집/지표 코드를 import 하지 않고, 그 함수가 망가져도 같은 값을 낸다."""
        tree = ast.parse((ROOT / "src/validation/reference.py").read_text(encoding="utf-8"))
        imported = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {
            a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertFalse({m for m in imported if m.startswith(("pandas", "local_demo", "pipeline", "src.agents"))})
        import pipeline.collectors as col
        import pipeline.metrics as met
        boom = mock.Mock(side_effect=AssertionError("분석 코드 호출 금지"))
        with mock.patch.object(met, "compute_metrics", boom), mock.patch.object(col, "_payment_block", boom), \
                mock.patch.object(col, "collect_internal", boom):
            s = snap(None, SAMPLE_WEEK)
        self.assertEqual(v(s, "current.revenue"), 905600)

    def test_data_version_changes_with_file(self):
        with tempfile.TemporaryDirectory() as t:
            folder = basic_dataset(Path(t), extra_payments=CUR)
            before = data_version(folder)
            self.assertEqual(before, load_source(folder).version)
            basic_dataset(Path(t), extra_payments=CUR[:2])
            self.assertNotEqual(before, data_version(folder))


if __name__ == "__main__":
    unittest.main()
