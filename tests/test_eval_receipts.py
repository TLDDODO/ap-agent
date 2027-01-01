"""Step-5 eval script dry-run with the fake LLM. Not a live measurement."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_fake_llm_eval_writes_labeled_dry_run(tmp_path):
    out = tmp_path / "fake-pdf"
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "eval_receipts.py"),
            "--source",
            "pdf",
            "--fake-llm",
            "--out",
            str(out),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "FAKE-LLM DRY RUN" in proc.stdout
    payload = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert payload["mode"] == "fake-llm"
    assert "not a measured result" in payload["label"]
    assert len(payload["phases"]) == 3
    md = (out / "results.md").read_text(encoding="utf-8")
    assert "FAKE-LLM DRY RUN" in md
