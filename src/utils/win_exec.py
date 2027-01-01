"""Safe partner-CLI resolution, launch argv checks and process-tree termination.

Standalone (stdlib only, no repo-internal imports) so orama-system and
Perpetua-Tools can carry a byte-identical copy; ``scripts/review/
verify_model_endpoint_policy_parity.py`` enforces that.

Public API:
  * ``resolve_executable``  - name or path -> ABSOLUTE executable path, never cwd.
  * ``find_bare_command``   - PATH-only lookup (explicit entries, no cwd).
  * ``safe_argv``           - argv for a resolved path; refuses cmd.exe metacharacters
                              in arguments when the target is a ``.cmd``/``.bat`` shim.
  * ``popen_tree_kwargs``   - Popen kwargs that give a child its own group/session.
  * ``launch_tree``         - Popen that, on Windows, assigns the child to a kill-on-close
                              Job Object before its first instruction runs (POSIX: own
                              session), giving authoritative membership.
  * ``terminate_tree``      - kill a launched process and everything in its job/group and
                              report ``contained`` | ``escaped:<n>`` | ``unknown``;
                              ``unknown`` for a process not started through ``launch_tree``.
  * ``exited``              - has the process exited? On POSIX the root is not reaped, so
                              its group id stays reserved until ``terminate_tree`` runs.
  * ``run_tree``            - launch, capture output and tree-kill with every wait bounded.
  * ``system32_tool``       - absolute path of a Windows System32 tool; never a guessed drive.

Containment is job-scoped: it covers descendants created by ordinary process
creation inside the job, not processes started through out-of-job launchers
(WMI, DCOM, Task Scheduler, services). Call sites append
``CONTAINMENT_SCOPE_NOTE`` to what they report. The job handle is closed when
the Popen is garbage collected; because the job is KILL_ON_JOB_CLOSE that kills
any surviving member, which is the intended bounded lifetime.
"""
from __future__ import annotations

import errno
import ntpath
import os
import posixpath
import shutil
import signal
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path
from typing import NamedTuple, Optional, Sequence

CONTAINED = "contained"
UNKNOWN = "unknown"
# Appended by call sites to every containment report: the status is job-scoped.
CONTAINMENT_SCOPE_NOTE = "(job-scoped containment; out-of-job launchers not covered)"

# Characters cmd.exe interprets inside a command line, plus line breaks and NUL.
CMD_METACHARACTERS = frozenset('%!^&|<>"\n\r\x00')
_CMD_SUFFIXES = frozenset({".cmd", ".bat"})
# Windows PATHEXT can include interpreter-hosted file types such as .vbs and
# .js.  ``Popen(..., shell=False)`` cannot safely launch those by pathname;
# accept only suffixes CreateProcess can start directly in this API.
_WINDOWS_DIRECT_EXECUTABLE_SUFFIXES = frozenset({".com", ".exe", ".cmd", ".bat"})


def _win() -> bool:
    """True on Windows (evaluated per call so tests can patch ``sys.platform``)."""
    return sys.platform == "win32"


def _pathmod():
    """Return the path module matching the effective platform (ntpath for Windows, posixpath otherwise)."""
    return ntpath if _win() else posixpath


class WinExecError(ValueError):
    """Typed failure for resolution or launch-safety refusals."""


class LaunchError(WinExecError):
    """A process could not be started safely.

    ``process`` is None when no child is left behind. When it is set, the
    half-started child could not be confirmed ended: it never ran an instruction
    as far as we know, and the caller owns the handle and can pass it to
    ``terminate_tree``. ``cleanup_error`` is why the end could not be confirmed.
    """

    def __init__(
        self,
        message: str = "",
        *,
        process: subprocess.Popen | None = None,
        cleanup_error: BaseException | None = None,
    ) -> None:
        """Store the message and, for an unconfirmed cleanup, the child and the error."""
        super().__init__(message)
        self.process = process
        self.cleanup_error = cleanup_error

    @property
    def cleanup_confirmed(self) -> bool:
        """True when no half-started child is left for the caller to deal with."""
        return self.process is None


