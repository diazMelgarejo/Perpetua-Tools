"""Legacy scripts that the forward-only Bash 3.2 gate would never re-check.

A whole-repo scan with the round-3 checker found ``mapfile`` (Bash 4+) in two older
scripts. The commit gate only checks added lines, so these lines would stay broken on
macOS /bin/bash until someone edited them. This file scans every line of the scripts
that were fixed, and runs the shared PR-body guard under /bin/bash with a fake ``gh``.
"""
from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = (
    "scripts/git/verify-pr-body-not-clobbered.sh",
    "scripts/git/alphaclaw-realign-contrib-branches.sh",
)
SYSTEM_BASH = Path("/bin/bash")


def _checker() -> ModuleType:
    """Load the canonical Bash 3.2 checker module from scripts/git."""
    spec = importlib.util.spec_from_file_location(
        "check_bash32_compat", ROOT / "scripts" / "git" / "check_bash32_compat.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules.setdefault(spec.name, module)  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("rel", SCRIPTS)
def test_every_line_is_bash32_compatible(rel: str) -> None:
    """Treat every line as added: the checker must report nothing."""
    path = ROOT / rel
    if not path.is_file():
        pytest.skip(f"{rel} is not shipped in this repository")
    source = path.read_text(encoding="utf-8")
    every_line = set(range(1, source.count("\n") + 2))
    assert _checker().scan_script(source, every_line) == []


def _fake_gh(bin_dir: Path, pr_numbers: str) -> None:
    """Write a fake gh that lists *pr_numbers* and returns a body with ## Summary."""
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        'case "$1 $2" in\n'
        f"  'pr list') printf '{pr_numbers}' ;;\n"
        "  'pr view') case \"$*\" in *.body*) printf '## Summary\\nok\\n' ;; *) printf 'title\\n' ;; esac ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)


@pytest.mark.skipif(not SYSTEM_BASH.exists(), reason="needs macOS /bin/bash")
@pytest.mark.parametrize(
    ("listed", "expected"),
    [("101\\n102\\n", ["OK  PR #101", "OK  PR #102"]), ("", ["OK  no open PRs"])],
)
def test_pr_body_guard_runs_under_system_bash(tmp_path: Path, listed: str, expected: list[str]) -> None:
    """The all-open-PRs path works under /bin/bash, with and without open PRs."""
    script = ROOT / "scripts" / "git" / "verify-pr-body-not-clobbered.sh"
    if not script.is_file():
        pytest.skip("script not shipped in this repository")
    _fake_gh(tmp_path / "bin", listed)
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}{os.pathsep}/usr/bin:/bin"}
    done = subprocess.run(
        [str(SYSTEM_BASH), str(script), "example/repo"],
        capture_output=True, text=True, env=env, check=False, timeout=60,
    )
    assert done.returncode == 0, done.stderr
    for line in expected:
        assert line in done.stdout
    assert "command not found" not in done.stderr
    assert shutil.which("bash")  # sanity: the harness itself had a shell


# --- round 4: PR listing must fail closed ------------------------------------------------

GUARD = ROOT / "scripts" / "git" / "verify-pr-body-not-clobbered.sh"


def _stub_gh(bin_dir: Path, list_body: str) -> None:
    """Write a stub gh whose ``pr list`` runs *list_body* (shell); ``pr view`` has a Summary."""
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        'case "$1 $2" in\n'
        f"  'pr list') {list_body} ;;\n"
        "  'pr view') case \"$*\" in *.body*) printf '## Summary\\nok\\n' ;; *) printf 'title\\n' ;; esac ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)


def _run_guard(tmp_path: Path, list_body: str) -> subprocess.CompletedProcess[str]:
    """Run the guard over all open PRs with the stub gh first on PATH."""
    _stub_gh(tmp_path / "bin", list_body)
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}{os.pathsep}/usr/bin:/bin"}
    return subprocess.run(
        ["bash", str(GUARD), "example/repo"], capture_output=True, text=True, env=env,
        check=False, timeout=60,
    )


def test_guard_empty_listing_is_ok(tmp_path: Path) -> None:
    """A successful, empty listing is the only way to get 'OK no open PRs'."""
    done = _run_guard(tmp_path, ":")
    assert done.returncode == 0, done.stderr
    assert "OK  no open PRs in example/repo" in done.stdout


@pytest.mark.parametrize("stderr_text", ["HTTP 401: Bad credentials", "HTTP 503: unavailable"])
def test_guard_listing_api_failure_is_not_no_open_prs(tmp_path: Path, stderr_text: str) -> None:
    """A failed gh pr list exits non-zero with its diagnostic and never claims 'no open PRs'."""
    done = _run_guard(tmp_path, f"echo '{stderr_text}' >&2; exit 1")
    assert done.returncode != 0
    assert "no open PRs" not in done.stdout
    assert "could not list open PRs" in done.stderr
    assert stderr_text in done.stderr


