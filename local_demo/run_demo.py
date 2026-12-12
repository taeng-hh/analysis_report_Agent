"""로컬 데모 실행: DB·수집 LLM 없이 CSV → 분석 Agent → 검증 Agent → 최종 리포트.

실행 (프로젝트 루트에서):
    .venv\\Scripts\\python.exe local_demo\\run_demo.py                 # 전체 실행 (LLM 사용: 분석 초안·검증)
    .venv\\Scripts\\python.exe local_demo\\run_demo.py --no-llm        # 수집·지표 계산까지만 (LLM 호출 없음)
    .venv\\Scripts\\python.exe local_demo\\run_demo.py --no-external   # 외부 데이터 없음 상황 재현 (진단용)
    .venv\\Scripts\\python.exe local_demo\\run_demo.py --need-data-test  # need_data 추가 수집 경로 시험
    .venv\\Scripts\\python.exe local_demo\\run_demo.py --start=2026-11-30 --end=2026-12-06  # 리포트 기간 지정
        (기간을 안 주면 DEFAULT_PERIOD. 비교 기간은 직전 같은 길이 기간으로 자동 계산,
         --compare=yoy 면 전년 동기. 기간이 14일 이상이면 장기 리포트 — 구간별 추이 포함)
    챗봇(웹)으로 실행하려면 local_demo/chat_app.py 참고 — 같은 run_report() 를 사용한다.

결과: local_demo/outputs/
    1_internal_data.json   수집 단계 산출물 (집계 통계만, 개인정보 없음)
    2_external_data.json   외부 데이터 (출처 포함, 출처 없는 항목은 excluded)
    3_analysis.json        코드로 계산한 지표·판정·교차분석 (LLM 입력)
    4_draft_rN.md          회차별 초안
    5_verification.json    회차별 검증 결과 (route / feedback)
    report.md              최종 리포트 (+ 출처 링크 부록)
    trace_*.log            [진단] 단계별 타임스탬프 로그 — 마지막 줄이 멈춘 지점 (pipeline/trace.py)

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

from pipeline import trace  # noqa: E402
from pipeline.collectors import (analysis_period_for, is_plan_request, parse_period_text,  # noqa: E402
                                 split_lookback)
from pipeline.collectors import (COMPARE_BASIS_LABEL, DATA, DEFAULT_PERIOD, PeriodError,  # noqa: E402
                                 available_compare, buckets_of, collect_external, collect_internal, plan_period,
                                 published_by, report_mode)
from pipeline.metrics import compute_metrics  # noqa: E402
from pipeline.trace import log, log_exception  # noqa: E402

OUT = Path(__file__).resolve().parent / "outputs"
DEMO_MODEL = "gemini-3.5-flash-lite"  # 고정 (-latest 별칭은 과부하 모델로 연결될 수 있어 사용 안 함)
# 예비 모델: 기본 모델이 재시도(DEMO_LLM_RETRIES)까지 모두 실패하고 그 오류가 503 일 때만 전환. 비우면 사용 안 함.
DEMO_FALLBACK_MODEL = os.getenv("DEMO_FALLBACK_MODEL", "gemini-3-flash-preview")
# 검증 단계 사고(thinking) 축소 — 검증은 짧은 구조화 응답만 내면 되므로 낮게.
# Gemini 3+ 는 thinking_level 만 적용되고 thinking_budget 은 무시된다(둘 다 주면 경고).
# 그래서 budget 은 level 을 비웠을 때(DEMO_VERIFY_THINKING_LEVEL=)만 적용한다.
VERIFY_THINKING_LEVEL = os.getenv("DEMO_VERIFY_THINKING_LEVEL", "low")        # minimal / low / medium / high
VERIFY_THINKING_BUDGET = int(os.getenv("DEMO_VERIFY_THINKING_BUDGET", "1024"))  # 토큰 수 (Gemini 2.5 계열용)
MAX_REVISIONS = os.getenv("MAX_REVISIONS", "3")
# 진단용: 외부 데이터가 하나도 없을 때를 재현 (CSV 에 행이 없을 때 collect_external 이 내는 값과 같은 형태)
EMPTY_EXTERNAL = "--no-external" in sys.argv or os.getenv("DEMO_EMPTY_EXTERNAL") == "1"
# 시험용: 1회차 검증을 need_data 로 강제해 내부·외부 추가 수집 경로를 확인
NEED_DATA_TEST = "--need-data-test" in sys.argv
EMPTY_EXTERNAL_DATA = {"external_data": {"fashion_trends": [], "popular_characters": [], "excluded": []}}
# compute_metrics 가 internal_data 에서 키로 바로 읽는 값 (없으면 KeyError)
REQUIRED_INTERNAL = ("period", "compare_period", "payment_summary", "outfit_usage", "user_segments", "events")


def dump(name: str, obj) -> None:
    (OUT / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def get_demo_llm(label: str = "LLM", **kwargs):
    """.env 의 GEMINI_API_KEY 로 Gemini 사용 (데모 전용 설정: 모델 고정·타임아웃·재시도 로그).
    진단용: SDK 내부 재시도는 끄고(max_retries=1) TracedLLM 이 재시도·타이밍·예외를 로그로 남긴다."""
    from langchain_google_genai import ChatGoogleGenerativeAI
    if trace.MAX_TOKENS:
        kwargs.setdefault("max_output_tokens", trace.MAX_TOKENS)

    def make(model: str):
        return ChatGoogleGenerativeAI(model=model, api_key=os.environ["GEMINI_API_KEY"],
                                      timeout=trace.LLM_TIMEOUT, max_retries=1, **kwargs)

    use_fallback = DEMO_FALLBACK_MODEL and DEMO_FALLBACK_MODEL != DEMO_MODEL
    fallback = (make(DEMO_FALLBACK_MODEL), DEMO_FALLBACK_MODEL) if use_fallback else None
    return trace.TracedLLM(make(DEMO_MODEL), label, fallback=fallback)


def verify_thinking() -> dict:
    """검증 LLM 의 사고량 설정 (level 우선, level 이 비어 있으면 budget)."""
    if VERIFY_THINKING_LEVEL:
        return {"thinking_level": VERIFY_THINKING_LEVEL}
    return {"thinking_budget": VERIFY_THINKING_BUDGET}


def as_text(content) -> str:
    if isinstance(content, list):
        return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return content


def summarize(obj, limit: int = 600) -> str:
    """[임시 출력] 반환값을 한 줄로 (길면 자름)."""
    text = json.dumps(obj, ensure_ascii=False, default=str)
    return text if len(text) <= limit else f"{text[:limit]}… (총 {len(text):,}자)"


def check_analyze_entry(state) -> bool:
    """[진단] analyze(분석·작성) 진입 조건 점검.
    그래프는 collect_internal·collect_external 이 둘 다 끝나야 analyze 를 실행한다.
    compute_metrics 는 internal_data 의 REQUIRED_INTERNAL 키를 바로 읽고, external_data 는 .get 으로 읽는다."""
    internal, external = state.get("internal_data"), state.get("external_data")
    missing = [k for k in REQUIRED_INTERNAL if k not in (internal or {})]
    counts = {k: len(v) for k, v in (external or {}).items() if isinstance(v, list)}
    ext_empty = external is not None and not (counts.get("fashion_trends") or counts.get("popular_characters"))
    ok = bool(internal) and external is not None and not missing
    log(f"[진입조건] internal_data 필수키 누락={missing or '없음'}")
    log(f"[진입조건] external_data={'없음(None)' if external is None else counts}"
        + (" ⚠ 외부 항목 0건 → 외부 트렌드·교차분석이 빈 값으로 진행" if ext_empty else ""))
    log(f"[진입조건] analyze 진입 조건 충족={ok}")
    return ok


def source_appendix(period_end=None) -> str:
    """외부 자료 출처 링크 부록. period_end 를 주면 그날까지 게시된 자료만 (수집 단계와 같은 기준)."""
    import csv
    lines = ["", "---", "", "### 부록 — 외부 데이터 출처 링크", "",
             "| ID | 항목 | 출처 | 등급 | 게시일 | 링크 |", "|---|---|---|---|---|---|"]
    for name, key in (("fashion_trends.csv", "keyword"), ("popular_characters.csv", "character_name")):
        with open(DATA / "external" / name, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                if r["source_name"] and (period_end is None or published_by(r["published_date"], period_end)):
                    rid = r.get("trend_id") or r.get("char_id")
                    lines.append(f"| {rid} | {r[key]} | {r['source_name']} | {r['source_grade']} | "
                                 f"{r['published_date'] or '미상'} | {r['source_url']} |")
    lines += ["", "> 외부 항목은 웹 검색 결과 요약을 바탕으로 정리했습니다. 리포트 배포 전 원문 링크를 열어 내용을 다시 확인하세요."]
    return "\n".join(lines)


def verification_status(history: list[dict]) -> str:
    last = history[-1] if history else {}
    status = ("검증 통과" if last.get("route") == "pass" else
              f"⚠ 운영자 검토 필요 — 검증 {MAX_REVISIONS}회 반복에도 미통과, 미해결 피드백 "
              f"{len(last.get('feedback', []))}건 (리포트 상단·5_verification.json 참고)")
    if trace.fallback_events:
        status += f" / ⚠ 예비 모델 사용 {len(trace.fallback_events)}회 ({DEMO_FALLBACK_MODEL})"
    return status


def build_demo_graph(history: list[dict]):
    """팀 그래프(src/graph.py)와 같은 구조에 데모용 수집·지표·LLM 을 끼운 그래프.
    history 에는 회차별 검증 결과가 쌓인다. 각 노드는 진단 로그를 남긴다."""
    from langgraph.graph import StateGraph

    import src.agents.analyzer as analyzer
    import src.agents.verifier as verifier
    from src.graph import add_report_edges, route_after_verify
    from src.state import ReportState

    analyzer.get_llm = lambda **kw: get_demo_llm("분석 초안", **kw)
    verifier.get_llm = lambda **kw: get_demo_llm("검증", **verify_thinking(), **kw)

    def collect_internal_node(state):
        log(f"[수집] collect_internal 시작 — 추가 요청 {_requests_for(state, 'internal')}")
        try:
            out = collect_internal(state)
        except Exception as e:
            log_exception("collect_internal", e)
            raise
        log(f"[수집] collect_internal 종료 — 반환 키={list(out.get('internal_data', {}).keys())}")
        _log_requests(out)
        return out

    def collect_external_node(state):
        log("[수집] collect_external 시작" + (" (--no-external: 외부 데이터 없음 재현)" if EMPTY_EXTERNAL else "")
            + f" — 추가 요청 {_requests_for(state, 'external')}")
        try:
            out = empty_external(state) if EMPTY_EXTERNAL else collect_external(state)
        except Exception as e:
            log_exception("collect_external", e)
            raise
        log(f"[수집] collect_external 종료 — 건수={ {k: len(v) for k, v in out.get('external_data', {}).items()} }")
        log(f"[임시출력] collect_external return = {summarize(out)}")
        _log_requests(out)
        return out

    def analyze(state):
        n = state.get("revision_count", 0) + 1
        log(f"[분석] analyze 진입 ({n}회차)")
        check_analyze_entry(state)
        try:
            log("[분석] compute_metrics 시작")
            analysis = compute_metrics(state)
            log(f"[분석] compute_metrics 종료 — 교차분석 {len(analysis['cross_insights']['by_trend'])}건, "
                f"외부 트렌드 {len(analysis['external']['fashion_trends'])}건")
            dump("1_internal_data.json", state.get("internal_data", {}))
            dump("2_external_data.json", state.get("external_data", {}))
            dump("3_analysis.json", analysis)
        except Exception as e:
            log_exception("compute_metrics / 정량 json 저장", e)
            raise
        log("[분석] 정량 json 저장 완료 (1_internal_data / 2_external_data / 3_analysis)")

        feedback = analyzer.feedback_for_draft(state)  # 검증 피드백 + 추가 수집 결과 안내
        log(f"[분석] 초안 작성 LLM 호출 — 반영할 피드백 {len(feedback)}건 "
            f"(추가 수집 이력 {len(state.get('request_log', []))}건 포함)")
        try:
            draft = as_text(analyzer.write_draft(analysis, state.get("request", ""), feedback,
                                                 mode=state.get("report_mode", "weekly"),
                                                 target=analyzer.target_of(state)))
        except Exception as e:
            log_exception("초안 LLM 호출(write_draft)", e)
            raise

        path = OUT / f"4_draft_r{n}.md"
        log(f"[분석] 초안 파일 저장 시도 → {path.name} ({len(draft):,}자)")
        try:
            path.write_text(draft, encoding="utf-8")
        except Exception as e:
            log_exception("초안 파일 저장", e)
            raise
        log("[분석] 초안 파일 저장 완료")
        return {"analysis": analysis, "draft": draft}

    def verify(state):
        log(f"[검증] 검증 요청 준비 ({state.get('revision_count', 0) + 1}회차, 초안 {len(state.get('draft', '')):,}자)")
        try:
            result = verifier.verify(state)
        except Exception as e:
            log_exception("검증(verifier.verify)", e)
            raise
        if NEED_DATA_TEST and result["revision_count"] == 1:
            result = force_need_data(result)
        v = result["verification"]
        nxt = route_after_verify({**state, **result})
        log(f"[검증] 결과 — route={v['route']}, passed={v['passed']}, 피드백 {len(v['feedback'])}건 "
            f"→ 다음 경로={nxt} (revision_count={result['revision_count']}, MAX_REVISIONS={MAX_REVISIONS})")
        q = v.get("quantitative") or {}
        log(f"[검증] 정량 검증 — status={q.get('status')}, 대조 {q.get('checked')}건 / 일치 {q.get('matched')}건 / "
            f"문제 {q.get('failed')}건 / 검증 불가 {q.get('unverifiable')}건"
            + (" → 운영자 검토로 보냄" if v.get("needs_human_review") else ""))
        for r in v.get("missing_data", []):
            log(f"[검증] need_data 요청 — [{r.get('source')}] {r.get('item')} / 기간={r.get('period') or '-'} "
                f"/ 이유={r.get('reason')}")
        history.append({"round": result["revision_count"], **v})
        return result

    def human_review(state):
        out = verifier.human_review(state)
        log(f"[운영자 검토] 검증 {state.get('revision_count', 0)}회 반복에도 미통과 → 운영자에게 넘김 "
            f"(미해결 항목 {len(out['review_reasons'])}건)")
        for r in out["review_reasons"]:
            log(f"[운영자 검토]   - {r}")
        return out

    def finalize(state):
        log("[최종] finalize 시작")
        out = verifier.finalize(state)
        out["final_report"] = (f"<!-- 검증 상태: {verification_status(history)} -->\n\n"
                               + out["final_report"] + source_appendix(_period_end(state)))
        log(f"[최종] finalize 종료 ({len(out['final_report']):,}자)")
        return out

    g = StateGraph(ReportState)
    g.add_node("collect_internal", collect_internal_node)
    g.add_node("collect_external", collect_external_node)
    g.add_node("analyze", analyze)
    g.add_node("verify", verify)
    g.add_node("human_review", human_review)
    g.add_node("finalize", finalize)
    add_report_edges(g)  # 팀 그래프와 같은 연결 (need_data → 필요한 수집 노드만)
    return g.compile()


def _period_end(state):
    from datetime import date
    return date.fromisoformat(state["period_end"]) if state.get("period_end") else DEFAULT_PERIOD[1]


def _requests_for(state, source: str) -> str:
    reqs = [r.get("item", "") for r in state.get("data_requests", []) if r.get("source") == source]
    return f"{len(reqs)}건 {reqs}" if reqs else "없음"


def _log_requests(out: dict) -> None:
    for r in out.get("request_log", []):
        log(f"[수집] 추가 요청 처리 — [{r['source']}] {r['item']} → {r['status']} ({r.get('detail', '')})")


def empty_external(state) -> dict:
    """--no-external: 외부 데이터 없음. 외부 추가 요청은 모두 '수집 불가'로 기록."""
    log_rows = [{"source": "external", "item": r.get("item", ""), "status": "수집 불가",
                 "detail": "외부 데이터 없음(--no-external)"}
                for r in state.get("data_requests", []) if r.get("source") == "external"]
    return {"external_data": {**EMPTY_EXTERNAL_DATA["external_data"], "supplementary": []}, "request_log": log_rows}


def force_need_data(result: dict) -> dict:
    """--need-data-test: 1회차 검증 결과를 need_data 로 바꿔 추가 수집 경로를 시험한다 (내부 2건·외부 2건)."""
    reqs = [
        {"source": "internal", "item": "일별 매출·활성 사용자 추이", "period": "2026-11-23 ~ 2026-12-06",
         "reason": "매출 증감이 특정 일자에 몰렸는지 확인"},
        {"source": "internal", "item": "전년 동기 매출", "period": "2025-11-30 ~ 2025-12-06",
         "reason": "계절성 확인 (데모 데이터에 없음 → 수집 불가 예상)"},
        {"source": "external", "item": "니트 겨울 트렌드 자료", "period": "",
         "reason": "니트 아이템 착용 증가의 외부 근거 확인"},
        {"source": "external", "item": "경쟁 앱 결제 순위", "period": "",
         "reason": "시장 비교 (외부 CSV 에 없음 → 수집 불가 예상)"},
    ]
    log("[테스트] --need-data-test: 1회차 검증 결과를 need_data 로 강제 변경")
    v = {**result["verification"], "route": "need_data", "passed": False, "missing_data": reqs,
         "feedback": ["[VC-02-8] (테스트) 추가 데이터 필요"]}
    return {**result, "verification": v, "data_requests": reqs}


def run_report(request: str, on_progress: Callable[[str], None] = print, period=None,
               compare_basis: str = "previous", target=None) -> dict:
    """리포트 1건 생성 (CLI·챗봇 공용).

    period: (시작일, 종료일) date 튜플 — plan_period() 로 확인한 값. 없으면 DEFAULT_PERIOD.
    compare_basis: previous(직전 같은 길이 기간, 기본) / yoy(전년 동기). 비교 기간은 수집 단계에서 계산된다.
    기간이 14일 이상이면 장기 리포트 모드(report_mode=long — 구간별 추이, [BL-14]).
    target: 운영 제안 대상 기간 (시작, 종료) — 운영 제안 요청일 때만. 이때 period 는 그 직전 분석 기간.

    진행 메시지는 on_progress 로 전달한다. 그래프 노드는 LangGraph 작업 스레드에서 돌지만
    on_progress 는 이 함수를 호출한 스레드에서만 불린다 (Streamlit 화면 출력용).

    반환: report(최종 마크다운, 첫 줄은 검증 상태 주석), status, completed, analysis, history, path,
          needs_review(운영자 검토 필요), review_reasons(미해결 항목), fallback_events(예비 모델 전환 기록),
          period / compare_period(리포트·비교 기간 문자열, 비교 없음이면 None), report_mode(weekly/long)
    """
    period = period or DEFAULT_PERIOD
    compare = available_compare(period, compare_basis)  # None = 비교 기간 데이터 없음 (장기 리포트만)
    mode = report_mode(period)
    unit, buckets = buckets_of(period)
    mode_label = f"장기 리포트({unit}별 추이 {len(buckets)}구간)" if mode == "long" else "주간 리포트"
    basis_label = COMPARE_BASIS_LABEL.get(compare_basis, compare_basis) if compare else "비교 없음"
    compare_text = f"{compare[0]} ~ {compare[1]}" if compare else "비교 기간 데이터 없음 — 기간 안 구간 추이로 판단"
    OUT.mkdir(exist_ok=True)
    trace.setup(OUT)
    for f in OUT.glob("4_draft_r*.md"):
        f.unlink()

    history: list[dict] = []
    trace.fallback_events.clear()
    graph = build_demo_graph(history)
    target_label = f"제안 대상 {target[0]} ~ {target[1]} / 분석 " if target else ""
    on_progress(f"요청: {request} / {target_label}{mode_label} / 기간: {period[0]} ~ {period[1]} "
                f"(비교 {basis_label}: {compare_text}) / 모델: {DEMO_MODEL} (예비: {DEMO_FALLBACK_MODEL or '없음'})")
    log(f"[실행] 요청={request!r}, {target_label}모드={mode_label}, 기간={period[0]} ~ {period[1]}, "
        f"비교({basis_label})={compare_text}, "
        f"모델={DEMO_MODEL}, 예비 모델={DEMO_FALLBACK_MODEL or '없음'}, "
        f"외부 데이터={'없음(재현)' if EMPTY_EXTERNAL else 'CSV'}")

    state: dict = {}
    rounds = 0
    last_node = "(없음)"
    try:
        for kind, chunk in graph.stream({"request": request, "revision_count": 0, "period_start": period[0].isoformat(),
                                         "period_end": period[1].isoformat(), "compare_basis": compare_basis,
                                         "report_mode": mode,
                                         **({"target_start": target[0].isoformat(),
                                             "target_end": target[1].isoformat()} if target else {})},
                                        stream_mode=["updates", "values"]):
            if kind == "values":
                state = chunk
                continue
            for node, update in chunk.items():
                update = update or {}
                last_node = node
                log(f"[그래프] 노드 완료: {node}")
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
                elif node == "human_review":
                    on_progress(f"[운영자 검토] 재작성 한도까지 검증 미통과 → 운영자에게 넘김 "
                                f"(미해결 {len(update.get('review_reasons', []))}건)")
                elif node == "finalize":
                    on_progress("[완료] 최종 리포트 작성")
    except Exception as e:
        log_exception(f"그래프 실행 중단 (마지막 완료 노드={last_node})", e)
        raise
    log(f"[그래프] 종료 — 마지막 완료 노드={last_node}, final_report 있음={'final_report' in state}")

    completed = "final_report" in state
    if completed:
        report, status = state["final_report"], verification_status(history)
    else:
        # 정상 흐름에서는 오지 않는 경로 (그래프가 finalize 없이 끝난 경우 대비)
        status = "미완료 — 그래프가 최종본 없이 종료, 마지막 초안을 대신 저장 (5_verification.json·trace 로그 참고)"
        report = f"<!-- 검증 상태: {status} -->\n\n" + state.get("draft", "") + source_appendix(period[1])
        on_progress(f"[중단] {status}")
        log(f"[중단] {status}")

    dump("1_internal_data.json", state.get("internal_data", {}))
    dump("2_external_data.json", state.get("external_data", {}))
    dump("3_analysis.json", state.get("analysis", {}))
    dump("5_verification.json", history)
    path = OUT / "report.md"
    log(f"[최종] 최종본 저장 시도 → {path.name} ({len(report):,}자, 완료={completed})")
    try:
        path.write_text(report, encoding="utf-8")
    except Exception as e:
        log_exception("최종본 저장", e)
        raise
    log(f"[최종] 최종본 저장 완료 — {status}")
    return {"report": report, "status": status, "completed": completed,
            "analysis": state.get("analysis", {}), "history": history, "path": path,
            "needs_review": bool(state.get("needs_human_review")),
            "review_reasons": state.get("review_reasons", []),
            "fallback_events": list(trace.fallback_events),
            "period": f"{period[0]} ~ {period[1]}", "compare_period": f"{compare[0]} ~ {compare[1]}" if compare else None,
            "report_mode": mode, "mode_label": mode_label, "compare_basis": basis_label,
            "target_period": f"{target[0]} ~ {target[1]}" if target else None}


def cli_period(request: str = ""):
    """--start=YYYY-MM-DD --end=YYYY-MM-DD [--compare=yoy] → (기간, 비교 기준, 제안 대상 기간 또는 None).
    기간을 안 주면: 운영 제안 요청 문장('11월 운영 제안')이면 그 기간을 제안 대상으로 보고 직전 기간을 분석,
    아니면 DEFAULT_PERIOD. 데이터 범위는 plan_period 로 확인 (CLI 는 기간을 직접 준 것이라 잘림 확인은 생략)."""
    from datetime import date
    args = dict(a[2:].split("=", 1) for a in sys.argv[1:] if a.startswith(("--start=", "--end=", "--compare=")))
    basis = args.get("compare", "previous")
    target = None
    if not args.get("start") and not args.get("end"):
        rest, lookback = split_lookback(request)
        parsed = parse_period_text(rest) if is_plan_request(request) else None
        if not parsed:
            return DEFAULT_PERIOD, basis, None
        target = parsed[:2]
        a, b = analysis_period_for(target, lookback)
        args.update(start=a.isoformat(), end=b.isoformat())
        print(f"[기간] 운영 제안 요청: 제안 대상 {target[0]} ~ {target[1]} → 분석 기간 {a} ~ {b}")
    start, end = (date.fromisoformat(args[k]) if args.get(k) else None for k in ("start", "end"))
    try:
        plan = plan_period(start, end, now=date.max, compare_basis=basis, confirmed=True)
    except PeriodError as err:
        sys.exit(str(err).replace("**", ""))
    for n in plan.notes:
        print(f"[기간] {n}")
    return (plan.start, plan.end), basis, target


def main():
    OUT.mkdir(exist_ok=True)
    trace.setup(OUT)
    no_llm = "--no-llm" in sys.argv
    request = next((a for a in sys.argv[1:] if not a.startswith("--")), "12월 1주차 운영 리포트")
    period, basis, target = cli_period(request)

    if no_llm:
        state = {"request": request, "period_start": period[0].isoformat(), "period_end": period[1].isoformat(),
                 "compare_basis": basis, "report_mode": report_mode(period)}
        state.update(collect_internal(state))
        state.update(EMPTY_EXTERNAL_DATA if EMPTY_EXTERNAL else collect_external(state))
        log(f"[임시출력] external_data = {summarize(state['external_data'])}")
        check_analyze_entry(state)
        dump("1_internal_data.json", state["internal_data"])
        dump("2_external_data.json", state["external_data"])
        dump("3_analysis.json", compute_metrics(state))
        log("[분석] 정량 json 저장 완료 (--no-llm: LLM 호출 없이 종료)")
        return

    try:
        result = run_report(request, period=period, compare_basis=basis, target=target)
    except Exception as e:
        log(f"[실행] 비정상 종료: {trace.describe_error(e)}")
        raise
    print(f"최종 리포트 → {result['path']}")


if __name__ == "__main__":
    main()
