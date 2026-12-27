"""Direct-launch executable resolution and untracked-process containment tests."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from utils import win_exec


def test_resolve_executable_skips_interpreter_suffixes_for_bare_commands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """A bare command skips .vbs/.js PATHEXT entries and finds a direct executable."""
    vbs = tmp_path / "tool.vbs"
    # The POSIX CI filesystem is case-sensitive; use the configured spelling
    # while emulating Windows lookup, where the spelling is case-insensitive.
    exe = tmp_path / "tool.EXE"
    vbs.touch()
    exe.touch()
    monkeypatch.setattr(win_exec, "_win", lambda: True)
    monkeypatch.setattr(win_exec, "_search_path_entries", lambda allow_unc=False: (str(tmp_path),))
    monkeypatch.setenv("PATHEXT", ".VBS;.JS;.EXE")
    assert Path(win_exec.resolve_executable("tool")).samefile(exe)


def test_windows_path_lookup_skips_an_earlier_extensionless_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """A later directly launchable executable wins over an earlier extensionless namesake."""
    early, late = tmp_path / "early", tmp_path / "late"
    early.mkdir()
    late.mkdir()
    (early / "tool").touch()
    executable = late / "tool.EXE"
    executable.touch()
    monkeypatch.setattr(win_exec, "_win", lambda: True)
    monkeypatch.setattr(
        win_exec, "_search_path_entries", lambda allow_unc=False: (str(early), str(late)),
    )
    monkeypatch.setenv("PATHEXT", ".EXE")

    assert Path(win_exec.resolve_executable("tool")).samefile(executable)


def test_resolve_executable_refuses_explicit_interpreter_script(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """An explicit script-host extension cannot be handed to direct process launch."""
    script = tmp_path / "tool.vbs"
    script.touch()
    script.chmod(0o755)
    monkeypatch.setattr(win_exec, "_win", lambda: True)
    with pytest.raises(win_exec.WinExecError, match="permitted Windows extension"):
        win_exec.resolve_executable(str(script))


def test_windows_pathext_probe_preserves_configured_suffix_spelling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Windows emulation probes PATHEXT filenames in configured case and order."""
    tried: list[str] = []
    monkeypatch.setattr(win_exec, "_win", lambda: True)
    monkeypatch.setattr(win_exec, "_search_path_entries", lambda allow_unc=False: (str(tmp_path),))
    monkeypatch.setenv("PATHEXT", ".EXE;.Cmd;.VBS")
    monkeypatch.setattr(Path, "is_file", lambda self: tried.append(self.name) or False)
    assert win_exec.find_bare_command("tool") is None
    assert tried == ["tool.EXE", "tool.Cmd", "tool"]


@pytest.mark.parametrize("candidate", ("./tool", ".\\tool", "nested/tool"))
def test_resolve_executable_refuses_relative_paths_on_every_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, candidate: str,
) -> None:
    """A relative path never falls through to PATH lookup, including Windows syntax on POSIX."""
    (tmp_path / "tool").touch()
    monkeypatch.chdir(tmp_path)
    with pytest.raises(win_exec.WinExecError, match="absolute"):
        win_exec.resolve_executable(candidate)


