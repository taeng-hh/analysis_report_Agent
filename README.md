# analysis_report_Agent

포켓트윈 서비스의 운영 리포트를 자동으로 작성하고 검증하는 AI 에이전트입니다. 결제·접속·아이템 착용 등 내부 운영 지표와 외부 패션·캐릭터 트렌드를 바탕으로 주요 변화와 운영 제안을 정리합니다.

Python으로 지표를 계산하고, Gemini로 결과를 해석해 초안을 작성합니다. LangGraph는 수집부터 검증까지의 흐름을 관리합니다.
(LLM 모델은 변경할 수 있음, 현재는 임의로 Gemini로 정해둠)

## 배포 링크
[포켓트윈 서비스 운영 제안 챗봇 실행하기] : https://analysisreportagent-by-lazy-ensapia.streamlit.app/

## 주요 기능

- **운영 지표 분석** — 매출, 결제 사용자 수, 결제 사용자당 평균 매출(ARPPU), 아이템 착용 현황 등을 계산합니다.
- **기간 비교** — 기본적으로 직전 같은 길이의 기간과 비교합니다. 전년 동기 비교를 선택할 수 있으며, 14일 이상을 분석하면 구간별 추이를 포함한 장기 리포트를 작성합니다.
- **운영 제안** — 제안 대상 기간을 지정하면 직전 기간의 데이터를 분석해 운영 액션을 제시합니다.
- **초안 검증** — 지표와 본문의 수치 일치 여부, 외부 자료 출처, 논리, 문서 형식, 개인정보 보호 기준 등을 확인합니다.
- **리포트 내보내기** — Streamlit 화면에서 리포트를 확인하고 Markdown 또는 PDF로 다운로드할 수 있습니다.

## 처리 흐름

```text
내부 CSV 집계 ──────┐
                   ├─→ 지표 계산 → 초안 작성 → 검증
외부 트렌드 수집 ───┘                            │
                                               ├─ pass       → 최종본 저장
                                               ├─ revise     → 피드백을 반영해 초안 재작성
                                               ├─ need_data  → 필요한 데이터만 추가 수집 후 재분석
                                               └─ 반복 한도   → 운영자 검토 표시 후 저장
```

분석 에이전트는 [`knowledge/baseline.md`](knowledge/baseline.md)의 지표 정의와 판정 기준을 참조합니다. 검증 에이전트는 [`knowledge/verification_checklist.md`](knowledge/verification_checklist.md)의 체크리스트로 초안을 검사합니다. 두 문서에서 관련 섹션을 찾아 프롬프트에 제공하는 방식으로 RAG를 사용합니다.

## 로컬 실행

아래 명령은 Windows PowerShell에서 프로젝트 루트를 기준으로 실행합니다. 로컬 데모는 `local_demo/data/`의 CSV를 사용하므로 PostgreSQL 연결이 필요 없습니다.
(** 현재는 MVP 범위 때문에 postgreSQL과 연결을 안 한 것일 뿐 실제 기획에서는 데이터베이스로 postgreSQL을 사용하려고 함)


## 실행 결과

로컬 데모의 결과는 `local_demo/outputs/`에 저장됩니다.

| 파일 | 내용 |
| --- | --- |
| `1_internal_data.json` | 내부 데이터 집계 결과 |
| `2_external_data.json` | 출처가 포함된 외부 트렌드와 제외 항목 |
| `3_analysis.json` | 코드로 계산한 지표, 판정 및 교차분석 결과 |
| `4_draft_rN.md` | 회차별 리포트 초안 |
| `5_verification.json` | 회차별 검증 결과와 피드백 |
| `report.md` | 최종 리포트와 외부 출처 링크 |
| `trace_*.log` | 단계별 실행 및 오류 진단 로그 |

검증 반복 한도까지 통과하지 못하면 리포트에 **운영자 검토 필요** 상태가 표시됩니다. 미해결 항목은 `5_verification.json`에서 확인할 수 있습니다.

## 프로젝트 구조

| 경로 | 역할 |
| --- | --- |
| `src/graph.py` | LangGraph 워크플로우와 검증 결과별 분기 |
| `src/state.py` | 노드 간 공유 상태 정의 |
| `src/agents/analyzer.py` | 분석 결과 해석과 리포트 초안 작성 |
| `src/agents/verifier.py` | 초안 검증, 운영자 검토 표시, 최종본 출력 |
| `src/rag.py` | 분석·검증 기준 문서의 섹션 검색 |
| `src/db.py`, `sql/schema.sql` | PostgreSQL 연결 코드와 스키마 |
| `knowledge/` | 분석 기준과 검증 체크리스트 |
| `local_demo/run_demo.py` | 로컬 데모 실행 및 단계별 결과 저장 |
| `local_demo/chat_app.py` | Streamlit 채팅 화면 |
| `local_demo/pipeline/` | CSV 수집, 지표 계산, 출력 및 로그 처리 |
| `local_demo/data/` | 내부 운영 데이터와 외부 트렌드 CSV |

## 데이터 처리 원칙

- 정량 지표와 증감률은 코드에서 계산하고, LLM은 계산 결과를 해석하고 문서화합니다.
- 내부 사용자 데이터는 집계한 뒤 LLM에 전달하며, 소수 인원 집계에는 마스킹을 적용합니다.
- 외부 트렌드는 출처가 있는 항목을 근거로 사용하고, 리포트에 출처를 표시합니다.
