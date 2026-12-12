"""그래프 전체가 공유하는 상태(State) 정의.

각 단계 담당자는 이 파일의 필드를 '계약(인터페이스)'으로 삼습니다.
필드를 추가/변경할 때는 팀 전체와 공유해 주세요.
"""
import operator
from typing import Annotated, Literal, TypedDict


class InternalData(TypedDict, total=False):
    """1단계(내부 수집) 산출물 — 개인정보 제거된 '집계 통계'만 담을 것."""
    payment_summary: dict     # 예: 기간별 매출, 결제 건수, 상품별 매출
    outfit_usage: dict        # 예: 아이템별 착용 횟수/순위
    period: str               # 예: "2026-11-30 ~ 2026-12-06"


class ExternalData(TypedDict, total=False):
    """1단계(외부 수집) 산출물 — 모든 항목에 출처(source) 필수."""
    fashion_trends: list[dict]       # [{"keyword", "description", "source"}]
    popular_characters: list[dict]   # [{"name", "reason", "source"}]


class DataRequest(TypedDict, total=False):
    """검증 → 수집: need_data 일 때 추가로 모을 데이터 1건."""
    source: Literal["internal", "external"]   # internal=서비스 내부 지표, external=외부 트렌드·시장 자료
    item: str                                 # 어떤 데이터 (예: "일별 매출·활성 사용자 추이")
    period: str                               # 기간 (예: "2026-11-30 ~ 2026-12-06")
    reason: str                               # 왜 필요한지


class VerificationResult(TypedDict, total=False):
    passed: bool
    route: Literal["pass", "revise", "need_data"]
    feedback: list[str]
    missing_data: list[DataRequest]           # route=need_data 일 때 필요한 데이터
    # 정량 검증(src/validation) 요약: status·대조 수·문제 위치 + 공개용 기준값(5명 미만은 masked, 사용자 ID 없음)
    quantitative: dict
    # 정량 검증이 재작성으로 풀 수 없는 문제(원본 오류·같은 분석 오류 반복)를 찾으면 True → human_review 로 보냄
    needs_human_review: bool


class ReportState(TypedDict, total=False):
    # 입력
    request: str                      # 예: "12월 1주차 운영 리포트"
    period_start: str                 # 리포트 기간 시작 (YYYY-MM-DD). 비교 기간은 직전 같은 길이로 수집 단계가 계산
    period_end: str                   # 리포트 기간 끝 (YYYY-MM-DD)
    compare_basis: str                # 비교 기준: previous(직전 같은 길이 기간, 기본) / yoy(전년 동기)
    report_mode: str                  # weekly(주간) / long(기간 14일 이상 장기 — 구간별 추이, [BL-14])
    target_start: str                 # 운영 제안 대상 기간 시작 (운영 제안 요청일 때만). 리포트 기간은 그 직전 기간
    target_end: str                   # 운영 제안 대상 기간 끝

    # 1단계: 수집
    internal_data: InternalData
    external_data: ExternalData

    # 2단계: 분석 + 초안
    analysis: dict                    # 코드로 계산한 지표/교차분석 결과
    draft: str                        # 마크다운 리포트 초안

    # 3단계: 검증 + 최종본
    verification: VerificationResult
    data_requests: list[DataRequest]  # need_data → 이번에 다시 수집할 데이터 (수집 노드가 읽음)
    # 수집 노드가 남기는 추가 수집 결과(수집 완료/수집 불가) 누적 기록.
    # 내부·외부 수집이 병렬로 쓰므로 리스트를 이어 붙이는 reducer 사용. 검증은 이를 보고 같은 요청 반복을 막는다.
    request_log: Annotated[list[dict], operator.add]
    revision_count: int
    # 반려 후 재작성을 MAX_REVISIONS 번 해도 통과 못 하면 운영자에게 넘김 (human_review 노드가 채움)
    needs_human_review: bool
    review_reasons: list[str]         # 운영자가 확인할 미해결 항목 (마지막 검증 피드백 등)
    final_report: str