class CmdArgumentRefused(WinExecError):
    """An argument contains characters that cmd.exe would interpret."""


def escaped_count(status: str) -> int:
    """Return N for an ``escaped:<N>`` containment status, else 0."""
    if status.startswith("escaped:"):
        try:
            return int(status.split(":", 1)[1])
        except ValueError:
            return 0
    return 0


def _isabs(path: str) -> bool:
    """True for an absolute path in the effective flavour.

    Newer ``ntpath.isabs`` rejects a drive-less rooted path, but a POSIX host
    emulating Windows still receives real ``/x/y`` paths, so those stay absolute.
    """
    return _pathmod().isabs(path) or (os.name != "nt" and posixpath.isabs(path))


def _is_bare_command(candidate: str) -> bool:
    """True when ``candidate`` names a command to look up, not a pathname.

    Treat both separator spellings as a path on every host. This keeps a
    Windows-style relative path from becoming a POSIX bare-command lookup when
    tests or configuration are evaluated off Windows.
    """
    if "\\" in candidate:
        return False
    if _win():
        if "/" in candidate:
            return False
        return not bool(_pathmod().splitdrive(candidate)[0])
    return "/" not in candidate


def _search_path() -> str:
    """The PATH string used for lookup, entries unquoted; unset PATH falls back to ``os.defpath``."""
    p = _pathmod()
    default_path = p.defpath if hasattr(p, "defpath") else os.defpath
    raw = os.environ.get("PATH", default_path)
    return p.pathsep.join(entry.strip().strip('"') for entry in raw.split(p.pathsep))


def _is_unc(entry: str) -> bool:
    """True for a UNC/network path (two leading separators plus host), not a local device-prefix path."""
    if not _win():
        return False
    norm = entry.replace("/", "\\")
    if not norm.startswith("\\\\"):
        return False
    if norm.startswith("\\\\?\\") or norm.startswith("\\\\.\\"):
        return norm[4:7].upper() == "UNC"
    return True


def _search_path_entries(allow_unc: bool = False) -> tuple[str, ...]:
    """Return the absolute PATH directories usable for lookup.

    Empty, relative (dot, dot-dot, bare names) and, unless ``allow_unc``, UNC
    entries are dropped so lookup can never land in the working directory or on
    a network share. On Windows a drive-less rooted entry is dropped too.
    """
    p = _pathmod()
    kept = []
    for entry in _search_path().split(p.pathsep):
        if not entry or not _isabs(entry):
            continue
        if _win():
            if _is_unc(entry):
                if not allow_unc:
                    continue
            elif not p.splitdrive(entry)[0] and not (os.name != "nt" and posixpath.isabs(entry)):
                continue
        kept.append(entry)
    return tuple(kept)


def _windows_pathext() -> tuple[str, ...]:
    """Return PATHEXT suffixes as configured, in order, without empty entries."""
    return tuple(
        e.strip() for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e.strip()
    )


def _windows_executable_extensions() -> tuple[str, ...]:
    """Return configured direct-launch suffixes, preserving their spelling and order.

    Membership is compared case-insensitively, but candidate names retain the
    configured spelling so a POSIX host emulating Windows can probe fixtures
    without relying on filesystem case-folding.
    """
    p = _pathmod()
    return tuple(
        e
        for e in _windows_pathext()
        if p.normcase(e) in _WINDOWS_DIRECT_EXECUTABLE_SUFFIXES
    )


