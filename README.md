# analysis_report_Agent

포켓트윈 서비스 운영을 돕는 리포트 자동 생성 AI Agent (LangGraph + LangChain)

## 구조

| 단계 | 파일 | 역할 |
|---|---|---|
| 1. 수집 | `local_demo/pipeline/collectors.py` | (demo_test) 로컬 CSV 에서 내부 집계·외부 트렌드 수집 — 데이터 수집 Agent 제외 |
| 2. 분석+초안 | `src/agents/analyzer.py` | 지표 계산(코드) + 리포트 초안 작성(LLM) |
| 3. 검증+최종본 | `src/agents/verifier.py` | 초안 검증 → 통과/수정/데이터 보강 분기, 최종본 출력 |
| 공통 | `src/state.py` | 단계 간 공유 상태 (팀 인터페이스) |
| 공통 | `src/graph.py` | LangGraph 워크플로우 |
| 공통 | `src/rag.py` | `knowledge/*.md` 기준 문서 RAG 조회 (`##` 섹션 단위 청킹 + 키워드 검색) |
| 공통 | `src/db.py` | PostgreSQL 연결 (조회/저장) |
| 지식 | `knowledge/baseline.md` | 분석 기준 (지표 정의·임계값·리포트 형식, BL-xx) |
| 지식 | `knowledge/verification_checklist.md` | 검증 기준 (5개 검증 영역·판정 경로, VC-xx) |

## 실행

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
copy .env.example .env          # API 키 입력
python main.py "12월 1주차 운영 리포트"
```

결과는 `outputs/report.md` 에 저장됩니다.

## 팀 규칙

- 단계 간 데이터는 `src/state.py` 필드로만 주고받기 (변경 시 공유)
- 개인정보는 수집 단계에서 제거, LLM 에는 집계 통계만 전달
- 숫자 계산은 코드로, LLM 은 해석/작성만
- 외부 데이터는 출처 필수

## 배포
우선은 streamlit을 통해 웹사이트 형식으로 실행할 수 있게끔 개발함
배포 방향은 다시 생각해볼 것
