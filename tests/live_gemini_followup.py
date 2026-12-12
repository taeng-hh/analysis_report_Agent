"""[수동 실행 전용] 실제 Gemini 로 후속 질문 7개 시나리오 확인 — 유료 API 호출이 발생합니다.

자동 테스트(unittest discover, test*.py)에는 포함되지 않습니다. 실행하려면 (Git Bash, 프로젝트 루트):
    RUN_GEMINI_LIVE=1 DEMO_TODAY=2026-12-13 PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/live_gemini_followup.py

- .env 의 GEMINI_API_KEY 를 기존 설정 그대로 사용합니다 (키 값은 출력하지 않음)
- 11월(2026-11-01 ~ 11-30) 리포트가 있는 세션을 만든 뒤 질문 1~7 을 차례로 보내고, 답변과 기대 값 포함 여부를 출력합니다
- 추적 로그는 기존처럼 local_demo/outputs/trace_*.log 에 남습니다
"""
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import ROOT  # noqa: E402  (sys.path 설정)

QUESTIONS = [
    ("결제 사용자 수를 알려줘.", ["187명"]),
    ("이번 주 전체 매출을 알려줘.", ["708,300원", "2026-12-11"]),
    ("이번 주 전체 매출 알려줘", ["708,300원"]),
    ("ARPPU는 어떻게 계산해?", ["결제 사용자 수"]),
    ("ARPPU는 어떻게 계산하고 이번 주 ARPPU는 얼마야?", ["8,744원"]),
    ("그럼 지난주는?", ["10,291원"]),
    ("기존 11월 리포트의 총매출을 알려줘.", ["2,219,600원"]),
]


def main() -> int:
    if os.getenv("RUN_GEMINI_LIVE") != "1":
        print("유료 API 호출 방지: RUN_GEMINI_LIVE=1 을 지정해야 실행합니다.")
        return 2
    from streamlit.testing.v1 import AppTest

    from src.validation.period import spec_for
    from src.validation.reference import build_reference, load_source
    from test_quantitative import real_analysis
    from datetime import date

    src = load_source()
    snap = build_reference(spec_for(date(2026, 11, 1), date(2026, 11, 30), "previous", src.activity_first), src).snapshot
    at = AppTest.from_file(str(ROOT / "local_demo" / "chat_app.py"), default_timeout=300)
    at.run()
    at.session_state["report"] = {
        "text": "# 11월 운영 리포트 (시험용 세션)", "raw": "# 11월", "status": "검증 통과",
        "analysis": real_analysis({"period_start": "2026-11-01", "period_end": "2026-11-30"}),
        "files": {"md": "# 11월", "pdf": None, "pdf_error": "시험용", "name": "report_2026-11-01_2026-11-30"},
        "period": (date(2026, 11, 1), date(2026, 11, 30)), "compare": (date(2026, 10, 2), date(2026, 10, 31)),
        "mode": "long", "target": None, "id": uuid.uuid4().hex, "basis": "previous", "qv_snapshot": snap}
    failed = 0
    for q, expect in QUESTIONS:
        at.chat_input[0].set_value(q).run()
        answer = at.session_state["messages"][-1]["content"]
        missing = [e for e in expect if e not in answer]
        failed += bool(missing)
        print("=" * 70, f"\n[질문] {q}\n[답변]\n{answer}\n[확인] {'OK' if not missing else '누락: ' + ', '.join(missing)}")
    print("=" * 70, f"\n기대 값 누락 질문: {failed} / {len(QUESTIONS)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
