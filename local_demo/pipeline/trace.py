"""[진단용] 단계별 타임스탬프 로그 + LLM 호출 추적.

목적: 리포트 생성이 어디서 멈추는지 확인
  정량 json 저장 완료 → LLM 요청 시작/응답 수신/예외 → 초안 파일 저장 시도
  → 검증 요청 시작/응답 수신/예외 → 최종본 저장 시도

로그는 콘솔과 local_demo/outputs/trace_YYYYMMDD_HHMMSS.log 에 동시에 남는다 (줄마다 즉시 기록).
프로세스가 멈춰 강제 종료해도 파일의 '마지막 줄'이 멈춘 지점이다.

LLM 호출마다 찍는 값:
  - 요청 길이(문자 수) + 토큰 수(count_tokens API, 실패 시 사유)
  - max_tokens(max_output_tokens, 미설정이면 '모델 기본값')
  - 재시도: 시도 번호 / 최대 시도, 각 시도의 시작·종료 시각과 소요 시간
  - 응답: finish_reason(MAX_TOKENS 면 출력 잘림), usage(input/output 토큰), 응답 길이
  - 예외: 예외 타입, HTTP code/status(있으면), 메시지
SDK 내부 재시도는 끄고(max_retries=1) 여기서 직접 재시도해 횟수를 로그로 남긴다.

환경변수 (.env 또는 셸):
  DEMO_LLM_TIMEOUT   호출 1회 타임아웃 초 (기본 180)
  DEMO_LLM_RETRIES   최대 시도 횟수 (기본 3)
  DEMO_MAX_TOKENS    max_output_tokens (기본: 미설정 = 모델 기본값)
기본 모델이 최대 시도 횟수만큼 모두 실패하고 마지막 오류가 503 일 때만 예비 모델로 전환한다 (run_demo.py 의 DEMO_FALLBACK_MODEL).
"""
import logging
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.runnables import Runnable

from src.config import is_503  # 503 판별은 팀 코드와 같은 기준 사용

LOG = logging.getLogger("demo.trace")
LLM_TIMEOUT = float(os.getenv("DEMO_LLM_TIMEOUT", "180"))
LLM_RETRIES = int(os.getenv("DEMO_LLM_RETRIES", "3"))
MAX_TOKENS = int(os.environ["DEMO_MAX_TOKENS"]) if os.getenv("DEMO_MAX_TOKENS") else None

_log_path: Path | None = None


def setup(out_dir: Path) -> Path:
    """로거 초기화 (프로세스당 1회). 로그 파일 경로를 반환."""
    global _log_path
    if _log_path:
        return _log_path
    out_dir.mkdir(parents=True, exist_ok=True)
    _log_path = out_dir / f"trace_{datetime.now():%Y%m%d_%H%M%S}.log"
    fmt = logging.Formatter("%(asctime)s.%(msecs)03d [%(threadName)s] %(message)s", "%H:%M:%S")
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # Windows 콘솔 한글
    except Exception:
        pass
    for h in (logging.StreamHandler(sys.stdout), logging.FileHandler(_log_path, encoding="utf-8")):
        h.setFormatter(fmt)
        LOG.addHandler(h)
    LOG.setLevel(logging.INFO)
    LOG.propagate = False
    log("=" * 70)
    log(f"추적 로그 시작 → {_log_path}")
    log(f"설정: timeout={LLM_TIMEOUT}s, 최대 시도={LLM_RETRIES}, max_tokens={MAX_TOKENS or '모델 기본값'}")
    return _log_path


def log(msg: str) -> None:
    LOG.info(msg)


def log_exception(where: str, e: BaseException) -> None:
    log(f"[예외] {where}: {describe_error(e)}")
    for line in traceback.format_exc().rstrip().splitlines():
        log(f"    {line}")


def describe_error(e: BaseException) -> str:
    parts = [type(e).__name__]
    for attr in ("code", "status", "status_code"):
        v = getattr(e, attr, None)
        if v not in (None, ""):
            parts.append(f"{attr}={v}")
    msg = str(e).replace("\n", " ")
    return f"{' '.join(parts)} — {msg[:500]}"


def _as_text(input_: Any) -> str:
    if hasattr(input_, "to_string"):  # PromptValue
        return input_.to_string()
    if isinstance(input_, list):
        return "\n".join(str(getattr(m, "content", m)) for m in input_)
    return str(input_)


def _response_info(msg: Any) -> str:
    meta = getattr(msg, "response_metadata", {}) or {}
    usage = getattr(msg, "usage_metadata", None) or {}
    text = getattr(msg, "text", None)  # langchain-core 1.x: 속성(str), 호출하면 경고
    length = len(text) if isinstance(text, str) else len(str(getattr(msg, "content", "")))
    finish = meta.get("finish_reason", "?")
    warn = "  ⚠ 출력이 max_tokens 에서 잘림" if str(finish).upper() == "MAX_TOKENS" else ""
    return (f"finish_reason={finish}, input_tokens={usage.get('input_tokens', '?')}, "
            f"output_tokens={usage.get('output_tokens', '?')}, 응답 길이={length:,}자{warn}")