def find_bare_command(command: str, allow_unc: bool = False) -> Optional[str]:
    """Find ``command`` only through absolute PATH directories (UNC only if ``allow_unc``).

    ``shutil.which`` can consult the working directory on Windows before a
    supplied PATH; joining each approved directory ourselves keeps a planted
    local binary from shadowing the installed one.
    """
    p = _pathmod()
    pathext = _windows_executable_extensions() if _win() else ()
    win_exts = frozenset(p.normcase(ext) for ext in pathext)
    for directory in _search_path_entries(allow_unc):
        base = Path(directory) / command
        candidates: tuple[Path, ...] = (base,)
        if _win():
            candidates = (base, *(
                base.with_name(f"{base.name}{ext}") for ext in pathext
            ))
            _, cur_ext = p.splitext(command)
            if p.normcase(cur_ext) not in win_exts:
                candidates = (*candidates[1:], base)
        for candidate in candidates:
            if not candidate.is_file() or not (_win() or os.access(candidate, os.X_OK)):
                continue
            if _win() and p.normcase(p.splitext(candidate.name)[1]) not in win_exts:
                continue  # Not directly launchable; a later PATH entry may have an executable.
            if not allow_unc and _unc_target(str(candidate)):
                continue  # a local PATH entry that links to a network share
            return str(candidate)
    return None


def resolve_executable(candidate: str, allow_unc: bool = False) -> str:
    """Resolve ``candidate`` (bare name or path) to an absolute executable path.

    Bare names are looked up on PATH only, never the current directory. Paths
    are expanded (``~``) and must then be absolute (a relative path would reach
    the working directory and raises ``WinExecError``). UNC PATH entries are
    ignored unless ``allow_unc``. On Windows the result must carry a
    direct-launch extension (``.com``, ``.exe``, ``.cmd`` or ``.bat``), so
    interpreter-hosted entries such as ``.ps1``, ``.vbs`` and ``.js`` are
    refused. There is no fallback to the bare name; failure raises
    ``WinExecError``.
    """
    if not isinstance(candidate, str) or not candidate.strip() or "\x00" in candidate:
        raise WinExecError("invalid executable name")
    candidate = os.path.expanduser(candidate)
    p = _pathmod()
    if _is_bare_command(candidate):
        found = find_bare_command(candidate, allow_unc)
    elif not _isabs(candidate):
        raise WinExecError("executable path must be absolute")
    elif _win() and _is_unc(candidate) and not allow_unc:
        raise WinExecError("UNC executable paths are refused")
    elif _win() and not p.splitdrive(candidate)[0] and not (os.name != "nt" and posixpath.isabs(candidate)):
        raise WinExecError("executable path must be absolute")
    else:
        found = shutil.which(candidate)
    if found is None or not Path(found).is_file():
        raise WinExecError("executable is unavailable or not executable")
    if not allow_unc and _unc_target(found):
        raise WinExecError("executable resolves to a UNC path; UNC targets are refused")
    if _win():
        _, ext = p.splitext(found)
        if p.normcase(ext) not in {
            p.normcase(allowed) for allowed in _windows_executable_extensions()
        }:
            raise WinExecError("executable has no permitted Windows extension")
    # ``found`` is a real host-filesystem path: normalise it with the host module so
    # a Windows-emulating run on POSIX never rewrites /tmp/x into \tmp\x.
    return os.path.abspath(found)


def _unc_target(path: str) -> bool:
    """True on Windows when ``path`` resolves (through any link) to a UNC location.

    An unresolvable path counts as UNC, so a lookup that cannot prove a local
    target refuses it rather than trusting the unresolved spelling.
    """
    if not _win():
        return False
    try:
        return _is_unc(os.path.realpath(path))
    except (OSError, ValueError):
        return True


def _is_cmd_shim(path: str) -> bool:
    """True when ``path`` is a ``.cmd``/``.bat`` file that cmd.exe would interpret.

    Host independent on purpose: a shim is refused with the same Windows name rules
    (case-insensitive, NTFS stream suffix, trailing dots and spaces) on every platform.
    """
    name = ntpath.split(path.replace("/", "\\"))[1]
    name = name.split(":", 1)[0].rstrip(" .")
    return ntpath.normcase(ntpath.splitext(name)[1]) in _CMD_SUFFIXES


