"""orchestrator/alphaclaw_tls_proxy.py -- cross-platform permission tests.

Companion plan: docs/next/2026-07-24-plan-windows-acl-alphaclaw-tls-proxy.md.

Windows ACL logic (_secure_path_win32) is tested here with a mocked
win32security so it runs on any CI runner, plus one test against real ACLs
that runs only where pywin32 is importable. See the module docstring of
alphaclaw_tls_proxy for what has and has not been verified on Windows.
"""
from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from orchestrator import alphaclaw_tls_proxy as tls_proxy


@pytest.fixture
def trusted_icacls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Provide an absolute system-tool path without executing a Windows binary."""
    executable = tmp_path / "System32" / "icacls.exe"
    executable.parent.mkdir()
    executable.touch()
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    return executable


@pytest.fixture
def mock_win32() -> Iterator[tuple[MagicMock, MagicMock]]:
    """Provide a mock win32security/win32api/ntsecuritycon module set for
    testing Windows ACL logic on non-Windows platforms."""
    mock_con = MagicMock()
    mock_con.FILE_ALL_ACCESS = 0x1F01FF
    mock_con.FILE_DELETE_CHILD = 0x0040
    mock_con.OBJECT_INHERIT_ACE = 0x1
    mock_con.CONTAINER_INHERIT_ACE = 0x2

    mock_win32 = MagicMock()
    mock_win32.ACL_REVISION = 2
    mock_win32.DACL_SECURITY_INFORMATION = 0x4
    mock_win32.SE_FILE_OBJECT = 1
    mock_win32.LookupAccountName = MagicMock(
        side_effect=lambda _, name: (f"SID-{name}", "DOMAIN", 1)
    )
    mock_win32.ConvertStringSidToSid = MagicMock(return_value="SID-Administrators")
    mock_win32.SetNamedSecurityInfo = MagicMock()

    mock_acl = MagicMock()
    mock_win32.ACL = MagicMock(return_value=mock_acl)

    mock_win32api = MagicMock(GetUserName=MagicMock(return_value="testuser"))

    with patch.object(tls_proxy, "win32security", mock_win32, create=True), \
         patch.object(tls_proxy, "win32api", mock_win32api, create=True), \
         patch.object(tls_proxy, "con", mock_con, create=True):
        yield mock_win32, mock_acl


def test_secure_path_win32_creates_allow_only_dacl(mock_win32: tuple[MagicMock, MagicMock]) -> None:
    """Windows ACL path grants owner + Administrators only. An explicit
    DENY for Everyone must not be used -- the owner is in Everyone and
    deny ACEs take precedence over allow ACEs, which would lock the
    process out of its own cert/key files."""
    mock_sec, mock_acl = mock_win32
    test_path = Path("C:/test/key.pem")

    tls_proxy._secure_path_win32(test_path, is_directory=False)

    mock_acl.AddAccessDeniedAce.assert_not_called()
    assert mock_acl.AddAccessAllowedAce.call_count == 2
    mock_sec.ConvertStringSidToSid.assert_called_once_with("S-1-5-32-544")
    mock_sec.SetNamedSecurityInfo.assert_called_once()


def test_secure_path_win32_directory_includes_delete_child(mock_win32: tuple[MagicMock, MagicMock]) -> None:
    """Directories get FILE_DELETE_CHILD folded into the access mask so
    the owner can still manage files created inside the restricted dir."""
    mock_sec, mock_acl = mock_win32
    test_path = Path("C:/test/certdir")

    tls_proxy._secure_path_win32(test_path, is_directory=True)

    # AddAccessAllowedAceEx(revision, ace_flags, access_mask, sid): every directory
    # ACE must be object+container inheritable, or existing children lose all access.
    mock_acl.AddAccessAllowedAce.assert_not_called()
    assert mock_acl.AddAccessAllowedAceEx.call_count == 2
    for call in mock_acl.AddAccessAllowedAceEx.call_args_list:
        _, ace_flags, access_mask, _ = call.args
        assert ace_flags == 0x1 | 0x2, "directory ACE is not inheritable"
        assert access_mask & 0x0040, "FILE_DELETE_CHILD bit missing for directory ACE"


def _dacl_sids(path: Path) -> set[str]:
    """SIDs named by the path's real DACL."""
    sec = tls_proxy.win32security
    dacl = sec.GetNamedSecurityInfo(
        str(path), sec.SE_FILE_OBJECT, sec.DACL_SECURITY_INFORMATION
    ).GetSecurityDescriptorDacl()
    return {sec.ConvertSidToStringSid(dacl.GetAce(i)[-1]) for i in range(dacl.GetAceCount())}


