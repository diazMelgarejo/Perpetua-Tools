"""Contract tests for the Cursor Cloud environment install hook."""

from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_cloud_install_provisions_the_locked_dev_test_environment() -> None:
    """Install syncs the locked dev extra and defaults HOME like orama-system.

    The missing-uv path runs Astral's standalone installer without an in-script
    checksum. A later run accepts an executable already at
    ``$HOME/.local/bin/uv`` without a provenance or ownership check.
    """
    environment = json.loads(
        (ROOT / ".cursor" / "environment.json").read_text(encoding="utf-8")
    )
    install_command = environment["install"]
    script = (ROOT / "scripts" / "cursor" / "cloud-install.sh").read_text(
        encoding="utf-8"
    )

    assert install_command == "bash scripts/cursor/cloud-install.sh"
    assert "sync --extra dev --frozen" in script
    assert ".venv/bin/python -m pytest --version" in script
    assert "astral.sh/uv/install.sh" in script
    assert "python3 -m venv" not in script
    assert 'HOME="${HOME:-/home/ubuntu}"' in script
    assert "export HOME" in script
    assert "does not checksum the download" in script
    assert "same trust class" in script
    assert "Cloud VM is the trust boundary" in script
    assert 'PYTHON_BUNDLE="3.13.18"' in script
    assert "sqlite3.sqlite_version_info >= (3, 51, 3)" in script
    assert 'PY_MINOR="3.12"' not in script
    assert "uv_supports_bundle" in script
    assert 'python find --system --managed-python "${PYTHON_BUNDLE}"' in script
    assert "gbrain-linux-x64" in script
    assert "publish_on_default_path uvx" in script
    assert "code-review-graph --version" in script
