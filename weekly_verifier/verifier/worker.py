"""Private worker protocol for a bounded CLI AI check. One JSON object on stdout."""
import argparse
import json
from pathlib import Path

from .core import verify_state
from .runtime import InputContractError, execution_error, failed_result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--reference", required=True, type=Path)
    parser.add_argument("--ai", action="store_true")
    args = parser.parse_args()
    try:
        state = json.loads(args.state.read_text(encoding="utf-8-sig"))
        reference = json.loads(args.reference.read_text(encoding="utf-8-sig"))
        from .semantic import _review_provider
        result = verify_state(state, reference, use_ai=args.ai,
                              ai_reviewer=_review_provider if args.ai else None)
    except Exception:
        result = failed_result(execution_error(InputContractError(), "input_load"))
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))


if __name__ == "__main__":
    main()