def safe_argv(executable: str, args: Sequence[str] = ()) -> list[str]:
    """Return ``[executable, *args]`` or refuse arguments cmd.exe would reinterpret.

    ``.exe`` targets keep exact argv round-trip. For ``.cmd``/``.bat`` targets any
    argument (or the path itself) containing ``% ! ^ & | < > "`` or any
    control character (NUL through 0x1f) raises ``CmdArgumentRefused`` rather than risk injection.
    """
    argv = [str(executable), *(str(a) for a in args)]
    if _is_cmd_shim(argv[0]):
        for item in argv:
            bad = sorted(c for c in set(item) if c in CMD_METACHARACTERS or ord(c) < 0x20)
            if bad:
                names = " ".join(repr(c) for c in bad)
                raise CmdArgumentRefused(
                    f"refusing to pass cmd metacharacter(s) {names} through a .cmd/.bat shim; "
                    "use an .exe target or pass the data via stdin or a file"
                )
    return argv




def popen_tree_kwargs() -> dict:
    """Popen kwargs giving the child its own process group/session (no job; see ``launch_tree``)."""
    if _win():
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}  # type: ignore[attr-defined]
    return {"start_new_session": True}


# --------------------------------------------------------------------------- Windows job objects

_JOB_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_EXTENDED_LIMIT_CLASS = 9
_JOB_BASIC_PROCESS_ID_LIST_CLASS = 3
_CREATE_SUSPENDED = 0x00000004


