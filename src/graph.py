"""LangGraph 워크플로우 정의.

         ┌→ collect_internal ─┐
START ───┤                    ├→ analyze → verify ─┬─ pass ────→ finalize → END
         └→ collect_external ─┘      ↑             ├─ revise ──→ analyze
                                     │             └─ need_data → collect_*
"""
from langgraph.graph import END, START, StateGraph

from src.agents.analyzer import analyze
# demo_test 브랜치: 데이터 수집 Agent 대신 로컬 CSV 수집 노드 사용 (local_demo/pipeline/collectors.py)
from local_demo.pipeline.collectors import collect_external, collect_internal
from src.agents.verifier import finalize, verify
from src.config import MAX_REVISIONS
from src.state import ReportState


def route_after_verify(state: ReportState) -> str:
    if state.get("revision_count", 0) >= MAX_REVISIONS:
        return "pass"  # 반복 한도 도달 시 현재 초안으로 종료
    return state["verification"]["route"]


def build_graph():
    g = StateGraph(ReportState)

    g.add_node("collect_internal", collect_internal)
    g.add_node("collect_external", collect_external)
    g.add_node("analyze", analyze)
    g.add_node("verify", verify)
    g.add_node("finalize", finalize)

    # 1단계: 병렬 수집 → 둘 다 끝나면 분석
    g.add_edge(START, "collect_internal")
    g.add_edge(START, "collect_external")
    g.add_edge(["collect_internal", "collect_external"], "analyze")

    # 2단계 → 3단계
    g.add_edge("analyze", "verify")
    g.add_conditional_edges(
        "verify",
        route_after_verify,
        {
            "pass": "finalize",
            "revise": "analyze",
            "need_data": "collect_internal",  # TODO: 부족한 데이터 종류별 분기
        },
    )
    g.add_edge("finalize", END)

    return g.compile()
