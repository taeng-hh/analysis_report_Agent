"""PostgreSQL 연결 공통 모듈 (SQLAlchemy 2.x + psycopg 3).

사용 예:
    from src.db import fetch_df, save_records

    df = fetch_df(
        "SELECT item_id, COUNT(*) AS wear_count FROM outfit_logs "
        "WHERE worn_at >= :start AND worn_at < :end GROUP BY item_id",
        {"start": "2026-11-30", "end": "2026-12-07"},
    )
    save_records("external_trends", [{"keyword": "...", "source": "..."}])

규칙:
- SQL 에 값을 문자열로 이어 붙이지 말고 항상 :param 바인딩 사용 (SQL 인젝션 방지)
- 내부 데이터 조회는 읽기 전용 계정(DATABASE_URL) 사용 권장
"""
from functools import lru_cache
from typing import Any

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from src.config import DATABASE_URL


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    if not DATABASE_URL:
        raise RuntimeError(".env 에 DATABASE_URL 을 설정하세요 (.env.example 참고)")
    return create_engine(
        DATABASE_URL,
        pool_pre_ping=True,   # 끊어진 커넥션 자동 감지
        pool_size=5,
        max_overflow=5,
    )


def fetch_df(sql: str, params: dict[str, Any] | None = None) -> pd.DataFrame:
    """SELECT 결과를 DataFrame 으로 반환."""
    with get_engine().connect() as conn:
        return pd.read_sql(text(sql), conn, params=params or {})


def execute(sql: str, params: dict[str, Any] | list[dict[str, Any]] | None = None) -> None:
    """INSERT/UPDATE/DDL 실행 (트랜잭션 자동 커밋)."""
    with get_engine().begin() as conn:
        conn.execute(text(sql), params or {})


def save_records(table: str, records: list[dict[str, Any]]) -> int:
    """수집 결과(dict 목록)를 테이블에 추가 저장. 저장 건수 반환."""
    if not records:
        return 0
    pd.DataFrame(records).to_sql(
        table, get_engine(), if_exists="append", index=False, method="multi"
    )
    return len(records)


def ping() -> bool:
    """연결 확인용: python -c "from src.db import ping; print(ping())" """
    with get_engine().connect() as conn:
        return conn.execute(text("SELECT 1")).scalar() == 1
