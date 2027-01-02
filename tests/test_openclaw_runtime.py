"""The OpenClaw gateway service must never name a node version: a stable link points at one nvm prefix."""

from __future__ import annotations

import json
import os
import plistlib
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from perpetua_tools import openclaw_runtime as rt

PIN = "2026.10.6"


def _node(home: Path, version: str, openclaw: str | None = PIN) -> Path:
    """Create a fake nvm node prefix, with a global openclaw of the given version when asked."""
    prefix = home / ".nvm" / "versions" / "node" / f"v{version}"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin" / "node").write_text("#!/bin/sh\n", encoding="utf-8")
    if openclaw is not None:
        pkg = prefix / "lib" / "node_modules" / "openclaw"
        (pkg / "dist").mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"version": openclaw}), encoding="utf-8")
        (pkg / "dist" / "index.js").write_text("// entry\n", encoding="utf-8")
    return prefix


def _plist(home: Path, prefix: Path, port: int = 18789) -> Path:
    """Write a launch agent plist whose node and openclaw arguments name ``prefix`` directly."""
    path = home / "Library" / "LaunchAgents" / "ai.openclaw.gateway.plist"
    path.parent.mkdir(parents=True)
    args = ["/bin/sh", str(home / ".openclaw" / "service-env" / "wrapper.sh"), str(home / "x.env"),
            str(prefix / "bin" / "node"), "--max-old-space-size=8192",
            str(prefix / "lib" / "node_modules" / "openclaw" / "dist" / "index.js"), "gateway", "--port", str(port)]
    path.write_bytes(plistlib.dumps({"Label": "ai.openclaw.gateway", "KeepAlive": True, "ProgramArguments": args}))
    return path


def _pin(home: Path, version: str = PIN) -> None:
    """Install a fake AlphaClaw package that depends on the given openclaw version."""
    pkg = home / ".alphaclaw" / "node_modules" / "@diazmelgarejo" / "alphaclaw"
    pkg.mkdir(parents=True)
    (pkg / "package.json").write_text(json.dumps({"dependencies": {"openclaw": version}}), encoding="utf-8")


class Fake:
    """A launchd that records calls: bootout unloads the service, bootstrap loads it (and can fail first)."""

    def __init__(self, answering: bool = True, bootstrap_failures: int = 0) -> None:
        """Start with a loaded service; choose if it answers and how many bootstraps fail first."""
        self.calls: list[list[str]] = []
        self.answering = answering
        self.bootstrap_failures = bootstrap_failures
        self.loaded = True

    def run(self, cmd: list[str]) -> int:
        """Record a launchctl call and load or unload the fake service to match it."""
        self.calls.append(cmd)
        if cmd[1] == "bootout":
            self.loaded = False
        elif cmd[1] == "bootstrap":
            if self.bootstrap_failures > 0:
                self.bootstrap_failures -= 1
                return 5  # launchd's I/O error while the old service is still being torn down
            self.loaded = True
        return 0

    def probe(self, port: int) -> bool:
        """Answer only while the fake service is loaded and set to answer."""
        return self.answering and self.loaded

    def count(self, verb: str) -> int:
        """How many recorded calls used this launchctl verb."""
        return sum(1 for c in self.calls if c[1] == verb)


def _paths(home: Path) -> rt.Paths:
    """The runtime paths for a fake home."""
    return rt.Paths.under(home)


def _can_symlink(directory: Path) -> bool:
    """True when this account may create a symbolic link in ``directory``."""
    probe = directory / "symlink-probe"
    try:
        probe.symlink_to(directory, target_is_directory=True)
    except OSError:
        return False
    probe.unlink()
    return True