@pytest.mark.skipif(not tls_proxy._WIN32_AVAILABLE, reason="needs real Windows ACLs via pywin32")
@pytest.mark.parametrize("locked_by_old_code", [False, True])
def test_secure_path_win32_keeps_existing_children_usable(
    tmp_path: Path, locked_by_old_code: bool,
) -> None:
    """Securing a directory leaves old and new children readable by owner + Administrators only.

    ``locked_by_old_code`` first applies the former non-inheritable directory DACL, which
    left existing children with an empty DACL; securing again must restore them.
    """
    sec, con = tls_proxy.win32security, tls_proxy.con
    owner = sec.ConvertSidToStringSid(
        sec.LookupAccountName("", tls_proxy.win32api.GetUserName())[0]
    )
    allowed = {owner, "S-1-5-32-544"}
    root = tmp_path / "state"
    (root / "jobs" / "one").mkdir(parents=True)
    children = [root / "jobs.jsonl", root / "jobs" / "one" / "result.json"]
    for child in children:
        child.write_text("before", encoding="utf-8")

    if locked_by_old_code:
        dacl = sec.ACL()
        for sid in allowed:
            dacl.AddAccessAllowedAce(
                sec.ACL_REVISION, con.FILE_ALL_ACCESS, sec.ConvertStringSidToSid(sid)
            )
        sec.SetNamedSecurityInfo(
            str(root), sec.SE_FILE_OBJECT,
            sec.DACL_SECURITY_INFORMATION | sec.PROTECTED_DACL_SECURITY_INFORMATION,
            None, None, dacl, None,
        )
        with pytest.raises(PermissionError):
            children[0].read_text(encoding="utf-8")

    tls_proxy._secure_path(root, is_directory=True)

    for child in children:
        assert child.read_text(encoding="utf-8") == "before"
    (root / "jobs" / "two").mkdir()
    new_file = root / "jobs" / "two" / "result.json"
    new_file.write_text("after", encoding="utf-8")
    for path in (root, root / "jobs", root / "jobs" / "two", *children, new_file):
        assert _dacl_sids(path) == allowed, path


def test_secure_path_dispatches_to_win32_when_available(mock_win32: tuple[MagicMock, MagicMock]) -> None:
    """_secure_path() calls the win32 path when on Windows with pywin32
    available, not the icacls fallback."""
    with patch.object(tls_proxy, "_IS_WINDOWS", True), \
         patch.object(tls_proxy, "_WIN32_AVAILABLE", True), \
         patch.object(tls_proxy, "_secure_path_win32") as mock_win32_fn, \
         patch.object(tls_proxy, "_secure_path_icacls") as mock_icacls_fn:
        tls_proxy._secure_path(Path("C:/test/key.pem"), is_directory=False)

    mock_win32_fn.assert_called_once()
    mock_icacls_fn.assert_not_called()


def test_secure_path_falls_back_to_icacls_when_pywin32_unavailable() -> None:
    """_secure_path() falls back to the icacls subprocess path when
    pywin32 failed to import, rather than raising or silently no-op'ing."""
    with patch.object(tls_proxy, "_IS_WINDOWS", True), \
         patch.object(tls_proxy, "_WIN32_AVAILABLE", False), \
         patch.object(tls_proxy, "_secure_path_win32") as mock_win32_fn, \
         patch.object(tls_proxy, "_secure_path_icacls") as mock_icacls_fn:
        tls_proxy._secure_path(Path("C:/test/key.pem"), is_directory=False)

    mock_icacls_fn.assert_called_once()
    mock_win32_fn.assert_not_called()


def test_secure_path_icacls_builds_expected_command(trusted_icacls: Path) -> None:
    """The icacls fallback uses allow-only grants after /inheritance:r.
    It must not /deny Everyone -- that would lock the owner out."""
    with patch("subprocess.run") as mock_run, \
         patch("getpass.getuser", return_value="testuser"):
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        tls_proxy._secure_path_icacls(Path("/test/certdir"), is_directory=True)

    cmd = mock_run.call_args.args[0]
    assert cmd[0] == str(trusted_icacls)
    assert "/inheritance:r" in cmd
    assert "/deny" not in cmd
    assert any("testuser" in c and "(OI)(CI)(F)" in c for c in cmd)
    assert any("S-1-5-32-544" in c and "(OI)(CI)(F)" in c for c in cmd)


def test_secure_path_icacls_fails_closed_on_nonzero_exit(trusted_icacls: Path) -> None:
    """H02-F1: a non-zero icacls exit raises AlphaClawAclError (no warn-only
    fail-open), and the message names the target and icacls stderr."""
    with patch("subprocess.run") as mock_run,          patch("getpass.getuser", return_value="testuser"):
        mock_run.return_value = MagicMock(returncode=5, stderr="Access is denied.", stdout="")
        with pytest.raises(tls_proxy.AlphaClawAclError, match="Access is denied") as ei:
            tls_proxy._secure_path_icacls(Path("/test/key.pem"), is_directory=False)
    assert "key.pem" in str(ei.value)