def test_guard_listing_partial_output_then_failure_is_failure(tmp_path: Path) -> None:
    """Output followed by a non-zero exit is still a failed listing."""
    done = _run_guard(tmp_path, "echo 101; echo 'HTTP 502' >&2; exit 1")
    assert done.returncode != 0
    assert "could not list open PRs" in done.stderr
    assert "OK  PR #101" not in done.stdout


@pytest.mark.parametrize("garbage", ["<html>oops</html>", "101 junk", "{\"message\":\"x\"}"])
def test_guard_unparseable_listing_is_failure(tmp_path: Path, garbage: str) -> None:
    """Exit 0 with non-numeric output is a parse failure, not an empty list."""
    done = _run_guard(tmp_path, f"printf '%s\\n' '{garbage}'")
    assert done.returncode != 0
    assert "no open PRs" not in done.stdout
    assert "unparseable" in done.stderr


def test_guard_stderr_noise_on_success_is_not_parsed(tmp_path: Path) -> None:
    """Warnings gh writes to stderr on success do not corrupt the PR numbers."""
    done = _run_guard(tmp_path, "echo 'warning: update available' >&2; echo 101")
    assert done.returncode == 0, done.stderr
    assert "OK  PR #101" in done.stdout


# --- round 4: a single PR body fetch must fail closed ------------------------------------


GH_CALL_LOG = "gh-calls.log"


def _run_single(tmp_path: Path, view_body: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the guard on one PR with a stub gh whose ``pr view`` runs *view_body* (shell).

    The stub appends every invocation to ``tmp_path / GH_CALL_LOG``; the file exists only if gh ran.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> '{tmp_path / GH_CALL_LOG}'\n"
        'case "$1 $2" in\n'
        "  'pr list') : ;;\n"
        f"  'pr view') {view_body} ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}/usr/bin:/bin"}
    return subprocess.run(
        ["bash", str(GUARD), "example/repo", *(args or ("7",))],
        capture_output=True, text=True, env=env, check=False, timeout=60,
    )


@pytest.mark.parametrize("stderr_text", ["HTTP 401: Bad credentials", "HTTP 503: unavailable"])
def test_guard_single_pr_api_failure_exits_3(tmp_path: Path, stderr_text: str) -> None:
    """A failed gh pr view is exit 3 with its diagnostic, never an 'empty body' verdict."""
    done = _run_single(tmp_path, f"echo '{stderr_text}' >&2; exit 1")
    assert done.returncode == 3, (done.stdout, done.stderr)
    assert "empty body" not in done.stdout
    assert "could not fetch body of PR #7" in done.stderr
    assert stderr_text in done.stderr


def test_guard_single_pr_successful_empty_body_is_a_failed_check(tmp_path: Path) -> None:
    """A successful fetch of an empty body is exit 1 (clobbered), distinct from an API failure."""
    done = _run_single(tmp_path, ": ")
    assert done.returncode == 1, (done.stdout, done.stderr)
    assert "FAIL PR #7: empty body" in done.stdout


def test_guard_single_pr_with_summary_passes(tmp_path: Path) -> None:
    """A body with ## Summary is exit 0 on the single-PR path."""
    done = _run_single(tmp_path, "printf '## Summary\\nok\\n'")
    assert done.returncode == 0, (done.stdout, done.stderr)


def test_guard_single_pr_non_numeric_number_exits_4(tmp_path: Path) -> None:
    """A PR argument that is not a number is a parse failure (exit 4), and gh is never called."""
    done = _run_single(tmp_path, "exit 1", "not-a-number")
    assert done.returncode == 4, (done.stdout, done.stderr)
    assert "not numeric" in done.stderr
    assert not (tmp_path / GH_CALL_LOG).exists(), "gh was invoked for an invalid PR number"


def test_guard_single_pr_valid_number_does_invoke_gh(tmp_path: Path) -> None:
    """Control for the call log: a valid number reaches the stub and leaves a log entry."""
    done = _run_single(tmp_path, "printf '## Summary\\nok\\n'", "7")
    assert done.returncode == 0, (done.stdout, done.stderr)
    log = tmp_path / GH_CALL_LOG
    assert log.is_file()
    assert "pr view" in log.read_text(encoding="utf-8")