def test_untracked_posix_termination_does_not_signal_a_pid_reused_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An untracked child is killed directly without probing or signaling its process group."""
    calls: list[object] = []
    proc = SimpleNamespace(
        pid=123,
        poll=lambda: None,
        kill=lambda: calls.append("kill"),
        wait=lambda timeout: None,
    )
    # raising=False: Windows has neither call, and the function must not reach them.
    monkeypatch.setattr(
        win_exec.os, "getpgid", lambda pid: (_ for _ in ()).throw(AssertionError(pid)), raising=False
    )
    monkeypatch.setattr(
        win_exec.os, "killpg", lambda pgid, sig: (_ for _ in ()).throw(AssertionError(pgid)), raising=False
    )
    assert win_exec._terminate_tree_posix(proc, 0.1) == win_exec.UNKNOWN
    assert calls == ["kill"]


class _SuspendedChild:
    """Stand-in for a suspended Popen whose cleanup calls can be made to fail."""

    pid = 4321
    _handle = 1234

    def __init__(
        self,
        *,
        kill_error: BaseException | None = None,
        wait_error: BaseException | None = None,
        poll_error: BaseException | None = None,
        exited: bool = False,
        ends_on_kill: int = 1,
    ) -> None:
        """Set which calls raise and on which successful ``kill`` the child ends."""
        self.kill_error = kill_error
        self.wait_error = wait_error
        self.poll_error = poll_error
        self.exited = exited
        self.ends_on_kill = ends_on_kill
        self.kills = 0

    def kill(self) -> None:
        """Count the kill, or raise the configured error."""
        if self.kill_error is not None:
            raise self.kill_error
        self.kills += 1
        if self.kills >= self.ends_on_kill:
            self.exited = True

    def wait(self, timeout: float | None = None) -> int:
        """Return once ended, else raise the configured error or time out."""
        if self.wait_error is not None and self.kills < 2:
            raise self.wait_error
        if not self.exited:
            raise win_exec.subprocess.TimeoutExpired("child", timeout)
        return 1

    def poll(self) -> int | None:
        """Exit code once ended, or raise the configured error."""
        if self.poll_error is not None:
            raise self.poll_error
        return 1 if self.exited else None


def _fake_suspended_launch(
    monkeypatch: pytest.MonkeyPatch, child: _SuspendedChild, *, job: int | None, status: int = 0,
) -> list:
    """Replace every OS call of the suspended launch; return the record of resume calls."""
    resumed: list = []
    kernel = SimpleNamespace(AssignProcessToJobObject=lambda j, h: True, CloseHandle=lambda h: True)
    monkeypatch.setattr(win_exec.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    monkeypatch.setattr(win_exec.subprocess, "Popen", lambda *a, **kw: child)
    monkeypatch.setattr(win_exec, "_k32", lambda: kernel)
    monkeypatch.setattr(win_exec, "_create_kill_on_close_job", lambda: job)
    monkeypatch.setattr(win_exec, "_nt_resume_process", lambda handle: resumed.append(handle) or status)
    return resumed


@pytest.mark.parametrize(
    "cleanup_failure",
    [{}, {"kill_error": OSError("access denied"), "exited": True}],
    ids=["killed-and-waited", "kill-raises-but-already-exited"],
)
def test_confirmed_cleanup_keeps_the_plain_launch_error(
    monkeypatch: pytest.MonkeyPatch, cleanup_failure: dict,
) -> None:
    """A child known to have ended leaves no handle and the message unchanged."""
    _fake_suspended_launch(monkeypatch, _SuspendedChild(**cleanup_failure), job=None)
    with pytest.raises(win_exec.LaunchError) as caught:
        win_exec._launch_suspended_in_job(["child"], require_job=True)
    error = caught.value
    assert str(error) == "no job object could hold the process; it was not started"
    assert error.process is None and error.cleanup_error is None and error.cleanup_confirmed


@pytest.mark.parametrize(
    "failing_call, poll_error",
    [("wait_error", None), ("kill_error", None), ("wait_error", OSError("poll failed"))],
    ids=["wait-times-out", "kill-raises", "poll-raises"],
)
def test_unconfirmed_cleanup_hands_the_child_to_the_caller(
    monkeypatch: pytest.MonkeyPatch, failing_call: str, poll_error: OSError | None,
) -> None:
    """A child not known to have ended is reported with its handle and the cleanup error."""
    failure = (
        win_exec.subprocess.TimeoutExpired(["child", "private prompt"], 5)
        if failing_call == "wait_error" else OSError("access denied")
    )
    child = _SuspendedChild(**{failing_call: failure}, poll_error=poll_error, ends_on_kill=2)
    resumed = _fake_suspended_launch(monkeypatch, child, job=None)
    with pytest.raises(win_exec.LaunchError) as caught:
        win_exec._launch_suspended_in_job(["child"], require_job=True)
    error = caught.value
    assert error.process is child and error.cleanup_error is failure
    assert not error.cleanup_confirmed and not resumed
    assert str(error).startswith("no job object could hold the process; it was not started")
    assert f"(pid 4321) could not be confirmed ended ({type(failure).__name__})" in str(error)
    assert "private prompt" not in str(error), "callers log the message; it must not carry the arguments"
    assert isinstance(error.__cause__, win_exec.LaunchError)


def test_failed_resume_with_unconfirmed_cleanup_keeps_the_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without ``require_job`` a failed resume still reports a child that may remain."""
    child = _SuspendedChild(wait_error=OSError("wait failed"), ends_on_kill=2)
    _fake_suspended_launch(monkeypatch, child, job=7, status=-1)
    with pytest.raises(win_exec.LaunchError, match="NTSTATUS 0xFFFFFFFF") as caught:
        win_exec._launch_suspended_in_job(["child"])
    assert caught.value.process is child and not caught.value.cleanup_confirmed


@pytest.mark.parametrize("ends_on_kill", [1, 2], ids=["confirmed", "unconfirmed"])
def test_an_unexpected_failure_is_named_whether_or_not_cleanup_succeeds(
    monkeypatch: pytest.MonkeyPatch, ends_on_kill: int,
) -> None:
    """An OS error during the launch keeps its text and its cause in both outcomes."""
    child = _SuspendedChild(ends_on_kill=ends_on_kill)
    _fake_suspended_launch(monkeypatch, child, job=None)
    failure = OSError("job api exploded")

    def fail() -> None:
        """Stand in for a job API that raises."""
        raise failure

    monkeypatch.setattr(win_exec, "_create_kill_on_close_job", fail)
    with pytest.raises(win_exec.LaunchError) as caught:
        win_exec._launch_suspended_in_job(["child"])
    assert str(caught.value).startswith("could not start process inside a job: job api exploded")
    assert caught.value.__cause__ is failure
    assert caught.value.cleanup_confirmed is (ends_on_kill == 1)


def test_terminate_tree_accepts_the_kept_child(monkeypatch: pytest.MonkeyPatch) -> None:
    """The handle on the error can be passed to ``terminate_tree`` to finish the cleanup."""
    child = _SuspendedChild(ends_on_kill=2)
    _fake_suspended_launch(monkeypatch, child, job=None)
    with pytest.raises(win_exec.LaunchError) as caught:
        win_exec._launch_suspended_in_job(["child"], require_job=True)
    taskkills: list = []
    monkeypatch.setattr(win_exec, "_win", lambda: True)
    monkeypatch.setattr(win_exec, "_taskkill", taskkills.append)
    assert win_exec.terminate_tree(caught.value.process) == "unknown"
    assert taskkills == [["/F", "/T", "/PID", "4321"]] and child.exited