def _fake_launchd_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give ``os.getuid`` a fixed value on systems that do not have it."""
    if not hasattr(rt.os, "getuid"):  # launchd domains are keyed by uid, which Windows lacks
        monkeypatch.setattr(rt.os, "getuid", lambda: 501, raising=False)


@pytest.fixture
def symlinks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """For tests that assert on the stable link itself."""
    if not _can_symlink(tmp_path):
        pytest.skip("this account may not create symbolic links, and the stable node link is one")
    _fake_launchd_user(monkeypatch)


@pytest.fixture
def reload_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """For tests of the launchd reload: they assert nothing about the link, so stub it if it cannot be made."""
    if not _can_symlink(tmp_path):
        monkeypatch.setattr(rt, "_atomic_symlink", lambda target, link: None)
    _fake_launchd_user(monkeypatch)


@pytest.mark.parametrize(("raw", "ok"), [("24.22.1", True), ("24.22.3", True), ("24.22.0", False), ("24.14.1", False),
                                          ("25.0.0", False), ("26.12.1", True), ("26.13.0", True), ("22.22.2", False)])
def test_engines_range_matches_the_alphaclaw_and_openclaw_requirement(raw: str, ok: bool) -> None:
    """Both ends of each supported range are exact, so an unsupported node is never chosen."""
    assert rt.satisfies_engines(rt.parse_version(f"v{raw}")) is ok


def test_selection_takes_the_highest_node_that_fits_the_range_and_carries_the_pinned_openclaw(tmp_path: Path) -> None:
    """A newer node is passed over when it has no openclaw or the wrong version of it."""
    _node(tmp_path, "24.14.1")                      # too old
    _node(tmp_path, "24.22.3")
    _node(tmp_path, "24.22.5", openclaw=None)       # no openclaw installed under it
    _node(tmp_path, "24.22.6", openclaw="2026.7.1") # wrong openclaw version
    chosen = rt.select(rt.discover(_paths(tmp_path).nvm), PIN)
    assert chosen is not None and chosen.prefix.name == "v24.22.3"


def test_selection_returns_none_when_nothing_fits(tmp_path: Path) -> None:
    """A node outside the range is not used as a fallback."""
    _node(tmp_path, "24.14.1")
    assert rt.select(rt.discover(_paths(tmp_path).nvm), PIN) is None


def test_plist_arguments_lose_every_version_literal_and_rewriting_twice_changes_nothing(tmp_path: Path) -> None:
    """Versioned paths move to the link, other arguments stay, and a second rewrite is a no-op."""
    prefix = _node(tmp_path, "24.22.3")
    args = ["/bin/sh", "w.sh", str(prefix / "bin" / "node"), str(prefix / "lib" / "node_modules" / "openclaw" / "dist" / "index.js"), "gateway"]
    link = tmp_path / ".local" / "share" / "openclaw-node"
    nvm = _paths(tmp_path).nvm
    once = rt.rewrite_arguments(args, link, nvm)
    assert once == ["/bin/sh", "w.sh", f"{link}/bin/node", f"{link}/lib/node_modules/openclaw/dist/index.js", "gateway"]
    assert not any("/versions/node/v" in a for a in once) and rt.rewrite_arguments(once, link, nvm) == once


def test_backslash_arguments_under_a_windows_nvm_root_are_rewritten() -> None:
    """Windows separators in the root and the argument must not stop the match."""
    nvm = PureWindowsPath("C:/h/.nvm/versions/node")
    link = PureWindowsPath("C:/h/.local/share/openclaw-node")
    node = str(nvm / "v24.22.3" / "bin" / "node")
    assert rt.rewrite_arguments([node, "gateway"], link, nvm) == [f"{link}/bin/node", "gateway"]


@pytest.mark.parametrize(("flavour", "root", "tail", "rest"), [
    (PurePosixPath, "/h/.nvm/versions/node", "v24.1.1/", "/"),
    (PurePosixPath, "/h/.nvm/versions/node", "v24.1.1/lib/", "/lib/"),
    (PurePosixPath, "/h/.nvm/versions/node", "v24.1.10/", "/"),
    (PurePosixPath, "/h/.nvm/versions/node", "v24.1.1", None),
    (PurePosixPath, "/h/.nvm/versions/node", "v24.1.1\\", None),
    (PureWindowsPath, "C:\\h\\.nvm\\versions\\node", "v24.1.1\\", "/"),
    (PureWindowsPath, "C:\\h\\.nvm\\versions\\node", "v24.1.1/", "/"),
    (PureWindowsPath, "C:\\h\\.nvm\\versions\\node", "v24.1.1\\lib\\", "/lib/"),
    (PureWindowsPath, "C:\\h\\.nvm\\versions\\node", "v24.1.1", None),
])
def test_a_trailing_separator_survives_the_rewrite(flavour: type, root: str, tail: str, rest: str | None) -> None:
    """A folder argument written with a final separator is still rewritten and stays a folder argument."""
    sep = "\\" if flavour is PureWindowsPath else "/"
    arg = f"{root}{sep}{tail}"
    link = flavour("/h/openclaw-node")
    expected = arg if rest is None else f"{link}{rest}"
    assert rt.rewrite_arguments([arg], link, flavour(root)) == [expected]


@pytest.mark.parametrize("below", [(), ("lib",)])
def test_a_folder_argument_with_a_final_separator_is_reported_as_hardwired(
    tmp_path: Path, below: tuple[str, ...]
) -> None:
    """inspect must not call a service file clean when its only versioned argument ends in a separator."""
    prefix = _node(tmp_path, "24.22.3")
    plist = _plist(tmp_path, prefix)
    document = plistlib.loads(plist.read_bytes())
    document["ProgramArguments"] = [str(prefix.joinpath(*below)) + os.sep]
    plist.write_bytes(plistlib.dumps(document))
    _pin(tmp_path)
    paths = rt.Paths.under(tmp_path, nvm_dir=tmp_path / ".nvm")
    assert "plist-hardwired" in {f.code for f in rt.inspect(paths)}


def test_a_fresh_install_reports_drift(tmp_path: Path) -> None:
    """With no link yet and a versioned plist, both problems are reported."""
    _plist(tmp_path, _node(tmp_path, "24.22.3"))
    _pin(tmp_path)
    assert {f.code for f in rt.inspect(_paths(tmp_path))} == {"link-missing", "plist-hardwired"}


@pytest.mark.usefixtures("symlinks")
def test_apply_fixes_a_fresh_install_idempotently(tmp_path: Path) -> None:
    """One apply leaves no drift, and a second one does not call launchd again."""
    prefix = _node(tmp_path, "24.22.3")
    plist = _plist(tmp_path, prefix)
    _pin(tmp_path)
    paths, fake = _paths(tmp_path), Fake()
    rt.apply(paths, run=fake.run, probe=fake.probe)
    assert paths.link.is_symlink() and paths.link.resolve() == prefix.resolve()
    args = plistlib.loads(plist.read_bytes())["ProgramArguments"]
    assert str(paths.link) in " ".join(args) and "/versions/node/v" not in " ".join(args)
    assert rt.inspect(paths) == []
    before = len(fake.calls)
    rt.apply(paths, run=fake.run, probe=fake.probe)
    assert len(fake.calls) == before, "an already-correct install must not reload the service"


@pytest.mark.usefixtures("symlinks")
def test_a_node_upgrade_is_one_repoint_and_one_reload(tmp_path: Path) -> None:
    """A newer fitting node makes the link stale, and apply moves the link and reloads."""
    old = _node(tmp_path, "24.22.3")
    _plist(tmp_path, old)
    _pin(tmp_path)
    paths, fake = _paths(tmp_path), Fake()
    rt.apply(paths, run=fake.run, probe=fake.probe)
    new = _node(tmp_path, "24.22.4")
    assert [f.code for f in rt.inspect(paths)] == ["link-stale"]
    before = len(fake.calls)
    rt.apply(paths, run=fake.run, probe=fake.probe)
    assert paths.link.resolve() == new.resolve() and len(fake.calls) > before
    assert rt.inspect(paths) == []


@pytest.mark.usefixtures("symlinks")
def test_removing_the_linked_node_is_reported_as_a_dangling_link(tmp_path: Path) -> None:
    """A link whose node binary is gone must be reported, not treated as fine."""
    prefix = _node(tmp_path, "24.22.3")
    _plist(tmp_path, prefix)
    _pin(tmp_path)
    paths, fake = _paths(tmp_path), Fake()
    rt.apply(paths, run=fake.run, probe=fake.probe)
    (prefix / "bin" / "node").unlink()
    assert "link-dangling" in {f.code for f in rt.inspect(paths)}


def test_apply_touches_nothing_when_no_node_satisfies_the_pinned_openclaw(tmp_path: Path) -> None:
    """A refused apply leaves the plist and launchd alone and creates no link."""
    prefix = _node(tmp_path, "24.14.1")
    plist = _plist(tmp_path, prefix)
    _pin(tmp_path)
    before = plist.read_bytes()
    paths, fake = _paths(tmp_path), Fake()
    with pytest.raises(rt.RuntimeSyncError):
        rt.apply(paths, run=fake.run, probe=fake.probe)
    assert plist.read_bytes() == before and fake.calls == [] and not paths.link.exists()


@pytest.mark.usefixtures("reload_only")
def test_a_bootstrap_that_fails_while_the_old_service_is_torn_down_is_retried(tmp_path: Path) -> None:
    """Regression 2026-11-25: bootout is asynchronous, so the first bootstrap can fail; it must be retried."""
    prefix = _node(tmp_path, "24.22.3")
    _plist(tmp_path, prefix)
    _pin(tmp_path)
    paths, fake = _paths(tmp_path), Fake(bootstrap_failures=2)
    rt.apply(paths, run=fake.run, probe=fake.probe, retry_delay=0)
    assert fake.count("bootstrap") == 3 and fake.loaded


@pytest.mark.usefixtures("reload_only")
def test_a_bootstrap_that_never_succeeds_is_an_error_that_says_the_service_is_unloaded(tmp_path: Path) -> None:
    """The operator must learn that the service is down after the last failed retry."""
    prefix = _node(tmp_path, "24.22.3")
    _plist(tmp_path, prefix)
    _pin(tmp_path)
    paths, fake = _paths(tmp_path), Fake(bootstrap_failures=99)
    with pytest.raises(rt.RuntimeSyncError, match="bootstrap failed.*unloaded"):
        rt.apply(paths, run=fake.run, probe=fake.probe, retry_delay=0)


@pytest.mark.usefixtures("reload_only")
def test_the_probe_is_not_trusted_until_the_old_service_has_released_the_port(tmp_path: Path) -> None:
    """Regression 2026-11-25: a probe taken before the old process died passed and hid an unloaded service."""
    prefix = _node(tmp_path, "24.22.3")
    _plist(tmp_path, prefix)
    _pin(tmp_path)
    paths, fake = _paths(tmp_path), Fake()
    order: list[str] = []
    real_run, real_probe = fake.run, fake.probe

    def run(cmd: list[str]) -> int:
        """Note the launchctl verb, then pass the call to the fake."""
        order.append(cmd[1])
        return real_run(cmd)

    def probe(port: int) -> bool:
        """Note the probe's answer, so its place in the call order can be checked."""
        answer = real_probe(port)
        order.append(f"probe:{answer}")
        return answer

    rt.apply(paths, run=run, probe=probe, retry_delay=0)
    assert order.index("bootout") < order.index("probe:False") < order.index("bootstrap") < order.index("probe:True")


