"""Bound a local analysis worker's wall time, then verify its JSON output.

The worker must write ONE state JSON object to stdout; diagnostics go to stderr.
The supervisor uses shell=False and kills its direct child on timeout.
It does not run a model or launch any program unless explicitly called.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
from pathlib import Path

from .runtime import InputContractError, execution_error, failed_result


def _stop_worker(process) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()


def _run_json_worker(command: list[str], *, timeout: float, stage: str, cwd=None, input_payload=None):
    if (not isinstance(command, list) or not command or
            any(not isinstance(p, str) or not p for p in command) or
            isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 300):
        return None, failed_result(execution_error(InputContractError(), stage + "_start"))
    try:
        stdin = json.dumps(input_payload, ensure_ascii=True, allow_nan=False) if input_payload is not None else None
        extra = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
                 if os.name == "nt" else {"start_new_session": True})
        process = subprocess.Popen(command, cwd=cwd, shell=False, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, stdin=subprocess.PIPE if input_payload is not None else subprocess.DEVNULL,
                                   text=True, encoding="utf-8", errors="replace", **extra)
    except Exception as exc:
        return None, failed_result(execution_error(exc, stage + "_start"))
    try:
        stdout, stderr = process.communicate(input=stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop_worker(process)
        try:
            process.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            if process.stdout:
                process.stdout.close()
            if process.stderr:
                process.stderr.close()
        return None, failed_result({"stage": stage, "code": "timeout", "retryable": True,
                              "attempts": 1, "exception_type": "TimeoutExpired",
                              "http_status": None, "worker_returncode": process.returncode})
    except Exception as exc:
        _stop_worker(process)
        return None, failed_result(execution_error(exc, stage))
    if process.returncode:
        return None, failed_result({"stage": stage, "code": "process_failed", "retryable": False,
                              "attempts": 1, "exception_type": None, "http_status": None,
                              "worker_returncode": process.returncode})
    if not stdout.strip():
        return None, failed_result({"stage": stage + "_output", "code": "missing_output", "retryable": False,
                              "attempts": 1, "exception_type": None, "http_status": None})
    try:
        state = json.loads(stdout, parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite")))
        if not isinstance(state, dict):
            raise ValueError("state must be an object")
    except (ValueError, TypeError):
        return None, failed_result({"stage": stage + "_output", "code": "invalid_output", "retryable": False,
                              "attempts": 1, "exception_type": "JSONDecodeError", "http_status": None})
    return state, None


def supervise_analysis(command: list[str], reference: dict, *, timeout: float = 30,
                       use_ai: bool = False, ai_reviewer=None, cwd: Path | None = None) -> dict:
    from .core import verify_state
    state, failure = _run_json_worker(command, timeout=timeout, stage="analysis", cwd=cwd)
    if failure:
        return failure
    return verify_state(state, reference, use_ai=use_ai, ai_reviewer=ai_reviewer)


def supervise_verification(command: list[str], *, timeout: float = 75, cwd=None,
                           expected_draft_sha256: str | None = None,
                           expected_reference_sha256: str | None = None) -> dict:
    """A process-level deadline, even if the provider SDK never raises TimeoutError."""
    result, failure = _run_json_worker(command, timeout=timeout, stage="verification", cwd=cwd)
    if failure:
        return failure
    valid = (type(result.get("passed")) is bool and result.get("route") in ("pass", "revise", "need_data", "human_review")
             and isinstance(result.get("issues"), list) and isinstance(result.get("feedback"), list)
             and isinstance(result.get("run_id"), str) and isinstance(result.get("scope"), str)
             and type(result.get("full_automated_verification")) is bool
             and ((result["route"] == "pass") == result["passed"]))
    if expected_draft_sha256 is not None and result.get("draft_sha256") != expected_draft_sha256:
        valid = False
    if result.get("passed"):
        valid = valid and not result["issues"] and result["scope"] in ("rules_only", "rules_and_ai")
        valid = valid and (result["full_automated_verification"] ==
                           (result["scope"] == "rules_and_ai" and result.get("ai_status") == "completed"))
        if expected_reference_sha256 is not None and result.get("reference_sha256") != expected_reference_sha256:
            valid = False
    if not valid:
        return failed_result({"stage": "verification_output", "code": "invalid_output", "retryable": False,
                              "attempts": 1, "exception_type": None, "http_status": None})
    return result
