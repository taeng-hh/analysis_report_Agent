"""Failure classification, bounded retries, and explicit operator handoff.

No provider request is made here. The caller supplies the operation.
Exception messages and request/response bodies are deliberately not logged.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable


class InputContractError(ValueError):
    pass


class ResponseContractError(ValueError):
    pass


class MissingAPIKeyError(RuntimeError):
    pass


class ReviewFailure(Exception):
    def __init__(self, detail: dict):
        super().__init__(detail["code"])
        self.detail = detail


def digest(value) -> str:
    encoded = value if isinstance(value, str) else json.dumps(
        value, sort_keys=True, ensure_ascii=False, allow_nan=False, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def execution_error(exc: Exception, stage: str, *, attempts: int = 1) -> dict:
    status = None
    cursor = exc
    for _ in range(5):
        for attr in ("status_code", "code", "status"):
            candidate = getattr(cursor, attr, None)
            if isinstance(candidate, int) and not isinstance(candidate, bool):
                status = candidate
                break
        if status is not None:
            break
        cursor = cursor.__cause__ or cursor.__context__
        if cursor is None:
            break
    if status == 400:
        code = "invalid_request"
    elif status == 404:
        code = "model_not_found"
    elif status in (401, 403):
        code = "authentication_error"
    elif status == 429:
        code = "rate_limited"
    elif status in (500, 502, 503, 504):
        code = "service_unavailable"
    elif isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
        code = "timeout"
    elif isinstance(exc, ConnectionError):
        code = "connection_error"
    elif isinstance(exc, ImportError):
        code = "dependency_missing"
    elif isinstance(exc, ResponseContractError):
        code = "invalid_ai_response"
    elif isinstance(exc, InputContractError):
        code = "invalid_input"
    elif isinstance(exc, MissingAPIKeyError):
        code = "missing_api_key"
    else:
        code = "execution_error"
    return {"stage": stage, "code": code, "exception_type": type(exc).__name__,
            "http_status": status, "retryable": code in {
                "timeout", "rate_limited", "service_unavailable", "connection_error"},
            "attempts": attempts}


def bounded_call(operation: Callable, *, stage: str, max_attempts: int = 1) -> tuple[object, int]:
    if type(max_attempts) is not int or not 1 <= max_attempts <= 3:
        raise InputContractError("재시도는 1~3회 범위로 명시해야 합니다.")
    for attempt in range(1, max_attempts + 1):
        try:
            return operation(), attempt
        except Exception as exc:
            detail = ({**exc.detail, "attempts": attempt} if isinstance(exc, ReviewFailure)
                      else execution_error(exc, stage, attempts=attempt))
            if not detail["retryable"] or attempt == max_attempts:
                raise ReviewFailure(detail) from None
    raise AssertionError("unreachable")


ERROR_LABELS = {
    "authentication_error": "API 인증 실패", "rate_limited": "API 사용량 제한",
    "service_unavailable": "AI 서비스 일시 장애", "timeout": "응답 시간 초과",
    "connection_error": "AI 연결 실패", "dependency_missing": "필수 패키지 없음",
    "invalid_ai_response": "AI 응답 형식 또는 판정 모순", "invalid_input": "입력 형식 오류",
    "missing_output": "에이전트 결과 없음", "process_failed": "에이전트 프로그램 비정상 종료",
    "invalid_output": "에이전트 결과 JSON 오류", "execution_error": "검증 실행 실패",
    "missing_api_key": "API 키 설정 없음", "revision_limit": "재작성 한도 도달",
    "unsupported_scope": "현재 검증 범위를 벗어난 장기 보고서",
    "invalid_request": "AI 요청 설정 오류", "model_not_found": "모델 또는 API 경로를 찾지 못함",
}


def failed_result(detail: dict, *, draft: str = "", checks: list | None = None) -> dict:
    label = ERROR_LABELS.get(detail["code"], "실행 실패")
    return {
        "passed": False, "rule_checks_passed": False, "route": "human_review",
        "feedback": [f"[VC-00] {detail['stage']} — {label} — 설정·실행 기록을 확인한 뒤 재실행 또는 직접 검수"],
        "issues": [{"rule_id": "VC-00", "area": "검증 실행", "location": detail["stage"],
                    "message": label, "fix": "오류 원인 확인 후 재실행 또는 운영자 직접 검수",
                    "route": "human_review", "expected": None, "actual": None}],
        "checks": checks or [], "scope": "incomplete", "ai_status": "failed" if detail["stage"] == "ai_review" else "not_requested",
        "ai_rule_sections": [], "full_automated_verification": False,
        "verification_status": "incomplete", "next_action": "operator_review",
        "human_review": "pending", "human_review_required": True,
        "missing_data": [], "execution_failure": detail,
        "draft_sha256": digest(draft) if isinstance(draft, str) else None,
        "run_id": uuid.uuid4().hex,
        "checked_at": datetime.now(timezone(timedelta(hours=9))).isoformat(),
        "coverage_note": "실행이 완료되지 않았습니다. 이전 실행의 통과 결과를 재사용하지 않습니다.",
    }
