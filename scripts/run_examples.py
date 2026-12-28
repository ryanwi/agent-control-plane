"""Run every example script and fail if any exits non-zero.

Usage:
    uv run python scripts/run_examples.py

Each example runs in a throwaway directory so the SQLite files it creates are
discarded. Examples that need a third-party agent SDK and an API key are skipped.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
NEEDS_EXTERNAL_SDK = {"claude_agent_sdk_integration.py", "openai_agents_sdk_integration.py"}
TIMEOUT_SECONDS = 120


def main() -> None:
    failed: list[str] = []
    scripts = sorted(p for p in EXAMPLES_DIR.glob("*.py") if p.name not in NEEDS_EXTERNAL_SDK)
    for script in scripts:
        with tempfile.TemporaryDirectory() as workdir:
            try:
                result = subprocess.run(
                    [sys.executable, str(script)],
                    cwd=workdir,
                    capture_output=True,
                    text=True,
                    timeout=TIMEOUT_SECONDS,
                    stdin=subprocess.DEVNULL,
                    env={**os.environ, "DEMO_PAUSE_SECONDS": "0"},
                    check=False,
                )
            except subprocess.TimeoutExpired:
                failed.append(script.name)
                print(f"TIMEOUT {script.name}")
                continue
        if result.returncode != 0:
            failed.append(script.name)
            last_line = (result.stderr.strip().splitlines() or ["(no stderr)"])[-1]
            print(f"FAIL {script.name}: {last_line}")
    print(f"examples: {len(scripts) - len(failed)} passed, {len(failed)} failed, {len(NEEDS_EXTERNAL_SDK)} skipped")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
