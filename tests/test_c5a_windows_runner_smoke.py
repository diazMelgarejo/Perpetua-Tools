"""Smoke the C5a native rehearsal runner on this host and check redaction."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "docs/next/c5a-windows-native/run_c5a_cleanup_reclaim_resume.py"


def test_c5a_runner_writes_redacted_receipt(tmp_path: Path) -> None:
    """The rehearsal script completes and omits account/home identifiers."""
    out_dir = tmp_path / "receipt"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--out", str(out_dir)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        timeout=60,
        check=False,
    )
    receipt_path = out_dir / "receipt.json"
    assert receipt_path.is_file(), proc.stderr
    body = receipt_path.read_text(encoding="utf-8")
    for key in ("USERNAME", "USER", "COMPUTERNAME", "HOSTNAME", "LOGNAME"):
        token = os.environ.get(key, "").strip()
        if len(token) >= 3:
            assert token not in body
    assert "/home/" not in body
    assert "Users\\" not in body and "/Users/" not in body
    payload = json.loads(body)
    assert payload["status"] in {"PASS", "FAIL"}
    assert payload.get("product_v2_called") is not True
    if os.name == "posix":
        assert proc.returncode == 0, proc.stderr + proc.stdout
        assert payload["status"] == "PASS"
        assert payload["cleanup_holds"] is True
        assert payload["reclaim_lost_race"] is True
        assert payload["external_effect"] == "COMMITTED"
