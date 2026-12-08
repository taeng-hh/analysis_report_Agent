"""로컬 데모 실행: DB·수집 LLM 없이 CSV → 분석 Agent → 검증 Agent → 최종 리포트.

실행 (프로젝트 루트에서):
    .venv\\Scripts\\python.exe local_demo\\run_demo.py            # 전체 실행 (LLM 사용: 분석 초안·검증)
    .venv\\Scripts\\python.exe local_demo\\run_demo.py --no-llm   # 수집·지표 계산까지만 (LLM 호출 없음)
    챗봇(웹)으로 실행하려면 local_demo/chat_app.py 참고 — 같은 run_report() 를 사용한다.

결과: local_demo/outputs/
    1_internal_data.json   수집 단계 산출물 (집계 통계만, 개인정보 없음)
    2_external_data.json   외부 데이터 (출처 포함, 출처 없는 항목은 excluded)
    3_analysis.json        코드로 계산한 지표·판정·교차분석 (LLM 입력)
    4_draft_rN.md          회차별 초안
    5_verification.json    회차별 검증 결과 (route / feedback)
    report.md              최종 리포트 (+ 출처 링크 부록)

⚠️ 팀 코드(src/)는 수정하지 않고, 수집 노드와 compute_metrics 만 데모용으로 교체한다.
"""
import json
import os
import sys
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.chdir(ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from pipeline.collectors import DATA, collect_external, collect_internal  # noqa: E402
from pipeline.metrics import compute_metrics  # noqa: E402

OUT = Path(__file__).resolve().parent / "outputs"
DEMO_MODEL = os.getenv("DEMO_LLM_MODEL", "gemini-flash-latest")
MAX_REVISIONS = os.getenv("MAX_REVISIONS", "3")


def dump(name: str, obj) -> None:
    (OUT / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def get_demo_llm(**kwargs):
    """.env 의 GEMINI_API_KEY 로 Gemini 사용 (src/config.py 는 Anthropic 기준이라 데모에서만 교체)."""
    from langchain_google_genai import ChatGoogleGenerativeAI
    return ChatGoogleGenerativeAI(model=DEMO_MODEL, api_key=os.environ["GEMINI_API_KEY"], temperature=0.2, **kwargs)


def as_text(content) -> str:
    if isinstance(content, list):
        return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return content


def source_appendix() -> str:
    import csv
    lines = ["", "---", "", "### 부록 — 외부 데이터 출처 링크", "",
             "| ID | 항목 | 출처 | 등급 | 게시일 | 링크 |", "|---|---|---|---|---|---|"]
    for name, key in (("fashion_trends.csv", "keyword"), ("popular_characters.csv", "character_name")):
        with open(DATA / "external" / name, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                if r["source_name"]:
                    rid = r.get("trend_id") or r.get("char_id")
                    lines.append(f"| {rid} | {r[key]} | {r['source_name']} | {r['source_grade']} | "
                                 f"{r['published_date'] or '미상'} | {r['source_url']} |")
    lines += ["", "> 외부 항목은 웹 검색 결과 요약을 바탕으로 정리했습니다. 리포트 배포 전 원문 링크를 열어 내용을 다시 확인하세요."]
    return "\n".join(lines)


def verification_status(history: list[dict]) -> str:
    last = history[-1] if history else {}
    if last.get("route") == "pass":
        return "검증 통과"
    return (f"반복 한도({MAX_REVISIONS}회) 도달 — 미해결 피드백 {len(last.get('feedback', []))}건, "
            "5_verification.json 참고")


def build_demo_graph(history: list[dict]):
    """팀 그래프(src/graph.py)와 같은 구조에 데모용 수집·지표·LLM 을 끼운 그래프.
    history 에는 회차별 검증 결과가 쌓인다."""
    from langgraph.graph import END, START, StateGraph

    import src.agents.analyzer as analyzer
    import src.agents.verifier as verifier
    from src.graph import route_after_verify
    from src.state import ReportState

    analyzer.get_llm = get_demo_llm
    verifier.get_llm = get_demo_llm

    def analyze(state):
        analysis = compute_metrics(state)
        feedback = state.get("verification", {}).get("feedback", [])
        draft = as_text(analyzer.write_draft(analysis, state.get("request", ""), feedback))
        n = state.get("revision_count", 0) + 1
        (OUT / f"4_draft_r{n}.md").write_text(draft, encoding="utf-8")
        return {"analysis": analysis, "draft": draft}

    def verify(state):
        result = verifier.verify(state)
        history.append({"round": result["revision_count"], **result["verification"]})
        return result

    def finalize(state):
        out = verifier.finalize(state)
        out["final_report"] = (f"<!-- 검증 상태: {verification_status(history)} -->\n\n"
                               + out["final_report"] + source_appendix())
        return out

    g = StateGraph(ReportState)
    g.add_node("collect_internal", collect_internal)
    g.add_node("collect_external", collect_external)
    g.add_node("analyze", analyze)
    g.add_node("verify", verify)
    g.add_node("finalize", finalize)
    g.add_edge(START, "collect_internal")
    g.add_edge(START, "collect_external")
    g.add_edge(["collect_internal", "collect_external"], "analyze")
    g.add_edge("analyze", "verify")
    g.add_conditional_edges("verify", route_after_verify,
                            {"pass": "finalize", "revise": "analyze", "need_data": "collect_internal"})
    g.add_edge("finalize", END)
    return g.compile()


def run_report(request: str, on_progress: Callable[[str], None] = print) -> dict:
    """리포트 1건 생성 (CLI·챗봇 공용).

    진행 메시지는 on_progress 로 전달한다. 그래프 노드는 LangGraph 작업 스레드에서 돌지만
    on_progress 는 이 함수를 호출한 스레드에서만 불린다 (Streamlit 화면 출력용).

    반환: report(최종 마크다운, 첫 줄은 검증 상태 주석), status, completed, analysis, history, path
    """
    OUT.mkdir(exist_ok=True)
    for f in OUT.glob("4_draft_r*.md"):
        f.unlink()

    history: list[dict] = []
    graph = build_demo_graph(history)
    on_progress(f"요청: {request} / 모델: {DEMO_MODEL}")

    state: dict = {}
    rounds = 0
    for mode, chunk in graph.stream({"request": request, "revision_count": 0},
                                    stream_mode=["updates", "values"]):
        if mode == "values":
            state = chunk
            continue
        for node, update in chunk.items():
            update = update or {}
            if node == "collect_internal":
                on_progress("[수집] 내부 데이터 집계 완료 (개인정보 제외 통계)")
            elif node == "collect_external":
                on_progress("[수집] 외부 트렌드 데이터 정리 완료 (출처 없는 항목 제외)")
            elif node == "analyze":
                rounds += 1
                on_progress(f"[분석] 초안 {rounds}회차 작성 ({len(update.get('draft', '')):,}자)")
            elif node == "verify":
                v = update["verification"]
                on_progress(f"[검증] {update['revision_count']}회차 → route={v['route']} "
                            f"(피드백 {len(v['feedback'])}건)")
            elif node == "finalize":
                on_progress("[완료] 최종 리포트 작성")

    completed = "final_report" in state
    if completed:
        report, status = state["final_report"], verification_status(history)
    else:
        # need_data 경로는 collect_internal 만 다시 실행해 analyze 합류 조건이 채워지지 않고 그래프가 끝난다.
        status = "미완료 — 검증 결과 need_data(데이터 부족)로 중단, 마지막 초안을 대신 저장 (5_verification.json 참고)"
        report = f"<!-- 검증 상태: {status} -->\n\n" + state.get("draft", "") + source_appendix()
        on_progress(f"[중단] {status}")

    dump("1_internal_data.json", state.get("internal_data", {}))
    dump("2_external_data.json", state.get("external_data", {}))
    dump("3_analysis.json", state.get("analysis", {}))
    dump("5_verification.json", history)
    path = OUT / "report.md"
    path.write_text(report, encoding="utf-8")
    return {"report": report, "status": status, "completed": completed,
            "analysis": state.get("analysis", {}), "history": history, "path": path}


def main():
    OUT.mkdir(exist_ok=True)
    no_llm = "--no-llm" in sys.argv
    request = next((a for a in sys.argv[1:] if not a.startswith("--")), "12월 1주차 운영 리포트")

    if no_llm:
        state = {"request": request}
        state.update(collect_internal(state))
        state.update(collect_external(state))
        dump("1_internal_data.json", state["internal_data"])
        dump("2_external_data.json", state["external_data"])
        dump("3_analysis.json", compute_metrics(state))
        print(f"LLM 없이 수집·지표 계산 완료 → {OUT}")
        return

    result = run_report(request)
    print(f"최종 리포트 → {result['path']}")


if __name__ == "__main__":
    main()
