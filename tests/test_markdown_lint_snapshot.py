"""``materialize`` of scripts/git/markdown_lint_snapshot.py on a volume that ignores case.

The shell suite meets real name collisions only on such volumes, so Linux CI never sees a refusal.
These tests run the real ``materialize`` against a real Git index and emulate the volume by
redirecting the module's ``open``. The gate wrapper starts the linter only after ``materialize``
succeeds, so a refusal that writes no ``args.z`` means nothing is linted.
"""
from __future__ import annotations

import builtins
import importlib.util
import os
import subprocess
from pathlib import Path
from types import ModuleType
from typing import IO, Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "git" / "markdown_lint_snapshot.py"
if not SCRIPT.is_file():
    pytest.skip("markdown_lint_snapshot.py is not in this repository", allow_module_level=True)

# Two folders whose configurations extend files that differ only in case.
CASE_PAIR = {
    "one/.markdownlint.json": '{"extends": "../rules/base.json"}',
    "two/.markdownlint.json": '{"extends": "../rules/BASE.json"}',
    "rules/base.json": '{"default": true}',
    "rules/BASE.json": '{"default": false}',
}
# Two folders whose configurations extend one and the same file.
SHARED = {
    "one/.markdownlint.json": '{"extends": "../rules/base.json"}',
    "two/.markdownlint.json": '{"extends": "../rules/base.json"}',
    "rules/base.json": '{"default": true}',
}
STAGED = ("one/doc.md", "two/doc.md")


def _load_subject() -> ModuleType:
    """Import a fresh copy of the subject script, so patches never leak between tests."""
    spec = importlib.util.spec_from_file_location("markdown_lint_snapshot_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(*args: str, data: str | None = None) -> str:
    """Run Git in the current directory and return its stripped stdout."""
    done = subprocess.run(["git", *args], input=data, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _stage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configs: dict[str, str]) -> tuple[Path, Path]:
    """Index *configs* in a new repository, enter it, and return the ``(snap, work)`` directories.

    Entries go straight into the index, so both spellings of a name exist on any volume. As the gate
    wrapper does, this also lists the staged Markdown in ``work`` and writes it into ``snap``.
    """
    for name in _git("rev-parse", "--local-env-vars").split():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    repo, snap, work = tmp_path / "repo", tmp_path / "snap", tmp_path / "work"
    for directory in (repo, snap, work):
        directory.mkdir()
    monkeypatch.chdir(repo)
    _git("init", "-q")
    files = {**configs, **dict.fromkeys(STAGED, "# Title\n")}
    for path, text in files.items():
        blob = _git("hash-object", "-w", "--stdin", data=text)
        _git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
    assert sorted(_git("ls-files").splitlines()) == sorted(files)
    for path in STAGED:
        (snap / path).parent.mkdir()
        (snap / path).write_text(files[path], encoding="utf-8")
    (work / "staged.z").write_bytes(b"".join(path.encode() + b"\0" for path in STAGED))
    return snap, work


def _ignore_case(module: ModuleType, monkeypatch: pytest.MonkeyPatch, snap: Path) -> None:
    """Make the module's writes into *snap* behave as on a volume that ignores case."""

    def fake_open(file: str, mode: str = "r", *args: Any, **kwargs: Any) -> IO[Any]:
        """Open *file*, but write to an existing entry whose name differs from it only in case."""
        if "w" in mode and Path(file).is_relative_to(snap):
            target = snap
            for part in Path(file).relative_to(snap).parts:
                held = os.listdir(target) if target.is_dir() else []
                if part not in held:
                    part = next((name for name in held if name.casefold() == part.casefold()), part)
                target = target / part
            file = str(target)
        return builtins.open(file, mode, *args, **kwargs)

    monkeypatch.setattr(module, "open", fake_open, raising=False)


def _volume_ignores_case(directory: Path) -> bool:
    """Tell whether the volume holding *directory* treats two spellings as one name."""
    (directory / "case-probe").touch()
    return (directory / "CASE-PROBE").exists()


def test_case_only_config_pair_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The second file would silently replace the first, so ``materialize`` refuses."""
    snap, work = _stage(tmp_path, monkeypatch, CASE_PAIR)
    module = _load_subject()
    _ignore_case(module, monkeypatch, snap)

    with pytest.raises(SystemExit) as refusal:
        module.materialize(str(snap), str(work))

    assert refusal.value.code == 1
    assert "under its own name" in capsys.readouterr().err
    assert not (work / "args.z").exists()


def test_case_only_config_pair_is_accepted_where_case_matters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A volume that tells the two names apart holds both, so there is nothing to refuse."""
    if _volume_ignores_case(tmp_path):
        pytest.skip("this volume ignores case")
    snap, work = _stage(tmp_path, monkeypatch, CASE_PAIR)

    _load_subject().materialize(str(snap), str(work))

    assert (work / "args.z").is_file()


def test_config_shared_by_two_folders_is_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Writing one file twice under the same name is no collision, even when case is ignored."""
    snap, work = _stage(tmp_path, monkeypatch, SHARED)
    module = _load_subject()
    _ignore_case(module, monkeypatch, snap)

    module.materialize(str(snap), str(work))

    assert (work / "args.z").is_file()