@pytest.mark.usefixtures("reload_only")
def test_a_gateway_that_does_not_answer_after_the_reload_is_an_error(tmp_path: Path) -> None:
    """A successful bootstrap alone does not count as success."""
    prefix = _node(tmp_path, "24.22.3")
    _plist(tmp_path, prefix)
    _pin(tmp_path)
    paths, fake = _paths(tmp_path), Fake(answering=False)
    with pytest.raises(rt.RuntimeSyncError, match="did not answer"):
        rt.apply(paths, run=fake.run, probe=fake.probe, wait_seconds=0)


def test_bootstrap_step_reports_drift_without_raising_or_changing_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The default AlphaClaw bootstrap warns about a version-named service and never blocks the start."""
    from perpetua_tools import alphaclaw_bootstrap as boot

    prefix = _node(tmp_path, "24.22.3")
    plist = _plist(tmp_path, prefix)
    _pin(tmp_path)
    before = plist.read_bytes()
    # Path.home is redirected to the temp home; clear ambient NVM_DIR so Paths.under
    # keeps the fixture tree instead of the login-shell nvm root.
    monkeypatch.delenv("NVM_DIR", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(boot.sys, "platform", "darwin")
    boot._check_runtime_link()
    out = capsys.readouterr().out
    assert "plist-hardwired" in out and "openclaw_runtime --apply" in out
    assert plist.read_bytes() == before
    monkeypatch.setattr(boot.sys, "platform", "linux")
    boot._check_runtime_link()
    assert capsys.readouterr().out == "", "no launch agent exists off macOS, so the step stays silent"


def test_cli_check_exits_nonzero_on_drift(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Scripts rely on exit code 1 and the finding code in the output."""
    prefix = _node(tmp_path, "24.22.3")
    _plist(tmp_path, prefix)
    _pin(tmp_path)
    assert rt.main(["--check", "--home", str(tmp_path)]) == 1
    assert "plist-hardwired" in capsys.readouterr().out


