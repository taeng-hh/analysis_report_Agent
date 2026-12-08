-- 수집 Agent 가 저장하는 테이블 (내부 서비스 원본 테이블은 기존 스키마 사용)
-- 적용: psql "$DATABASE_URL" -f sql/schema.sql   (SQLAlchemy URL 의 '+psycopg' 는 빼고 사용)

-- 수집 실행 이력
CREATE TABLE IF NOT EXISTS collection_runs (
    run_id        BIGSERIAL PRIMARY KEY,
    request       TEXT        NOT NULL,          -- 예: "12월 1주차 운영 리포트"
    period_start  DATE,
    period_end    DATE,
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    status        TEXT        NOT NULL DEFAULT 'running'  -- running / done / failed
);

-- 내부 데이터 집계 스냅샷 (개인정보 없는 통계만 저장)
CREATE TABLE IF NOT EXISTS internal_metrics (
    id            BIGSERIAL PRIMARY KEY,
    run_id        BIGINT REFERENCES collection_runs(run_id),
    metric_name   TEXT        NOT NULL,          -- 예: revenue, paying_users, item_wear_count
    dimension     TEXT,                          -- 예: item_id=123, category=top
    value         NUMERIC     NOT NULL,
    period_start  DATE        NOT NULL,
    period_end    DATE        NOT NULL,
    collected_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 외부 트렌드 / 인기 캐릭터 (출처 필수)
CREATE TABLE IF NOT EXISTS external_trends (
    id            BIGSERIAL PRIMARY KEY,
    run_id        BIGINT REFERENCES collection_runs(run_id),
    kind          TEXT        NOT NULL CHECK (kind IN ('fashion_trend', 'popular_character')),
    keyword       TEXT        NOT NULL,          -- 트렌드 키워드 또는 캐릭터명
    description   TEXT,
    source        TEXT        NOT NULL,          -- 출처 URL/기관명 (필수)
    source_grade  CHAR(1),                       -- 신뢰도 A/B/C (knowledge/baseline.md 참고)
    published_at  DATE,
    collected_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_internal_metrics_period ON internal_metrics (period_start, period_end);
CREATE INDEX IF NOT EXISTS idx_external_trends_run ON external_trends (run_id);
