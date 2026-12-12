# 포켓트윈 검증 에이전트 MVP

팀 데모가 만든 주간 보고서 초안을 독립 검증하는 패키지입니다. 아래 명령은 저장소 루트에서 먼저 `cd weekly_verifier`를 실행한 뒤 사용하세요. 팀 데모에서 자동으로 호출하려면 `INTEGRATION.md`의 노드 연결이 필요합니다.

## 팀 주간 초안 검증하기

`state.json`에 요청 시작일과 종료일(`period_start`, `period_end`), 보고서 본문(`draft`), 분석 결과(`analysis`)를 담습니다. 팀 저장소의 `local_demo/data`에는 `internal`과 `external` 두 폴더가 있어야 합니다. PowerShell에서 경로를 실제 위치로 바꿔 실행하세요.

```powershell
python run_demo.py verify --state .\state.json --data-dir ..\local_demo\data --output .\outputs\weekly.json
```

검증기는 요청 기간과 바로 앞의 같은 길이 기간을 CSV에서 다시 집계합니다. 숫자나 단위가 틀리면 `revise`, 비교할 원본이 부족하면 `need_data`, 14일 이상 보고서나 실행 실패는 `human_review`로 전달합니다. 결과의 `verification_status`와 `execution_failure`로 지원 범위와 실제 장애를 구분할 수 있습니다. AI 옵션을 생략한 통과는 코드 검사 완료를 뜻합니다. 인원 기준은 팀 검증 체크리스트의 잠정 기준인 5명입니다. 주간 결제·활성 집단이 1~4명이면 인원과 파생값의 노출을 막기 위해 AI 호출을 보류하고 재집계를 요청합니다.

기본 데모와 장애 시연은 팀 프로젝트의 `local_demo/data`를 찾고, 별도 작업 폴더에서는 기존 `upstream/local_demo/data`도 사용합니다. 다른 위치는 `--data-dir` 또는 `POCKETTWIN_DATA_DIR`로 지정합니다. `verify`에서 CSV로 새 기준을 만들 때는 `--data-dir`를 명시하세요.


**처음에는 `RUN_DEMO.bat`를 더블클릭하세요.**

2026-12-12 검토에서는 **에이전트가 멈추거나 실패했을 때의 대응**을 보완했습니다.
지금은 `outputs/evidence/report.html`이 먼저 열립니다.

GitHub에 올라온 샘플 CSV를 계산하고, 일부러 틀린 보고서의 오류를 잡는 데모입니다.

## 바로 확인하는 방법

1. `RUN_DEMO.bat` 더블클릭. Python이 설치되어 있어야 합니다. 별도 패키지나 API 키는 필요 없습니다.
2. 열린 화면에서 API 오류·보고서 없음·프로세스 중단의 처리 결과를 확인합니다.
3. 화면의 기존 데모 링크에서 **여러 오류가 있는 초안**과 **수정 후 재검증**을 비교합니다.

실행 후 `outputs/evidence/report.html` 또는 `outputs/report.html`을 직접 열어도 됩니다.

```powershell
python run_demo.py
python run_demo.py evidence
python -m unittest discover -s tests -v
```

## 이번에 만든 것

- 원본 CSV에서 매출·고유 사용자 수·아이템 순위를 독립 계산하는 도구
- 숫자 오류, 잘못된 순위, 출처 없는 주장, 개인정보 패턴, 데이터 누락 검사
- 정상 / 숫자 / 순위 / 출처 / 개인정보 / 데이터 누락 / 복합 오류 / 수정 후의 8개 사례
- 결과 화면, 오류별 근거와 수정 방법, 단계별 로그
- 운영자 승인·반려 기록 (보고서 내용 해시와 실행 ID에 연결)
- 기존 팀 LangGraph에 연결할 노드 함수
- Gemini 또는 Claude를 이용하는 선택형 실제 AI 검토

기본 데모의 보고서와 수정본은 **검증기 시험을 위해 만든 고정 템플릿**입니다.
실제 분석 AI가 생성·수정했다고 표시하지 않습니다. 사람의 승인은 자동으로 기록하지 않습니다.

## 실제 데이터에서 확인한 기준값

분석 기간 `2026-11-30 ~ 2026-12-06`, 비교 기간 `2026-11-23 ~ 2026-11-29`.

