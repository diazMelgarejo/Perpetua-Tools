"""Step 6b of scripts/fix-xcode-claude.sh: the alphaclaw MCP registration.

The whole script runs on a copy of the checkout, with a temporary HOME and
stand-in programs, so nothing outside the temporary folder is written. The
stand-in ``claude`` prints what the real CLI prints.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "fix-xcode-claude.sh"
RELATIVE = "packages/alphaclaw-mcp/src/index.ts"
SECRET = "do-not-print-this-value"

LOCAL = "Local config (private to you in this project)"
USER = "User config (available in all your projects)"
PROJECT = "Project config (shared via .mcp.json)"
CONNECTED = "✔ Connected"
FAILED = "✘ Failed to connect"
PENDING = "⏸ Pending approval (run `claude` here and approve when asked)"

FAKE_CLAUDE = """#!/usr/bin/env bash
if [[ "$1" != "mcp" ]]; then echo "2.0.0 (stand-in)"; exit 0; fi
echo "$*" >> "$FAKE_DIR/calls"
case "$2" in
    get)
        if [[ "$3" != "alphaclaw" ]]; then exit 1; fi
        cat "$FAKE_DIR/get.txt"
        exit "$(cat "$FAKE_DIR/get.rc")" ;;
    list) cat "$FAKE_DIR/list.txt" ;;
    add)  if [[ -f "$FAKE_DIR/add.fail" && "$*" == *alphaclaw* ]]; then exit 1; fi ;;
esac
"""


def _bash() -> str:
    """Path of a real bash; the test is skipped where there is none."""
    if os.name != "nt":
        found = shutil.which("bash")
    else:
        # A bare "bash" can resolve to WSL; use the one shipped with Git.
        git = shutil.which("git")
        candidates = [os.environ.get("HERMES_GIT_BASH_PATH")]
        if git:
            candidates += [str(p / "bin" / "bash.exe") for p in Path(git).parents]
        found = next((c for c in candidates if c and Path(c).is_file()), None)
    if not found:
        pytest.skip("bash not available")
    return found


def _write(path: Path, text: str) -> None:
    """Write a file with Unix line ends, making its folder first."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


