#!/usr/bin/env python3
"""Native C5a cleanup / reclaim / resume rehearsal (Windows 11 or POSIX).

Writes a redacted receipt. Not CI, not serving activation, not product v2.
"""
from __future__ import annotations

import argparse
import asyncio
import ctypes
from ctypes import wintypes
import json
import os
import platform
import re
import signal
import sqlite3
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from orchestrator.coordination.task_queue import (  # noqa: E402
    ClaimResult,
    QueuedTaskState,
    latest_task_snapshots,
    queue_add,
    try_atomic_claim,
)
from orchestrator.gossip_bus import GossipBus  # noqa: E402
from orchestrator.heartbeat_monitor import (  # noqa: E402
    LIVENESS_STALLED_SEC,
    cleanup_stale_claims,
    find_agent_heartbeats,
)

_WORKER = r'''
"""Run the suspended rehearsal worker."""
import asyncio, sys
from pathlib import Path
from orchestrator.gossip_bus import GossipBus, cancel_pending_embeddings_for_current_loop
from orchestrator.coordination.task_queue import queue_claim, queue_complete

async def main() -> None:
    """Claim, pause, and attempt to complete the rehearsal task."""
    db_path, task_id, effect_path = sys.argv[1], sys.argv[2], sys.argv[3]
    bus = GossipBus(db_path, embeddings_enabled=False)
    await queue_claim(bus, task_id, "worker-stop")
    async with bus.connect() as db:
        cursor = await db.execute(
            "SELECT claimed_at FROM task_claims WHERE task_id = ?", (task_id,)
        )
        (claimed_at,) = await cursor.fetchone()
    await cancel_pending_embeddings_for_current_loop()
    print(f"READY:{claimed_at}", flush=True)
    await asyncio.to_thread(sys.stdin.readline)
    res = await queue_complete(
        bus, task_id, "worker-stop", "resumed after suspend",
        expected_claimed_at=claimed_at,
    )
    if res is not False:
        Path(effect_path).write_text("COMMITTED", encoding="utf-8")
        sys.exit(0)
    sys.exit(2)

asyncio.run(main())
'''

_HOME_WIN = re.compile(r"(?i)[A-Z]:\\Users\\[^\\]+")
_HOME_POSIX = re.compile(r"/home/[^/\s]+")
_USERS_POSIX = re.compile(r"/Users/[^/\s]+")


def _redact(value: str) -> str:
    """Strip account names, hostnames, and home-directory prefixes."""
    text = value
    for key in ("USERNAME", "USER", "COMPUTERNAME", "HOSTNAME", "LOGNAME"):
        token = os.environ.get(key, "").strip()
        if token:
            text = text.replace(token, "<redacted>")
    text = _HOME_WIN.sub(r"<redacted-home>", text)
    text = _HOME_POSIX.sub("<redacted-home>", text)
    text = _USERS_POSIX.sub("<redacted-home>", text)
    text = text.replace(str(REPO_ROOT), "<repo>")
    return text


def _suspend(pid: int, *, resume: bool = False) -> None:
    """Freeze or thaw ``pid`` with NtSuspendProcess or SIGSTOP."""
    if os.name == "nt":
        process_suspend_resume = 0x0800
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(process_suspend_resume, False, pid)
        if not handle:
            raise OSError(ctypes.get_last_error(), "OpenProcess")
        try:
            fn = ntdll.NtResumeProcess if resume else ntdll.NtSuspendProcess
            fn.argtypes = (wintypes.HANDLE,)
            fn.restype = wintypes.LONG
            status = fn(handle)
            if status != 0:
                raise OSError(status, "NtResumeProcess" if resume else "NtSuspendProcess")
        finally:
            kernel32.CloseHandle(handle)
        return
    os.kill(pid, signal.SIGCONT if resume else signal.SIGSTOP)


async def _claim_row(bus: GossipBus, task_id: str) -> tuple | None:
    """Return (agent_id, claimed_at) for a live claim, or None."""
    async with bus.connect() as db:
        cursor = await db.execute(
            "SELECT agent_id, claimed_at FROM task_claims WHERE task_id = ?",
            (task_id,),
        )
        row = await cursor.fetchone()
    return None if row is None else (row[0], row[1])


def _write_receipt(path: Path, payload: dict) -> None:
    """Write a redacted JSON receipt exclusively."""
    dumped = json.dumps(payload, indent=2, sort_keys=True)
    with path.open("x", encoding="utf-8") as receipt:
        receipt.write(dumped + "\n")