| 항목 | 값 |
|---|---:|
| 이번 기간 순매출 | 905,600원 |
| 비교 기간 순매출 | 597,300원 |
| 이번 기간 결제 사용자 | 88명 |
| 이번 기간 활성 사용자 | 849명 |
| 유료 아이템 인기 1위 | 플리츠 미니스커트 |

위 값은 **팀이 만든 가상 샘플의 계산 결과**이며 실제 서비스의 실적이 아닙니다.
매출은 샘플의 완료 금액에서 환불 금액을 뺍니다. 고유 사용자는 기간 전체에서 중복 제거합니다.
유료 아이템 순위는 무료 기본 아이템을 제외하는 데모 범위입니다. 전체 아이템 순위도 기준 JSON에 있습니다.
샘플 CSV의 `환불` 행이 원본 완료 거래를 대체하는지 등 회계 처리 방식은 실제 데이터 연결 전에 팀과 합의해야 합니다.

## 어떤 파일부터 보면 되나요?

| 파일 | 역할 |
|---|---|
| `verifier/core.py` | 코드로 오류 검사, 검증 결과·수정 피드백 반환 |
| `verifier/reference.py` | 샘플 CSV를 직접 계산해 기준값 생성 |
| `verifier/semantic.py` | 선택형 AI의 문장·논리 검토 |
| `verifier/runtime.py` | 실행 실패 분류와 제한된 재시도 |
| `verifier/supervisor.py` | 에이전트 프로세스의 시간 초과·중단 감시 |
| `verifier/storage.py` | 결과와 운영자 인계 문서·실행 로그 저장 |
| `verifier/evidence.py` | 결과 오류·실행 실패를 재현하는 증거 생성 |
| `verifier/demo.py` | 테스트용 초안·오류 사례·수정본·결과 화면 생성 |
| `knowledge/` | 팀의 분석·검증 기준과 운영자 확인 정책 |
| `INTEGRATION.md` | 팀 분석 그래프에 검증기를 연결하는 방법 |
| `tests/test_verifier.py` | 실제 샘플, 오류 검출, API 실패, 승인 절차 검사 |
| `../local_demo/data/` | 이 브랜치에서 함께 사용하는 팀 샘플 CSV |

## 실제 분석 결과 검사

분석 담당자가 `draft`, `analysis`, `internal_data`, `request`를 담은 JSON을 주면 검사할 수 있습니다.
반드시 그 결과와 **동일 데이터·동일 기간**으로 만든 reference를 사용하세요.

```powershell
python run_demo.py verify --state outputs/cases/wrong_number/input.json
python run_demo.py verify --state outputs/cases/missing_data/input.json
```

검사 통과 코드는 0, 수정·데이터 보완·운영자 확인 필요는 2입니다.
`verify`는 입력 파일을 읽지 못해도 새로운 실패 JSON과 인계 문서를 저장합니다.
출력 자체를 저장할 수 없거나 CLI 사용법이 잘못된 경우는 오류 코드로 종료합니다.
임의 입력의 경우 `--reference path/to/reference.json`으로 기준 파일을 지정할 수 있습니다.

코드가 숫자를 인식하는 형식:

```text
총매출: 905,600원
매출 증감률: +51.6%
결제 사용자 수: 88명
인기 1위(유료): 플리츠 미니스커트
외부근거: 자료 제목 | 출처: 기관, 날짜 | 링크: https://...
```

주간 지표 표의 이번 기간·비교 기간·증감과 단위도 검사합니다. 모든 자유 문장의 모든 숫자를 추출하는 구현은 아닙니다.
복잡한 문장의 의미·추론·인과 단정은 아래 AI 검토와 사람의 확인이 필요합니다.

