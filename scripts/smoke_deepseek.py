"""One live DeepSeek text call. Requires DEEPSEEK_API_KEY in a local .env.

This script is intentionally NOT run by the test suite. Live smoke is done
on a machine that holds the key:

    python scripts/smoke_deepseek.py

It prints the model reply and exits non-zero if the key is missing or the
call fails. Tests stub the LLM; they never import this module to call out.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Allow `python scripts/smoke_deepseek.py` from the repo root without
# requiring an editable install, as long as src/ is on the path.
_REPO = Path(__file__).resolve().parent.parent
_SRC = _REPO / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

# Importing the client loads .env from the repo root.
from apagent.llm.client import call_model  # noqa: E402


def main() -> int:
    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not key:
        print(
            "DEEPSEEK_API_KEY is not set. Copy .env.example to .env and fill in the key.",
            file=sys.stderr,
        )
        return 1

    provider = os.getenv("LLM_PROVIDER", "deepseek")
    model = os.getenv("DEEPSEEK_MODEL") or "deepseek-flash"
    print(f"Calling provider={provider} model={model} ...")
    try:
        response = call_model(
            messages=[{"role": "user", "content": "Reply with the single word pong."}],
            tools=[],
            system="You are a connectivity smoke test. Reply briefly.",
            provider="deepseek",
        )
    except Exception as exc:  # noqa: BLE001 — smoke script surfaces any provider error
        print(f"DeepSeek call failed: {exc}", file=sys.stderr)
        return 1

    text = (response.get("text") or "").strip()
    print(text or "(empty reply)")
    usage = response.get("usage")
    if usage:
        print(f"usage: {usage}")
    return 0 if text else 1


if __name__ == "__main__":
    raise SystemExit(main())