@pytest.mark.usefixtures("symlinks")
def test_cli_check_exits_zero_when_clean(tmp_path: Path) -> None:
    """After an apply, the read-only check reports success."""
    _plist(tmp_path, _node(tmp_path, "24.22.3"))
    _pin(tmp_path)
    rt.apply(_paths(tmp_path), run=Fake().run, probe=Fake().probe)
    assert rt.main(["--check", "--home", str(tmp_path)]) == 0


def test_custom_nvm_dir_is_discovered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """NVM_DIR outside the home is searched when the home has no .nvm."""
    custom_nvm = tmp_path / "custom_nvm"
    prefix = custom_nvm / "versions" / "node" / "v24.22.3"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin" / "node").write_text("#!/bin/sh\n", encoding="utf-8")
    pkg = prefix / "lib" / "node_modules" / "openclaw"
    (pkg / "dist").mkdir(parents=True)
    (pkg / "package.json").write_text(json.dumps({"version": PIN}), encoding="utf-8")
    _pin(tmp_path)
    monkeypatch.setenv("NVM_DIR", str(custom_nvm))
    paths = rt.Paths.under(tmp_path)
    installs = rt.discover(paths.nvm)
    assert len(installs) == 1 and installs[0].version == (24, 22, 3)


def test_custom_nvm_dir_rewrites_and_inspects_plist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A custom nvm root is rewritten and reported, while versioned paths outside it are left alone."""
    custom_nvm = tmp_path / "custom_nvm"
    old = custom_nvm / "versions" / "node" / "v24.22.1"
    new = custom_nvm / "versions" / "node" / "v24.22.3"
    for prefix in (old, new):
        (prefix / "bin").mkdir(parents=True)
        (prefix / "bin" / "node").write_text("#!/bin/sh\n", encoding="utf-8")
        pkg = prefix / "lib" / "node_modules" / "openclaw"
        (pkg / "dist").mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"version": PIN}), encoding="utf-8")
        (pkg / "dist" / "index.js").write_text("//\n", encoding="utf-8")
    _pin(tmp_path)
    monkeypatch.setenv("NVM_DIR", str(custom_nvm))
    paths = rt.Paths.under(tmp_path)
    args = ["/bin/sh", "w.sh", str(old / "bin" / "node"), str(old / "lib" / "node_modules" / "openclaw" / "dist" / "index.js"), "gateway"]
    rewritten = rt.rewrite_arguments(args, paths.link, paths.nvm)
    assert rewritten == ["/bin/sh", "w.sh", f"{paths.link}/bin/node", f"{paths.link}/lib/node_modules/openclaw/dist/index.js", "gateway"]
    # Unrelated versioned paths outside the configured root stay untouched.
    foreign = "/opt/other/versions/node/v24.22.1/bin/node"
    assert rt.rewrite_arguments([foreign], paths.link, paths.nvm) == [foreign]
    paths.plist.parent.mkdir(parents=True, exist_ok=True)
    paths.plist.write_bytes(plistlib.dumps({"Label": rt.LABEL, "ProgramArguments": args}))
    assert "plist-hardwired" in {f.code for f in rt.inspect(paths)}


def test_homebrew_node_alias_is_rewritten_to_link(tmp_path: Path) -> None:
    """A Homebrew node path is replaced too, not only nvm paths."""
    link = tmp_path / ".local" / "share" / "openclaw-node"
    args = ["/bin/sh", "/path/wrapper.sh", "/opt/homebrew/bin/node", "--max-old-space-size=8192", "gateway"]
    rewritten = rt.rewrite_arguments(args, link)
    assert rewritten == ["/bin/sh", "/path/wrapper.sh", f"{link}/bin/node", "--max-old-space-size=8192", "gateway"]


@pytest.mark.usefixtures("symlinks")
def test_apply_reloads_when_service_is_unloaded_despite_consistent_files(tmp_path: Path) -> None:
    """Correct files are not enough: apply reloads a gateway that does not answer."""
    prefix = _node(tmp_path, "24.22.3")
    _plist(tmp_path, prefix)
    _pin(tmp_path)
    fake = Fake(answering=True)
    paths = _paths(tmp_path)
    # First apply makes files consistent and loads service
    rt.apply(paths, run=fake.run, probe=fake.probe)
    # Simulate service becoming unloaded later (e.g. earlier failed bootstrap or crashed service)
    fake.loaded = False
    assert not fake.probe(18789)
    # Second apply sees no file drift, but recognizes unloaded gateway and triggers reload
    actions = rt.apply(paths, run=fake.run, probe=fake.probe)
    assert "reloaded the launch agent" in actions
    assert fake.loaded is True