def test_guard_listed_pr_fetch_failure_outranks_missing_summary(tmp_path: Path) -> None:
    """In the all-PRs path one failed fetch makes the whole run exit 3 after checking the rest."""
    _stub_gh(tmp_path / "bin", "printf '101\\n102\\n'")
    gh = tmp_path / "bin" / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        'case "$1 $2" in\n'
        "  'pr list') printf '101\\n102\\n' ;;\n"
        "  'pr view') case \"$3\" in 101) echo 'HTTP 500' >&2; exit 1 ;; *) printf 'no heading\\n' ;; esac ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}{os.pathsep}/usr/bin:/bin"}
    done = subprocess.run(["bash", str(GUARD), "example/repo"], capture_output=True, text=True,
                          env=env, check=False, timeout=60)
    assert done.returncode == 3, (done.stdout, done.stderr)
    assert "FAIL PR #102: missing ## Summary" in done.stdout
    assert "could not fetch body of PR #101" in done.stderr


# --- round 4: AlphaClaw replay under Bash 3.2 nounset ------------------------------------

REALIGN = ROOT / "scripts" / "git" / "alphaclaw-realign-contrib-branches.sh"
_BARE_ARRAY = re.compile(r'(?<!\+)"\$\{(\w+)\[@\]\}"')


def test_realign_has_no_unguarded_array_expansion() -> None:
    """Bash 3.2 + set -u: "${a[@]}" of an empty array is unbound; require ${a[@]+"${a[@]}"}."""
    if not REALIGN.is_file():
        pytest.skip("script not shipped in this repository")
    text = REALIGN.read_text(encoding="utf-8")
    assert "set -euo pipefail" in text
    assert _BARE_ARRAY.findall(text) == []


def _g(repo: Path, *args: str) -> str:
    """Run git in *repo* with no user/system config; return stdout."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env=env).stdout.strip()


def _scratch_alphaclaw(tmp_path: Path, contrib_commits: int) -> tuple[Path, Path, dict[str, str]]:
    """Build origin/AlphaClaw clones: main < integration; contrib has *contrib_commits* extra."""
    origin, ac = tmp_path / "origin.git", tmp_path / "AlphaClaw"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(ac)], check=True, capture_output=True)
    _g(ac, "config", "user.name", "t")
    _g(ac, "config", "user.email", "t@example.invalid")
    _g(ac, "checkout", "-q", "-b", "main")
    (ac / "base.txt").write_text("base\n")
    _g(ac, "add", "base.txt")
    _g(ac, "commit", "-qm", "base")
    _g(ac, "push", "-q", "origin", "main")
    _g(ac, "checkout", "-q", "-b", "integration")
    (ac / "int.txt").write_text("int\n")
    _g(ac, "add", "int.txt")
    _g(ac, "commit", "-qm", "integration")
    if contrib_commits:
        _g(ac, "checkout", "-q", "-b", "contrib")
        for n in range(contrib_commits):
            (ac / "scripts" / "git").mkdir(parents=True, exist_ok=True)
            (ac / "scripts" / "git" / f"c{n}.sh").write_text(f"echo {n}\n")
            _g(ac, "add", "scripts")
            _g(ac, "commit", "-qm", f"contrib {n}")
    else:
        _g(ac, "branch", "contrib", "main")  # behind integration: nothing to replay
    _g(ac, "checkout", "-q", "integration")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(REALIGN, scripts / REALIGN.name)
    (scripts / "alphaclaw-sync-integration-with-main.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    env = {**os.environ, "ALPHACLAW_INSTALL_DIR": str(ac), "ALPHACLAW_UPSTREAM_BRANCH": "main",
           "ALPHACLAW_INTEGRATION_BRANCH": "integration", "ALPHACLAW_CONTRIB_BRANCHES": "contrib",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    return ac, scripts / REALIGN.name, env


def _bash_binaries() -> list[str]:
    """Bash 3.2 first when this machine has one, then the default bash."""
    found = [str(p) for p in map(Path, ("/bin/bash", "/usr/bin/bash", "/usr/local/bin/bash")) if p.exists()]
    return list(dict.fromkeys(found)) or ["bash"]


@pytest.mark.parametrize("contrib_commits", [0, 2])
@pytest.mark.parametrize("bash", _bash_binaries())
def test_realign_replay_empty_and_non_empty_under_nounset(tmp_path: Path, bash: str, contrib_commits: int) -> None:
    """Empty and non-empty replay lists both finish under set -u (native bash here)."""
    if not REALIGN.is_file():
        pytest.skip("script not shipped in this repository")
    ac, script, env = _scratch_alphaclaw(tmp_path, contrib_commits)
    done = subprocess.run([bash, str(script)], capture_output=True, text=True, env=env,
                          check=False, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "unbound variable" not in done.stderr
    assert "contrib branches aligned" in done.stdout
    ahead = _g(ac, "rev-list", "--count", "integration..contrib")
    assert ahead == str(contrib_commits)
