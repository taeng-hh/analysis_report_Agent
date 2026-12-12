"""Persist a result and operator handoff without copying prompts or raw errors."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False, default=str)
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save_verification(path: Path, result: dict) -> None:
    atomic_json(path, result)
    failure = result.get("execution_failure")
    reason = (f"실패 단계: {failure['stage']}\n오류 종류: {failure['code']}\n"
              f"시도 횟수: {failure['attempts']}\n" if failure else "실행 오류는 기록되지 않았습니다.\n")
    lines = ["# 운영자 확인", "", f"실행 ID: {result['run_id']}",
             f"판정: {result['route']}", f"검사 범위: {result['scope']}", "", reason,
             "## 확인할 내용", ""]
    lines += ["- " + text for text in result["feedback"]] or ["- 출처 원문과 제안 내용을 최종 확인하세요."]
    lines += ["", "실행 실패를 보고서 오류와 구분합니다. 실패한 결과를 배포하지 마세요.",
              "실제 AI 호출 및 사람의 승인 여부는 별도로 확인해야 합니다."]
    path.with_name(path.stem + "_handoff.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    event = {"run_id": result["run_id"], "checked_at": result.get("checked_at"),
             "route": result["route"], "scope": result["scope"], "passed": result["passed"],
             "execution_failure": failure}
    with path.with_name("verification_events.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")