def test_secure_path_icacls_fails_closed_when_icacls_cannot_run(trusted_icacls: Path) -> None:
    """H02-F1: icacls missing/unlaunchable (OSError) also refuses."""
    with patch("subprocess.run", side_effect=FileNotFoundError("icacls")),          patch("getpass.getuser", return_value="testuser"):
        with pytest.raises(tls_proxy.AlphaClawAclError, match="could not run"):
            tls_proxy._secure_path_icacls(Path("/test/key.pem"), is_directory=False)


def test_secure_path_propagates_icacls_failure_when_pywin32_unavailable() -> None:
    """H02-F1: the public _secure_path() surfaces the refusal on the fallback path."""
    with patch.object(tls_proxy, "_IS_WINDOWS", True), \
         patch.object(tls_proxy, "_WIN32_AVAILABLE", False), \
         patch.object(tls_proxy, "_secure_path_icacls",
                      side_effect=tls_proxy.AlphaClawAclError("boom")) as fallback:
        with pytest.raises(tls_proxy.AlphaClawAclError):
            tls_proxy._secure_path(Path("/test/key.pem"))
    fallback.assert_called_once()


# The POSIX branch is forced on every runner. Windows filesystems keep only a
# read-only bit, so os.chmod cannot store 0o600/0o700 there and stat() reports
# 0o666/0o777: assert the requested mode everywhere, and the stored mode only
# where the filesystem holds POSIX permission bits.
_FS_HAS_POSIX_MODES = os.name != "nt"


def _secure_path_posix(path: Path, is_directory: bool) -> int:
    """Run the POSIX branch of _secure_path; return the mode passed to chmod."""
    with patch.object(tls_proxy, "_IS_WINDOWS", False), \
         patch.object(Path, "chmod", autospec=True, side_effect=Path.chmod) as spy:
        tls_proxy._secure_path(path, is_directory=is_directory)
    spy.assert_called_once()
    called_path, mode = spy.call_args.args[:2]
    assert called_path == path
    return mode


def test_secure_path_posix_sets_correct_mode(tmp_path: Path) -> None:
    """POSIX path sets 0o600 for files, 0o700 for dirs."""
    test_file = tmp_path / "key.pem"
    test_file.write_text("test key")

    requested = _secure_path_posix(test_file, is_directory=False)

    assert requested == 0o600, f"Expected chmod 0o600, got 0o{requested:o}"
    if _FS_HAS_POSIX_MODES:
        mode = test_file.stat().st_mode & 0o777
        assert mode == 0o600, f"Expected 0o600, got 0o{mode:o}"


def test_secure_path_posix_sets_correct_mode_for_directory(tmp_path: Path) -> None:
    """POSIX path sets 0o700 for directories."""
    test_dir = tmp_path / "certdir"
    test_dir.mkdir()

    requested = _secure_path_posix(test_dir, is_directory=True)

    assert requested == 0o700, f"Expected chmod 0o700, got 0o{requested:o}"
    if _FS_HAS_POSIX_MODES:
        mode = test_dir.stat().st_mode & 0o777
        assert mode == 0o700, f"Expected 0o700, got 0o{mode:o}"


def test_acl_error_is_a_tls_unavailable_error() -> None:
    """P2: AlphaClawAclError subclasses AlphaClawTlsUnavailable so existing TLS handlers catch it."""
    assert issubclass(tls_proxy.AlphaClawAclError, tls_proxy.AlphaClawTlsUnavailable)


def test_secure_path_icacls_passes_timeout_and_maps_timeout_expired(trusted_icacls: Path) -> None:
    """P3: icacls runs with timeout=30 and a TimeoutExpired becomes AlphaClawAclError."""
    import subprocess

    with patch("subprocess.run") as mock_run, patch("getpass.getuser", return_value="testuser"):
        mock_run.side_effect = subprocess.TimeoutExpired("icacls", 30)
        with pytest.raises(tls_proxy.AlphaClawAclError, match="TimeoutExpired"):
            tls_proxy._secure_path_icacls(Path("/test/key.pem"), is_directory=False)
        assert mock_run.call_args.kwargs.get("timeout") == 30


@pytest.mark.parametrize("relative_root", [False, True])
def test_secure_path_refuses_missing_or_relative_system_tool(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, relative_root: bool,
) -> None:
    """Never search cwd/PATH for a replacement ACL executable."""
    monkeypatch.setenv("SystemRoot", "relative-windows" if relative_root else str(tmp_path))
    with patch("subprocess.run") as run:
        with pytest.raises(tls_proxy.AlphaClawAclError, match="absolute.*icacls"):
            tls_proxy._secure_path_icacls(tmp_path / "key.pem", is_directory=False)
    run.assert_not_called()
