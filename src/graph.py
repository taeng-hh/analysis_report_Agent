"""LangGraph 워크플로우 정의.

         ┌→ collect_internal ─┐
START ───┤                    ├→ analyze → verify ─┬─ pass ─────────→ finalize → END
         └→ collect_external ─┘      ↑             ├─ revise ───────→ analyze (반려 사유를 피드백으로 넘겨 재작성)
                  ↑                  │             ├─ need_data ────→ 필요한 수집 노드만 (내부·외부·둘 다)
                  │                  │             └─ human_review ─→ human_review → finalize (운영자 검토 필요 표시)
                  └──────────────────┴──────────────────────────────┘

need_data 일 때 검증 결과의 missing_data(source=internal/external)로 다시 돌릴 수집 노드를 고른다.
source 가 비어 있으면 둘 다 다시 수집한다. 수집이 끝나면 analyze 로 돌아간다.
검증을 MAX_REVISIONS 번 해도 통과하지 못하면 human_review 로 보내 운영자에게 넘긴다.
정량 검증(src/validation)이 verification.needs_human_review 를 표시하면(원본 오류, 같은 분석 오류 반복) 바로 human_review.
"""
from langgraph.graph import END, START, StateGraph

from src.agents.analyzer import analyze
# demo_test 브랜치: 데이터 수집 Agent 대신 로컬 CSV 수집 노드 사용 (local_demo/pipeline/collectors.py)
from local_demo.pipeline.collectors import collect_external, collect_internal
from src.agents.verifier import finalize, human_review, verify
from src.config import MAX_REVISIONS
from src.state import ReportState

COLLECTORS = {"internal": "collect_internal", "external": "collect_external"}
ROUTE_MAP = {"pass": "finalize", "revise": "analyze", "human_review": "human_review",
             "collect_internal": "collect_internal", "collect_external": "collect_external"}


def route_after_verify(state: ReportState) -> str | list[str]:
    route = state["verification"]["route"]
    if route == "pass":
        return "pass"
    if state["verification"].get("needs_human_review"):
        return "human_review"  # 정량 검증: 원본 오류·같은 분석 오류 반복 → 재작성해도 해결 안 됨, 운영자에게 넘김
    if state.get("revision_count", 0) >= MAX_REVISIONS:
        return "human_review"  # 반복 한도까지 재작성해도 통과 못 함 → 운영자에게 넘김
    if route != "need_data":
        return route
    # need_data: 요청된 데이터 종류의 수집 노드만 (여러 개면 병렬 실행)
    sources = {r.get("source") for r in state.get("data_requests", [])}
    targets = sorted(COLLECTORS[s] for s in sources if s in COLLECTORS)
    return targets or list(COLLECTORS.values())


def add_report_edges(g: StateGraph) -> None:
    """수집 → 분석 → 검증 → (분기) 연결. 데모 그래프(local_demo/run_demo.py)도 같은 연결을 쓴다."""
    # 1단계: 병렬 수집 → 분석.
    # 두 수집 노드에서 각각 analyze 로 잇는다 (합류 조건 X). 처음엔 둘이 같은 단계에서 돌아 analyze 가 1번만 실행되고,
    # need_data 로 한쪽만 다시 수집해도 analyze 가 실행된다.
    g.add_edge(START, "collect_internal")
    g.add_edge(START, "collect_external")
    g.add_edge("collect_internal", "analyze")
    g.add_edge("collect_external", "analyze")

    # 2단계 → 3단계
    g.add_edge("analyze", "verify")
    g.add_conditional_edges("verify", route_after_verify, ROUTE_MAP)
    g.add_edge("human_review", "finalize")
    g.add_edge("finalize", END)


def build_graph():
    g = StateGraph(ReportState)

    g.add_node("collect_internal", collect_internal)
    g.add_node("collect_external", collect_external)
    g.add_node("analyze", analyze)
    g.add_node("verify", verify)
    g.add_node("human_review", human_review)
    g.add_node("finalize", finalize)
    add_report_edges(g)

    return g.compile()
