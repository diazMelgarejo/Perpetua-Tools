"""Contract tests for the Cursor Cloud environment install hook."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest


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


def _functions(names: tuple[str, ...]) -> str:
    """Extract shell function definitions for isolated execution."""
    text = (ROOT / "scripts" / "cursor" / "cloud-install.sh").read_text(encoding="utf-8")
    chunks: list[str] = []
    for name in names:
        start = text.index(f"{name}() {{")
        end = text.index("\n}\n", start)
        chunks.append(text[start : end + 3])
    return "\n".join(chunks)


def _bash_makes_symlinks(directory: Path) -> bool:
    """Probe whether ``ln -s`` makes a real link (Git Bash copies without the symlink right)."""
    probe = directory / "probe"
    probe.mkdir()
    (probe / "target").write_text("x", encoding="utf-8")
    result = subprocess.run(
        ["bash", "-c", "ln -s target link && test -L link"], cwd=probe, check=False
    )
    return result.returncode == 0 and (probe / "link").is_symlink()


def test_publish_on_default_path_links_each_name(tmp_path: Path) -> None:
    """Verify publish on default path links each name."""
    bind = tmp_path / "bin"
    targets = {}
    for name in ("uv", "uvx", "gbrain"):
        target = tmp_path / name
        target.write_text(name, encoding="utf-8")
        targets[name] = target
    calls = "\n".join(
        f'publish_on_default_path {name} "{targets[name]}"' for name in targets
    )
    script = tmp_path / "harness.sh"
    script.write_text(
        "#!/bin/bash\nset -euo pipefail\n"
        'GBRAIN_VERSION="v0.60.809.0"\n'
        f'PUBLISH_BIN_DIR="{bind}"\n'
        f"{_functions(('publish_on_default_path', 'gbrain_is_pinned'))}\n"
        f"{calls}\n"
        'cat > "$1" <<\'EOF\'\n#!/bin/sh\necho "gbrain 10.60.809.0"\nEOF\n'
        'chmod +x "$1"\n'
        'if gbrain_is_pinned "$1"; then exit 3; fi\n'
        'cat > "$1" <<\'EOF\'\n#!/bin/sh\necho "gbrain 0.60.809.0"\nEOF\n'
        'gbrain_is_pinned "$1"\n',
        encoding="utf-8",
    )
    stub = tmp_path / "stub"
    result = subprocess.run(
        ["bash", str(script), str(stub)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    symlinks = _bash_makes_symlinks(tmp_path)
    for name, target in targets.items():
        link = bind / name
        assert link.read_text(encoding="utf-8") == name
        if symlinks:
            assert link.is_symlink()
            assert link.resolve() == target.resolve()
    if not symlinks:
        pytest.skip("ln -s copies here (no symlink right); publish and version checks passed")


def _stub(directory: Path, name: str, body: str) -> None:
    """Create a stub executable for the shell test."""
    directory.mkdir(exist_ok=True)
    path = directory / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def test_failed_gbrain_download_leaves_no_temp_file(tmp_path: Path) -> None:
    """Verify failed gbrain download leaves no temp file."""
    stubs = tmp_path / "stubs"
    _stub(stubs, "curl", "exit 22")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    script = tmp_path / "harness.sh"
    script.write_text(
        "#!/bin/bash\nset -euo pipefail\n"
        'GBRAIN_VERSION="v0.60.809.0"\n'
        'GBRAIN_SHA256="00"\n'
        f'HOME="{home}"\n'
        f'UV_BIN="{tmp_path / "uv"}"\n'
        f"{_functions(('gbrain_is_pinned', 'install_local_search_tools'))}\n"
        "install_local_search_tools\n",
        encoding="utf-8",
    )
    (tmp_path / "uv").write_text("", encoding="utf-8")
    env = {
        "PATH": f"{stubs}:/usr/bin:/bin",
        "TMPDIR": str(scratch),
        "HOME": str(home),
    }
    result = subprocess.run(
        ["bash", str(script)], capture_output=True, text=True, check=False, env=env
    )
    assert result.returncode != 0
    assert "download, checksum or install failed" in result.stderr
    assert list(scratch.iterdir()) == []


def test_unwritable_publish_dir_without_sudo_names_the_directory(
    tmp_path: Path,
) -> None:
    """Verify unwritable publish dir without sudo names the directory."""
    stubs = tmp_path / "stubs"
    _stub(stubs, "sudo", "exit 1")
    missing = tmp_path / "unwritable-bin"
    target = tmp_path / "tool"
    target.write_text("tool", encoding="utf-8")
    script = tmp_path / "harness.sh"
    script.write_text(
        "#!/bin/bash\nset -euo pipefail\n"
        # no-op mkdir keeps the directory absent, so the -w test fails even as root
        "mkdir() { :; }\n"
        f'PUBLISH_BIN_DIR="{missing}"\n'
        f"{_functions(('publish_on_default_path',))}\n"
        f'publish_on_default_path tool "{target}"\n',
        encoding="utf-8",
    )
    result = subprocess.run(
        ["bash", str(script)],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": f"{stubs}:/usr/bin:/bin"},
    )
    assert result.returncode != 0
    assert str(missing) in result.stderr
    assert "sudo -n" in result.stderr
