"""Private provider worker; only the parent decides whether its output is a pass."""
import json
import sys

from .runtime import execution_error
from .semantic import _review_provider


if __name__ == "__main__":
    try:
        payload = json.load(sys.stdin)
        result = _review_provider(**payload)
    except Exception as exc:
        result = {"_failure": execution_error(exc, "ai_review")}
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