## 실제 AI 연결 (선택)

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-ai.txt
Copy-Item .env.example .env
```

`.env`에 본인의 `GEMINI_API_KEY`를 입력한 뒤:

```powershell
.venv\Scripts\python.exe run_demo.py verify --state outputs/cases/normal/input.json --ai --deadline 75
# 전체 데모의 코드 통과 사례들에도 AI 검토를 실행하려면:
.venv\Scripts\python.exe run_demo.py demo --ai
```

팀 코드와 같은 기본 모델 별칭 `gemini-flash-latest`를 사용합니다. 실제 사용 가능한 모델은 `.env`의 `LLM_MODEL`로 조정하세요.
Claude는 `LLM_MODEL=claude-...`, `ANTHROPIC_API_KEY`로 선택합니다.
코드 오류를 먼저 해결한 뒤 AI를 호출합니다. 개인 식별자가 검출된 원본과 초안은 AI에 보내지 않습니다.
키 없음·호출 실패·잘못된 응답은 검증 미완료로 처리합니다. 예외 본문은 키나 입력을 되비출 수 있어 로그에 남기지 않습니다.

실제 API 호출은 비용·사용량 제한의 영향을 받습니다. 기본 실행과 자동 테스트는 API를 호출하지 않습니다.
이번 검토에서는 승인 범위에 맞춰 실모델을 호출하지 않았습니다. 테스트의 AI 성공·실패 응답은 명시적인 모의 응답입니다.

## 에이전트가 실행되지 않을 때

- 보고서 없음·깨진 JSON·API 인증/설정 오류·사용량 제한·시간 초과를 구분합니다.
- 보고서 내용 오류는 `revise`, 원본 부족은 `need_data`, 실행 미완료는 `human_review`입니다.
- `verify --ai`는 별도 프로세스에서 수행하며 `--deadline`에 최대 경과 시간(초)을 지정합니다.
- 노드로 import해 사용하는 실제 AI 검토도 기본 75초의 프로세스 시간 한도를 둡니다.
- 최대 재작성 횟수를 소진한 뒤에는 AI를 다시 호출하지 않습니다.
- 결과 JSON 옆에 인계 문서와 `verification_events.jsonl`을 남깁니다.
- 이전 통과 파일이 남아 새 실패를 가리지 않도록 새 실패 결과로 교체합니다.
- API 예외 원문·프롬프트·응답 본문은 실패 로그에 적지 않습니다.

분석 담당자의 프로그램을 감시하는 예시:

```powershell
python run_demo.py watch --reference outputs/reference.json --timeout 30 -- python analysis_worker.py
```

이 명령은 지정한 프로그램을 실행합니다. 실제 AI를 쓰는 작업이라면 먼저 사용자 승인을 받아야 합니다.
worker는 한 개의 state JSON만 stdout으로 출력하고 진행 로그는 stderr로 보내야 합니다.
팀 `local_demo/run_demo.py`는 stdout에 진행 로그를 출력하므로 그대로 넣는 대상이 아닙니다.
이번 시험에서는 API 작업 대신 테스트용 자식 프로세스를 사용했습니다.
새 검증기는 14일 미만의 주간 MVP에 맞췄으며 장기 보고서를 전체 검증했다고 표시하지 않습니다.

## 운영자 확인

화면과 기준값·수정 내용을 확인한 사람이 직접 실행합니다.

```powershell
python run_demo.py approve --case repaired --decision approved --reviewer "운영 담당"
python run_demo.py approve --case repaired --decision rejected --reviewer "운영 담당"
```

오류가 남은 보고서와 검증 후 변경된 보고서는 승인할 수 없습니다.
코드 검사만 통과한 보고서를 사람이 승인해도 AI 검토 완료로 표시하지 않습니다.
데모를 다시 실행하면 이전 실행의 출력·승인 기록을 새 실행으로 초기화합니다. 보존하려면 `--output outputs/run2`처럼 다른 출력 폴더를 쓰세요.

## 기준 문서와 원본 출처

- 팀 저장소: https://github.com/taeng-hh/analysis_report_Agent
- 검증기 개발 초기 참고 브랜치: `demo_test`. 이 브랜치는 `date_by_date_report`의 CSV를 사용합니다.
- 고정 커밋: `b4ed04c89ad041835c4d5389f17f5e2a0867bc73`
- `knowledge/baseline.md`, `knowledge/verification_checklist.md`는 팀 저장소 원문을 복사했습니다.
- `knowledge/operating_policy.md`와 나머지 검증 데모 코드는 이 폴더에서 새로 작성했습니다.
- 외부 자료는 팀 CSV를 재사용하며, 웹 원문의 진위를 새로 검증하지 않았습니다.
- AI에는 필수 검사 영역을 섹션 ID로 모두 조회해 전달합니다. 키워드 검색 결과 때문에 검사 영역이 누락되지 않도록 했습니다.
