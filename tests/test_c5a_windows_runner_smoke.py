"""Smoke the C5a native rehearsal runner on this host and check redaction."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "docs/next/c5a-windows-native/run_c5a_cleanup_reclaim_resume.py"


def test_c5a_runner_writes_redacted_receipt(tmp_path: Path) -> None:
    """The rehearsal script completes and omits account/home identifiers."""
    out_dir = tmp_path / "receipt"
    # Instrument both processes without relying on the pytest embedding gate.
    probe_dir = tmp_path / "probe"
    probe_dir.mkdir()
    log_path = tmp_path / "embedding-calls.log"
    (probe_dir / "sitecustomize.py").write_text(
        "import os\n"
        "from orchestrator.gossip_bus import GossipBus\n"
        "original = GossipBus.schedule_embedding\n"
        "def probe(self, row_id, payload):\n"
        "    \"\"\"Observe which rehearsal bus scheduled the event.\"\"\"\n"
        "    with open(os.environ['C5A_PROBE_LOG'], 'a', encoding='utf-8') as log:\n"
        "        log.write(f'{os.getpid()}:{self._embeddings_enabled}\\n')\n"
        "    return original(self, row_id, payload)\n"
        "GossipBus.schedule_embedding = probe\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--out", str(out_dir)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join((str(probe_dir), str(REPO_ROOT))),
             "C5A_PROBE_LOG": str(log_path)},
        timeout=60,
        check=False,
    )
    calls = log_path.read_text(encoding="utf-8").splitlines()
    assert len({line.split(":")[0] for line in calls}) == 2
    assert all(line.endswith(":False") for line in calls)
    receipt_path = out_dir / "receipt.json"
    assert receipt_path.is_file(), proc.stderr
    body = receipt_path.read_text(encoding="utf-8")
    payload = json.loads(body)

    def leaf_values(value: object) -> Iterator[str]:
        """Yield receipt values without including fixed dictionary keys."""
        if isinstance(value, dict):
            for child in value.values():
                yield from leaf_values(child)
        elif isinstance(value, list):
            for child in value:
                yield from leaf_values(child)
        elif isinstance(value, str):
            yield value

    values = list(leaf_values(payload))
    for key in ("USERNAME", "USER", "COMPUTERNAME", "HOSTNAME", "LOGNAME"):
        token = os.environ.get(key, "").strip()
        if len(token) >= 3:
            assert all(token not in value for value in values)
    assert "/home/" not in body
    assert "Users\\" not in body and "/Users/" not in body
    assert payload["status"] in {"PASS", "FAIL"}
    assert payload.get("product_v2_called") is not True
    if os.name == "posix":
        assert proc.returncode == 0, proc.stderr + proc.stdout
        assert payload["status"] == "PASS"
        assert payload["cleanup_holds"] is True
        assert payload["reclaim_lost_race"] is True
        assert payload["external_effect"] == "COMMITTED"


async def test_disabled_embeddings_do_not_create_tasks(tmp_path: Path) -> None:
    """Disabling embeddings prevents scheduling even with a running loop."""
    import asyncio

    from orchestrator.gossip_bus import GossipBus

    bus = GossipBus(str(tmp_path / "gossip.db"), embeddings_enabled=False)
    before = asyncio.all_tasks()
    bus.schedule_embedding(1, {"text": "rehearsal"})
    assert asyncio.all_tasks() == before
