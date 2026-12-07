"""그래프 전체가 공유하는 상태(State) 정의.

각 단계 담당자는 이 파일의 필드를 '계약(인터페이스)'으로 삼습니다.
필드를 추가/변경할 때는 팀 전체와 공유해 주세요.
"""
from typing import Literal, TypedDict


class InternalData(TypedDict, total=False):
    """1단계(내부 수집) 산출물 — 개인정보 제거된 '집계 통계'만 담을 것."""
    payment_summary: dict     # 예: 기간별 매출, 결제 건수, 상품별 매출
    outfit_usage: dict        # 예: 아이템별 착용 횟수/순위
    period: str               # 예: "2026-11-30 ~ 2026-12-06"


class ExternalData(TypedDict, total=False):
    """1단계(외부 수집) 산출물 — 모든 항목에 출처(source) 필수."""
    fashion_trends: list[dict]       # [{"keyword", "description", "source"}]
    popular_characters: list[dict]   # [{"name", "reason", "source"}]


class VerificationResult(TypedDict):
    passed: bool
    route: Literal["pass", "revise", "need_data"]
    feedback: list[str]


class ReportState(TypedDict, total=False):
    # 입력
    request: str                      # 예: "12월 1주차 운영 리포트"

    # 1단계: 수집
    internal_data: InternalData
    external_data: ExternalData

    # 2단계: 분석 + 초안
    analysis: dict                    # 코드로 계산한 지표/교차분석 결과
    draft: str                        # 마크다운 리포트 초안

    # 3단계: 검증 + 최종본
    verification: VerificationResult
    revision_count: int
    final_report: str