class Checkout:
    """A throwaway copy of the script plus the stand-in programs."""

    def __init__(self, base: Path) -> None:
        """Lay out the copy, the stand-ins and an empty HOME under ``base``."""
        self.repo = base / "repo"
        self.fake = base / "fake"
        self.home = base / "home"
        self.home.mkdir()
        _write(self.repo / "scripts" / SCRIPT.name, SCRIPT.read_text(encoding="utf-8"))
        _write(self.repo / RELATIVE, "")
        stubs = {
            "claude": FAKE_CLAUDE,
            "npm": '#!/usr/bin/env bash\necho "$HOME/.local"\n',
            "xcrun": "#!/usr/bin/env bash\nexit 1\n",
            "xcode-select": "#!/usr/bin/env bash\nexit 1\n",
            "python3": "#!/usr/bin/env bash\nexit 0\n",
        }
        for name, body in stubs.items():
            _write(self.repo / "bin" / name, body)
            (self.repo / "bin" / name).chmod(0o755)
        _write(self.fake / "calls", "")
        _write(self.fake / "list.txt", "")
        self.entry = self.shell('printf %s "$(pwd)"') + "/" + RELATIVE

    def shell(self, command: str) -> str:
        """Run a bash command in the copy; return its output, or fail the test."""
        env = dict(os.environ, HOME=str(self.home), FAKE_DIR=self.fake.as_posix())
        done = subprocess.run(
            [_bash(), "-c", command],
            cwd=self.repo,
            env=env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout + done.stderr

    def registered(self, scope: str, args: str, status: str = CONNECTED) -> None:
        """Answer ``mcp get`` and ``mcp list`` like the real CLI."""
        env = "ALPHACLAW_MCP_PROFILE=readonly" if scope == PROJECT else "TOKEN=[REDACTED]"
        flag = scope.split()[0].lower()
        _write(
            self.fake / "get.txt",
            f"alphaclaw:\n  Scope: {scope}\n  Status: {status}\n  Type: stdio\n"
            f"  Command: node\n  Args: {args}\n  Environment:\n    {env}\n"
            f"    API_KEY={SECRET}\n\n"
            f"To remove this server, run: claude mcp remove alphaclaw -s {flag}\n",
        )
        _write(self.fake / "get.rc", "0")
        _write(self.fake / "list.txt", f"alphaclaw: node {args} - {status}\n")

    def get_fails(self, message: str) -> None:
        """Let ``mcp get`` fail with this message."""
        _write(self.fake / "get.txt", message + "\n")
        _write(self.fake / "get.rc", "1")

    def run(self) -> str:
        """Run the whole script; it must finish and never print the secret."""
        out = self.shell(
            'PATH="$(pwd)/bin:$PATH" exec bash scripts/fix-xcode-claude.sh'
        )
        assert "Fix complete!" in out
        assert SECRET not in out
        return out

    def changes(self) -> list[str]:
        """Calls that add or remove an alphaclaw registration."""
        calls = (self.fake / "calls").read_text(encoding="utf-8").splitlines()
        return [
            c for c in calls
            if c.split()[1] not in ("get", "list") and "alphaclaw" in c
        ]


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    """A fresh copy for each test."""
    return Checkout(tmp_path)


def test_missing_entry_is_added(checkout: Checkout) -> None:
    """Without a registration, the script adds one for this checkout."""
    checkout.get_fails('No MCP server named "alphaclaw". Run `claude mcp add` to add one.')
    out = checkout.run()
    assert "Registered 'alphaclaw' MCP server" in out
    assert checkout.changes() == [
        f"mcp add --transport stdio alphaclaw -- node {checkout.entry}"
    ]


def test_failed_add_does_not_stop_the_script(checkout: Checkout) -> None:
    """A failed ``mcp add`` is reported and the later steps still run."""
    checkout.get_fails('No MCP server named "alphaclaw".')
    _write(checkout.fake / "add.fail", "")
    assert "Could not register the 'alphaclaw' MCP server" in checkout.run()


def test_current_absolute_entry_is_kept(checkout: Checkout) -> None:
    """An entry with this checkout's full path is left as it is."""
    checkout.registered(LOCAL, checkout.entry)
    assert "already registered (scope: local)" in checkout.run()
    assert checkout.changes() == []


def test_current_windows_form_entry_is_kept(checkout: Checkout) -> None:
    """The same path in its Windows spelling counts as current too."""
    mixed = checkout.shell(
        f'command -v cygpath >/dev/null && cygpath -m "{checkout.entry}" || true'
    ).strip()
    if not mixed:
        pytest.skip("cygpath only exists on Windows")
    checkout.registered(USER, mixed)
    assert "already registered (scope: user)" in checkout.run()
    assert checkout.changes() == []


def test_current_relative_project_entry_is_kept(checkout: Checkout) -> None:
    """The relative path of the tracked ``.mcp.json`` is current."""
    checkout.registered(PROJECT, RELATIVE)
    assert "already registered (scope: project)" in checkout.run()
    assert checkout.changes() == []


@pytest.mark.parametrize("scope,flag", [(LOCAL, "local"), (USER, "user")])
def test_stale_entry_prints_repair_commands(
    checkout: Checkout, scope: str, flag: str
) -> None:
    """A stale personal entry is not changed; the repair commands are printed."""
    checkout.registered(scope, "/old/packages/alphaclaw-mcp/build/index.js", FAILED)
    out = checkout.run()
    assert f"stale entry (scope: {flag})" in out
    assert f"claude mcp remove alphaclaw -s {flag}\n" in out
    assert f"claude mcp add --transport stdio -s {flag} alphaclaw -- node " in out
    assert "ALPHACLAW_MCP_PROFILE" in out
    assert checkout.changes() == []


def test_stale_project_entry_says_to_edit_the_file(checkout: Checkout) -> None:
    """A stale shared entry is repaired in ``.mcp.json``, not by a command."""
    checkout.registered(PROJECT, "packages/alphaclaw-mcp/build/index.js", PENDING)
    out = checkout.run()
    assert "stale entry (scope: project)" in out
    assert "Edit .mcp.json" in out
    assert "claude mcp remove" not in out
    assert "claude mcp add" not in out
    assert checkout.changes() == []


@pytest.mark.parametrize(
    "status,message",
    [
        (PENDING, "pending approval"),
        (FAILED, "but not connected"),
        ("- Not checked (folder not trusted; run `claude` here)", "but not connected"),
    ],
)
def test_current_entry_that_is_not_connected_warns(
    checkout: Checkout, status: str, message: str
) -> None:
    """A current entry that Claude has not connected to gets a warning."""
    checkout.registered(PROJECT, RELATIVE, status)
    assert message in checkout.run()
    assert checkout.changes() == []


def test_unreadable_registration_is_left_alone(checkout: Checkout) -> None:
    """An unknown error changes nothing and does not print the secret."""
    checkout.get_fails(f"Error: could not parse the configuration ({SECRET})")
    assert "Could not read the 'alphaclaw' registration" in checkout.run()
    assert checkout.changes() == []