def _k32():
    """kernel32 with explicit 64-bit-safe prototypes for the job-object calls."""
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.SetInformationJobObject.restype = wintypes.BOOL
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.AssignProcessToJobObject.restype = wintypes.BOOL
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.TerminateJobObject.restype = wintypes.BOOL
    k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.QueryInformationJobObject.restype = wintypes.BOOL
    k.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
    ]
    k.CloseHandle.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def _create_kill_on_close_job() -> Optional[int]:
    """Create an unnamed Job Object with KILL_ON_JOB_CLOSE; return its handle or ``None``."""
    import ctypes
    from ctypes import wintypes

    class _Basic(ctypes.Structure):
        """ctypes layout of JOBOBJECT_BASIC_LIMIT_INFORMATION."""
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _Io(ctypes.Structure):
        """ctypes layout of IO_COUNTERS."""
        _fields_ = [(n, ctypes.c_uint64) for n in (
            "ReadOps", "WriteOps", "OtherOps", "ReadBytes", "WriteBytes", "OtherBytes")]

    class _Extended(ctypes.Structure):
        """ctypes layout of JOBOBJECT_EXTENDED_LIMIT_INFORMATION."""
        _fields_ = [
            ("Basic", _Basic), ("Io", _Io), ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    k = _k32()
    job = k.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _Extended()
    info.Basic.LimitFlags = _JOB_LIMIT_KILL_ON_JOB_CLOSE
    if not k.SetInformationJobObject(job, _JOB_EXTENDED_LIMIT_CLASS, ctypes.byref(info), ctypes.sizeof(info)):
        k.CloseHandle(job)
        return None
    return int(job)


def _job_process_count(job: int) -> Optional[int]:
    """Number of processes still assigned to ``job`` (authoritative), or ``None`` on query failure."""
    import ctypes
    from ctypes import wintypes

    class _IdList(ctypes.Structure):
        """ctypes layout of JOBOBJECT_BASIC_PROCESS_ID_LIST with room for 16 ids."""
        _fields_ = [
            ("Assigned", wintypes.DWORD), ("InList", wintypes.DWORD),
            ("Ids", ctypes.c_size_t * 16),
        ]

    buf = _IdList()
    # ERROR_MORE_DATA (more than 16 members) still fills ``Assigned`` with the true count.
    ok = _k32().QueryInformationJobObject(
        job, _JOB_BASIC_PROCESS_ID_LIST_CLASS, ctypes.byref(buf), ctypes.sizeof(buf), None)
    if not ok and ctypes.get_last_error() != 234:
        return None
    return int(buf.Assigned)


def _job_terminate_and_count(job: int, grace: float) -> Optional[int]:
    """TerminateJobObject, wait up to ``grace`` s for the member list to empty; return survivors or ``None``."""
    _k32().TerminateJobObject(job, 1)
    deadline = time.monotonic() + max(grace, 0.5)
    while True:
        count = _job_process_count(job)
        if count is None or count == 0 or time.monotonic() >= deadline:
            return count
        time.sleep(0.05)


def _close_job_handle(job: int) -> None:
    """Close a job handle. KILL_ON_JOB_CLOSE means this also kills any surviving member (intended)."""
    try:
        _k32().CloseHandle(job)
    except Exception:  # noqa: BLE001 - finalizers must never raise
        pass


def _nt_resume_process(handle) -> int:
    """Call ntdll NtResumeProcess on a process handle; return the NTSTATUS (0 is success)."""
    import ctypes
    from ctypes import wintypes

    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    ntdll.NtResumeProcess.restype = ctypes.c_long
    return int(ntdll.NtResumeProcess(handle))


def _end_suspended_child(proc: subprocess.Popen) -> Exception | None:
    """Kill ``proc``; return None once it is known to have ended, else the error."""
    try:
        proc.kill()
        proc.wait(timeout=5)
    except Exception as exc:  # noqa: BLE001 - reported to the caller, not swallowed
        try:
            if proc.poll() is not None:
                return None
        except Exception:  # noqa: BLE001 - an unreadable state is not a confirmation
            pass
        return exc
    return None


def _launch_suspended_in_job(argv: Sequence[str], require_job: bool = False, **kwargs) -> "subprocess.Popen":
    """Windows: start ``argv`` suspended, assign it to a new kill-on-close job, then resume it.

    The child therefore runs its first instruction already inside the job, so
    every descendant started from it (including re-parented ones) is a job
    member. If only the job is unavailable (create or assign fails) the child
    is still resumed and runs without membership, so ``terminate_tree`` reports
    ``unknown``; with ``require_job`` that is a failure too. Any other failure
    after the suspended start (an exception or a non-zero NTSTATUS from the
    resume) kills the child and raises ``LaunchError``. If the child cannot be
    confirmed ended, that error carries it as ``process`` (with
    ``cleanup_error``) for the caller to deal with. The job handle is closed by a
    finalizer when the Popen is collected (see ``launch_tree``).
    """
    from ctypes import wintypes

    flags = int(kwargs.pop("creationflags", 0)) | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    proc = subprocess.Popen(list(argv), creationflags=flags | _CREATE_SUSPENDED, **kwargs)
    job: Optional[int] = None
    try:
        k = _k32()
        handle = wintypes.HANDLE(int(proc._handle))  # type: ignore[attr-defined]
        job = _create_kill_on_close_job()
        if job is not None and not k.AssignProcessToJobObject(job, handle):
            _close_job_handle(job)
            job = None
        if job is None and require_job:
            raise LaunchError("no job object could hold the process; it was not started")
        status = _nt_resume_process(handle)
        if status != 0:
            raise LaunchError("NtResumeProcess failed with NTSTATUS 0x%08X" % (status & 0xFFFFFFFF))
    except BaseException as exc:
        if job is not None:
            _close_job_handle(job)
        cleanup_error = _end_suspended_child(proc)
        message = (str(exc) if isinstance(exc, LaunchError)
                   else "could not start process inside a job: %s" % (exc,))
        if cleanup_error is not None:
            raise LaunchError(
                f"{message}; the child process (pid {proc.pid}) "
                f"could not be confirmed ended ({type(cleanup_error).__name__})",
                process=proc, cleanup_error=cleanup_error,
            ) from exc
        if isinstance(exc, LaunchError):
            raise
        raise LaunchError(message) from exc
    proc._win_exec_job = job  # type: ignore[attr-defined]
    if job is not None:
        proc._win_exec_close = weakref.finalize(proc, _close_job_handle, job)  # type: ignore[attr-defined]
    return proc


def launch_tree(argv: Sequence[str], *, require_job: bool = False, **kwargs) -> "subprocess.Popen":
    """``subprocess.Popen`` whose whole tree ``terminate_tree`` can contain authoritatively.

    Windows: suspended start, Job Object (KILL_ON_JOB_CLOSE) assignment, then
    NtResumeProcess, so no descendant can predate the job. Without a job the
    child runs uncontained, unless ``require_job``: then it is killed before its
    first instruction and ``LaunchError`` is raised; if its end cannot be
    confirmed, the error's ``process`` holds it. POSIX: new session (the child
    leads its own process group). Other Popen kwargs pass through.
    """
    if _win():
        return _launch_suspended_in_job(argv, require_job, **kwargs)
    kwargs.setdefault("start_new_session", True)
    proc = subprocess.Popen(list(argv), **kwargs)
    if kwargs.get("start_new_session"):
        proc._win_exec_group = proc.pid  # type: ignore[attr-defined]
    return proc


# --------------------------------------------------------------------------- tree kill

def _system_directory_from_api() -> str:
    """The System32 directory reported by GetSystemDirectoryW, or "" when unavailable."""
    if os.name != "nt":
        return ""
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        length = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
    except (AttributeError, OSError):
        return ""
    return buf.value if 0 < length < len(buf) else ""


def system32_tool(name: str) -> str:
    """Absolute path of a Windows System32 tool such as ``taskkill.exe``.

    The directory comes from GetSystemDirectoryW, else ``%SystemRoot%``. No drive
    is ever guessed: with neither source this raises OSError, so callers report
    that the tool cannot be launched instead of running a binary from an assumed
    location.
    """
    directory = _system_directory_from_api()
    if not directory:
        root = os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT") or ""
        directory = ntpath.join(root, "System32") if root else ""
    if not directory or not ntpath.isabs(directory):
        raise OSError("System32 directory unavailable: GetSystemDirectoryW failed and SystemRoot is unset")
    return ntpath.join(directory, name)


def _taskkill(args: list[str]) -> None:
    """Run System32 ``taskkill.exe`` (absolute path) quietly; ignore launch failures."""
    try:
        subprocess.run([system32_tool("taskkill.exe"), *args], capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _terminate_tree_windows(proc: "subprocess.Popen", grace: float) -> str:
    """Windows tree kill with authoritative job membership, honest ``unknown`` without it.

    Launched via ``launch_tree``: TerminateJobObject, then report from the job's
    own process list (empty -> contained). A root that already exited is still
    contained by its job. Otherwise (no job): kill the root, still held open
    through its Popen handle so its PID cannot be reused, and report ``unknown``;
    no snapshot of parent links is ever trusted and no after-the-fact PID kill is issued.
    """
    job = getattr(proc, "_win_exec_job", None)
    if isinstance(job, int) and job:
        count = _job_terminate_and_count(job, grace)
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
        closer = getattr(proc, "_win_exec_close", None)
        if closer is not None:
            closer()  # idempotent finalizer: closes the handle exactly once
        else:
            _close_job_handle(job)
        proc._win_exec_job = None  # type: ignore[attr-defined]
        proc._win_exec_result = (  # type: ignore[attr-defined]
            UNKNOWN if count is None else CONTAINED if count == 0 else f"escaped:{count}")
        return proc._win_exec_result  # type: ignore[attr-defined]
    cached = getattr(proc, "_win_exec_result", None)
    if isinstance(cached, str) and cached:
        return cached
    if proc.poll() is None:
        _taskkill(["/F", "/T", "/PID", str(proc.pid)])  # root alive: handle held, PID is ours
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            return "escaped:1"
    return UNKNOWN


def _terminate_tree_posix(proc: "subprocess.Popen", grace: float) -> str:
    """POSIX tree kill via the child's own process group; verified by probing the group."""
    cached = getattr(proc, "_win_exec_result", None)
    if isinstance(cached, str) and cached:
        return cached
    pid = proc.pid
    sigkill = getattr(signal, "SIGKILL", 9)
    sigterm = getattr(signal, "SIGTERM", 15)
    if getattr(proc, "_win_exec_group", None) != pid:
        # Not started through launch_tree: membership is not authoritative.
        # A recycled PID could name an unrelated process group, so clean up
        # only the direct child and report unknown.
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            return "escaped:1"
        return UNKNOWN
    # WNOWAIT keeps the leader's PID reserved until all group signals finish.
    # Popen's wait lock also serializes its poll/wait against each group signal.
    # Callers must not independently reap this child with os.waitpid/waitid.
    wait_lock = getattr(proc, "_waitpid_lock", None)

    def owns_leader() -> str:
        """Classify ownership without consuming the leader's exit status."""
        if proc.returncode is not None or not all(
            hasattr(os, name) for name in ("waitid", "P_PID", "WEXITED", "WNOWAIT", "WNOHANG")
        ):
            return "lost"
        try:
            os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
            return "owned"
        except OSError as exc:
            return "unsupported" if exc.errno in (errno.ENOSYS, errno.EINVAL) else "lost"

    def cleanup_direct_child() -> str:
        """Bound direct-child cleanup without asserting tree containment."""
        # Without a stable group identity, only Popen's direct-child signal is
        # available; use Popen's own child-status handling for that signal.
        try:
            if proc.poll() is None:
                proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass
        return UNKNOWN

    if wait_lock is None or not all(
        hasattr(os, name) for name in ("waitid", "P_PID", "WEXITED", "WNOWAIT", "WNOHANG")
    ):
        return cleanup_direct_child()

    identity_lost = False
    unsupported = False
    for sig in (sigterm, sigkill):
        with wait_lock:
            ownership = owns_leader()
            if ownership != "owned":
                unsupported = ownership == "unsupported"
                identity_lost = True
                break
            try:
                os.killpg(pid, sig)
            except (ProcessLookupError, PermissionError):
                break
        deadline = time.monotonic() + (max(0.0, grace) if sig == sigterm else 1.0)
        continue_escalation = False
        while time.monotonic() < deadline:
            try:
                os.killpg(pid, 0)
            except ProcessLookupError:
                break
            except PermissionError:
                # Membership is inconclusive, so revalidate before escalation.
                continue_escalation = True
                break
            time.sleep(0.05)
        else:
            continue
        if continue_escalation:
            continue
        break

    if unsupported:
        return cleanup_direct_child()
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        return UNKNOWN
    if identity_lost:
        return UNKNOWN

    # A read-only probe after reaping can prove absence, never authorize another
    # signal. Darwin can return EPERM while a zombie remains in the group.
    deadline = time.monotonic() + 1.0
    while True:
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            proc._win_exec_result = CONTAINED  # type: ignore[attr-defined]
            return CONTAINED
        except PermissionError:
            pass
        if time.monotonic() >= deadline:
            return UNKNOWN
        time.sleep(0.05)


def terminate_tree(proc: "subprocess.Popen", grace: float = 5.0) -> str:
    """Kill ``proc`` and everything in its job/group and return the containment result.

    Containment is job-scoped (CONTAINMENT_SCOPE_NOTE): ``contained`` means the
    job has no members left. It is NOT a guarantee against launchers outside the
    job - a process created through WMI (Win32_Process Create), DCOM, the Task
    Scheduler or a service is parented outside the job and survives while the
    status still reads ``contained``. Report the note with the status.

    ``contained`` only when the job (Windows) or process group (POSIX) is empty
    afterwards; ``escaped:<n>`` with ``n`` survivors; ``unknown`` when
    membership is not authoritative (Windows or POSIX: not started via
    ``launch_tree``) or the check failed. Never raises for an already-dead child.
    """
    if _win():
        return _terminate_tree_windows(proc, grace)
    return _terminate_tree_posix(proc, grace)


# --------------------------------------------------------------------------- bounded run

class TreeRun(NamedTuple):
    """Outcome of ``run_tree``; ``returncode`` is None when the run timed out."""

    returncode: Optional[int]
    stdout: str
    stderr: str
    timed_out: bool
    containment: str


def exited(proc: "subprocess.Popen") -> bool:
    """True once ``proc`` has exited; on POSIX the root is left unreaped.

    Reaping the root frees its PID and with it the process-group id that
    ``terminate_tree`` signals, so the group id could be recycled before cleanup.
    ``os.waitid(..., WNOWAIT)`` observes the exit and leaves the zombie in place
    until ``terminate_tree`` (or ``wait``) reaps it. If WNOWAIT is unavailable,
    ``poll()`` may reap it and later POSIX containment remains unknown. Windows
    keeps the process handle open, so ``poll()`` is safe there.
    """
    if proc.returncode is not None:
        return True
    if _win() or not all(
        hasattr(os, name) for name in ("waitid", "P_PID", "WEXITED", "WNOWAIT", "WNOHANG")
    ):
        return proc.poll() is not None
    try:
        state = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
    except ChildProcessError:
        return proc.poll() is not None
    except OSError as exc:
        if exc.errno in (errno.ENOSYS, errno.EINVAL):
            return proc.poll() is not None
        raise
    return state is not None


def _read_all(stream, sink: list) -> None:
    """Reader-thread body: append everything ``stream`` yields until EOF."""
    try:
        sink.append(stream.read())
    except (OSError, ValueError):
        pass


def run_tree(argv: Sequence[str], timeout: float, grace: float = 5.0, **kwargs) -> TreeRun:
    """Run ``argv`` through ``launch_tree``, capture its output and always clean up its tree.

    Every wait is bounded. Reader threads drain stdout and stderr; ``exited``
    observes the exit (the POSIX root stays unreaped, so its group id stays
    reserved); the tree is then terminated whether the root finished or timed
    out; readers get at most ``grace`` seconds after that, and a pipe still held
    by an escaped descendant is left to its daemon reader instead of blocking the
    caller. ``LaunchError`` and ``OSError`` from the launch propagate so the
    caller decides how to report them. stdin defaults to DEVNULL, text to True.
    """
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    kwargs.setdefault("text", True)
    kwargs["stdout"] = subprocess.PIPE
    kwargs["stderr"] = subprocess.PIPE
    proc = launch_tree(argv, **kwargs)
    out: list = []
    err: list = []
    readers = [
        (threading.Thread(target=_read_all, args=(proc.stdout, out), daemon=True), proc.stdout),
        (threading.Thread(target=_read_all, args=(proc.stderr, err), daemon=True), proc.stderr),
    ]
    for reader, _ in readers:
        reader.start()
    deadline = time.monotonic() + max(0.0, timeout)
    while not exited(proc) and time.monotonic() < deadline:
        time.sleep(0.05)
    timed_out = not exited(proc)
    containment = terminate_tree(proc, grace)
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        pass
    for reader, stream in readers:
        reader.join(timeout=grace)
        if not reader.is_alive():
            try:
                stream.close()
            except (OSError, ValueError):
                pass
    empty = "" if kwargs.get("text") or kwargs.get("universal_newlines") or kwargs.get("encoding") else b""
    return TreeRun(None if timed_out else proc.returncode, empty.join(out), empty.join(err),
                   timed_out, containment)
