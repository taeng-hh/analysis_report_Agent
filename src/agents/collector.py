"""[1단계] 데이터 수집 Agent  — 담당: (팀원 이름)

- collect_internal: 결제 내역 / 착용 아이템 등 내부 데이터 → 집계 통계
- collect_external: 패션 트렌드 / 인기 캐릭터 등 외부 데이터 → 출처 포함 목록

두 노드는 그래프에서 병렬 실행됩니다.
"""
from src.state import ReportState


def collect_internal(state: ReportState) -> dict:
    # TODO: DB/CSV 에서 데이터 조회 → pandas 로 집계
    # 주의: 사용자 ID 등 개인 식별 정보는 여기서 제거하고 '통계'만 반환
    return {
        "internal_data": {
            "payment_summary": {},
            "outfit_usage": {},
            "period": "",
        }
    }


def collect_external(state: ReportState) -> dict:
    # TODO: 검색 API / 공식 API 기반 트렌드 수집 (크롤링 시 이용약관 확인)
    # 모든 항목에 "source" 필드 포함
    return {
        "external_data": {
            "fashion_trends": [],
            "popular_characters": [],
        }
    }
