# 팀 분석 그래프에 주간 검증기 연결하기

현재 브랜치에서는 `weekly_verifier`를 단독으로 실행합니다. 아래 예시는 팀 그래프에 연결할 때 사용할 입력과 출력을 설명합니다.

## 입력과 출력

입력은 request / internal_data / external_data / analysis / draft / revision_count를 사용합니다.
reference는 같은 CSV·같은 기간으로 독립 계산한 기준값이어야 합니다.
출력은 verification / revision_count / data_requests / needs_human_review / review_reasons입니다.
verification 안의 검사 범위·실패 이유·AI 완료 여부·초안 해시를 잘라내지 않습니다.

## 노드 연결 예시

```python
from verifier.reference import build_reference
from verifier.core import make_verifier, safe_finalize

reference = build_reference(data_dir)  # 분석과 같은 데이터·기간 지정
verify_node = make_verifier(reference, use_ai=True, max_revisions=3)
g.add_node("verify", verify_node)
g.add_node("finalize", safe_finalize)
```

실제 AI는 키와 의존성이 준비되고 사용자가 호출을 승인했을 때만 사용합니다.
단독 시험은 use_ai=False를 명시합니다. 연결 노드는 이 경우 전체 자동 검증 완료로 보지 않고 운영자에게 넘깁니다.
verifier 패키지와 knowledge 폴더를 함께 읽을 수 있도록 배치해야 합니다.

## 팀 State 타입에서 추가로 맞출 것

verification.route에 human_review를 허용하세요.
verification의 scope / ai_status / full_automated_verification / execution_failure / draft_sha256 / missing_data를 보존하세요.
기존 VerificationResult의 Literal은 pass, revise, need_data뿐이므로 타입 확장이 필요합니다.
이 타입 변경과 실제 그래프 연결은 아직 적용하지 않았습니다.

## 자료 부족과 반복 제한

수집 Agent를 제외한 고정 샘플 MVP이므로 allow_data_collection=False가 기본입니다.
자료가 부족하면 필요한 자료·기간을 보존하고 운영자에게 넘깁니다.
추가 집계 노드가 실제로 연결돼 있다면 allow_data_collection=True를 명시할 수 있습니다.
이 경우 같은 요청의 수집 불가 기록과 재작성 한도를 확인해 무한 반복을 막습니다.
기존 human_review 노드를 이어 사용할 수 있습니다.
최종화는 safe_finalize에 연결해야 실패 초안을 경고만 붙인 최종본으로 내보내지 않습니다.
이 함수는 AI까지 통과했고 검증 당시 초안 해시가 같은 경우에만 운영자 확인 대기 본문을 반환합니다.

## 실행 실패를 잡는 위치

make_verifier는 이미 호출된 검증 노드의 입력·모델 오류를 처리합니다.
분석 노드가 그 전에 실패하면 검증 노드 자체가 호출되지 않으므로 이것만 교체해서는 충분하지 않습니다.
분석 실행은 supervise_analysis로 감싸거나 그래프 상위 실행부에서 예외를 운영자 인계에 연결해야 합니다.
이 감시는 stdout으로 한 개의 state JSON을 반환하는 worker를 대상으로 합니다.
기존 run_demo.py 전체는 진행 로그를 stdout에 출력하므로 이 프로토콜에 그대로 넣으면 안 됩니다.
검증 작업은 supervise_verification과 verifier.worker로 감시할 수 있습니다.
실제 provider 검토를 import해 사용해도 semantic.review가 별도 프로세스의 시간 한도를 둡니다.

## 분석 담당자에게 요청할 형식

- 이번 값·비교 값·단위·기간·출처를 유지합니다.
- 사용자별 원본 행은 보내지 말고 집계값만 전달합니다.
- 인기 순위가 전체 아이템인지 유료 아이템인지 명시합니다.
- 총매출: 숫자원 또는 지표 표 형식은 코드가 대조합니다.
- 분석 JSON의 revenue.table 형식은 현재 팀 데모와 맞춰 읽습니다.
- 복잡한 자연어 문장과 다른 지표는 실제 AI 검토·운영자 확인이 추가로 필요합니다.
- 14일 이상 장기 보고서는 현재 독립 검증 MVP 범위 밖입니다. 장기 기준과 시험을 추가한 뒤 연결해야 합니다.