async def run(out_dir: Path) -> dict:
    """Execute the C5a schedule and return a receipt mapping."""
    receipt: dict = {
        "status": "FAIL",
        "schedule": "claim-suspend-dead-cleanup-reclaim-resume-complete",
        "os_name": os.name,
        "platform": _redact(platform.platform()),
        "python": sys.version.split()[0],
        "sqlite_version": sqlite3.sqlite_version,
        "suspend_api": "NtSuspendProcess" if os.name == "nt" else "SIGSTOP",
        "product_v2_called": False,
    }
    db_path = out_dir / "c5a.db"
    effect_file = out_dir / "external_effect.txt"
    bus = GossipBus(str(db_path), embeddings_enabled=False)
    await bus.init_db()
    await queue_add(bus, "c5a native task", "Phase-1", "NORMAL", "", None)
    snaps = await latest_task_snapshots(bus)
    task_id = next(iter(snaps))
    import_paths = (str(REPO_ROOT), os.environ.get("PYTHONPATH", ""))
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, import_paths))}
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _WORKER, str(db_path), task_id, str(effect_file),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env=env, cwd=str(REPO_ROOT),
    )
    assert proc.stdout is not None and proc.stdin is not None and proc.pid
    clock = time.time
    try:
        while True:
            ready_line = await asyncio.wait_for(proc.stdout.readline(), timeout=30)
            if not ready_line:
                raise RuntimeError("worker exited before announcing its claim")
            if ready_line.startswith(b"READY:"):
                break
        claimed_at = float(ready_line.decode().strip().split(":")[1])
        await asyncio.sleep(0.2)
        _suspend(proc.pid)
        receipt["worker_suspended"] = True
        shifted_now = time.time() + LIVENESS_STALLED_SEC + 60.0
        time.time = lambda: shifted_now  # type: ignore[method-assign]
        agents = await find_agent_heartbeats(bus)
        receipt["worker_status"] = agents.get("worker-stop", {}).get("status")
        released = await cleanup_stale_claims(bus)
        receipt["cleanup_released_count"] = len(released)
        receipt["cleanup_holds"] = released == []
        same = await try_atomic_claim(bus, task_id, "worker-stop")
        other = await try_atomic_claim(bus, task_id, "contender")
        receipt["same_name_reclaim"] = getattr(same, "name", str(same))
        receipt["other_name_reclaim"] = getattr(other, "name", str(other))
        receipt["reclaim_lost_race"] = (
            same is ClaimResult.LOST_RACE and other is ClaimResult.LOST_RACE
        )
        holder = await _claim_row(bus, task_id)
        receipt["holder_unchanged"] = holder == ("worker-stop", claimed_at)
        _suspend(proc.pid, resume=True)
        proc.stdin.write(b"resume\n")
        await proc.stdin.drain()
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
        receipt["worker_exit"] = proc.returncode
        receipt["worker_stderr_present"] = bool(stderr)
        effect = ""
        if effect_file.is_file():
            effect = effect_file.read_text(encoding="utf-8")
        receipt["external_effect"] = effect
        snaps = await latest_task_snapshots(bus)
        receipt["task_status"] = snaps[task_id]["status"]
        if (
            receipt.get("worker_status") == "DEAD"
            and receipt.get("cleanup_holds")
            and receipt.get("reclaim_lost_race")
            and receipt.get("holder_unchanged")
            and proc.returncode == 0
            and effect == "COMMITTED"
            and snaps[task_id]["status"] == QueuedTaskState.COMPLETED.value
        ):
            receipt["status"] = "PASS"
    finally:
        time.time = clock
        if proc.returncode is None:
            try:
                _suspend(proc.pid, resume=True)
            except OSError:
                pass
            proc.kill()
            await proc.wait()
    return receipt


def main() -> int:
    """Parse ``--out`` and write ``receipt.json``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="new receipt directory")
    args = parser.parse_args()
    out_dir = args.out
    out_dir.mkdir(mode=0o700)
    try:
        receipt = asyncio.run(run(out_dir))
    except Exception as exc:
        receipt = {
            "status": "FAIL",
            "error_type": type(exc).__name__,
        }
    _write_receipt(out_dir / "receipt.json", receipt)
    print(receipt["status"])
    return 0 if receipt.get("status") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