fallback_events: list[str] = []  # 이번 실행에서 예비 모델로 전환된 호출 (운영자 플래그용, run_report 가 초기화)


class TracedLLM(Runnable):
    """ChatGoogleGenerativeAI 를 감싸 호출마다 로그를 남긴다.
    `PROMPT | llm` 체인과 `llm.with_structured_output(Schema)` 둘 다 지원.
    fallback=(예비 LLM, 모델명) 을 주면 기본 모델이 LLM_RETRIES 번 모두 실패하고 그 오류가 503 일 때만 예비 모델로 전환한다."""

    def __init__(self, llm, label: str, schema=None, fallback: tuple[Any, str] | None = None):
        self.llm, self.label, self.schema, self.fallback = llm, label, schema, fallback

    def with_structured_output(self, schema, **_):
        return TracedLLM(self.llm, self.label, schema, self.fallback)

    def _thinking(self) -> str:
        level = getattr(self.llm, "reasoning_effort", None)  # thinking_level 의 내부 필드명
        budget = getattr(self.llm, "thinking_budget", None)
        if level is None and budget is None:
            return "thinking=모델 기본값"
        return f"thinking_level={level or '-'}, thinking_budget={budget if budget is not None else '-'}"

    def _count_tokens(self, text: str) -> str:
        t = time.perf_counter()
        try:
            return f"{self.llm.get_num_tokens(text):,} 토큰 (count_tokens {time.perf_counter() - t:.1f}s)"
        except Exception as e:  # 토큰 계산 실패는 본 호출과 무관하게 넘어간다
            return f"토큰 계산 실패({describe_error(e)[:120]})"

    def invoke(self, input, config=None, **kwargs):
        text = _as_text(input)
        log(f"[LLM:{self.label}] 요청 준비 — 요청 길이 {len(text):,}자, {self._count_tokens(text)}, "
            f"max_tokens={MAX_TOKENS or '모델 기본값'}, {self._thinking()}, structured={self.schema.__name__ if self.schema else 'X'}")
        try:
            return self._invoke_with_retries(self.llm, input, config)
        except Exception as e:
            if not self.fallback:
                raise
            if not is_503(e):  # 503 이 아닌 오류(인증·잘못된 요청·429·타임아웃·파싱 실패 등)는 예비 모델로 넘기지 않음
                log(f"[LLM:{self.label}] 기본 모델 실패 — 503 이 아니므로 예비 모델 전환 안 함")
                raise
            fb_llm, fb_model = self.fallback
            log(f"[LLM:{self.label}] 기본 모델 503({describe_error(e)[:120]}) → 예비 모델 {fb_model} 로 전환")
            fallback_events.append(f"{self.label} → {fb_model}")
            return self._invoke_with_retries(fb_llm, input, config)

    def _invoke_with_retries(self, llm, input, config):
        runner = (llm.with_structured_output(self.schema, include_raw=True)
                  if self.schema else llm)
        last_error: BaseException | None = None
        for attempt in range(1, LLM_RETRIES + 1):
            start = time.perf_counter()
            log(f"[LLM:{self.label}] 요청 시작 — 시도 {attempt}/{LLM_RETRIES} (timeout {LLM_TIMEOUT:.0f}s)")
            try:
                out = runner.invoke(input, config)
            except Exception as e:
                last_error = e
                log(f"[LLM:{self.label}] 예외 — 시도 {attempt}/{LLM_RETRIES}, "
                    f"{time.perf_counter() - start:.1f}s 경과: {describe_error(e)}")
                if attempt < LLM_RETRIES:
                    wait = 2 ** attempt
                    log(f"[LLM:{self.label}] {wait}s 후 재시도")
                    time.sleep(wait)
                continue
            elapsed = time.perf_counter() - start
            if not self.schema:
                log(f"[LLM:{self.label}] 응답 수신 — 시도 {attempt}, {elapsed:.1f}s, {_response_info(out)}")
                return out
            log(f"[LLM:{self.label}] 응답 수신 — 시도 {attempt}, {elapsed:.1f}s, {_response_info(out['raw'])}")
            if out.get("parsed") is None:
                err = out.get("parsing_error")
                last_error = RuntimeError(f"구조화 출력 파싱 실패: {err!r}")
                log(f"[LLM:{self.label}] 예외 — 구조화 출력 파싱 실패 (parsed=None): {err!r}")
                if attempt < LLM_RETRIES:
                    continue
                break
            return out["parsed"]
        log(f"[LLM:{self.label}] 최종 실패 — {LLM_RETRIES}회 시도 모두 실패")
        raise last_error  # type: ignore[misc]
