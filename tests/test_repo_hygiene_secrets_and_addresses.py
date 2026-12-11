"""Secret-pattern, private address range and phone-number scans (placeholders and linear-time).

Split from the former tests/test_repo_hygiene.py; shared helpers are in repo_hygiene_lib.py.
"""
from __future__ import annotations

import subprocess
import time

from repo_hygiene_lib import (
    load_repo_hygiene,
    _load_hygiene_core,
)


def test_staged_rfc1918_literal_blocks_and_public_docs_address_does_not(tmp_path, monkeypatch):
    """A staged private-range literal blocks; a documentation address does not."""
    core = _load_hygiene_core()
    diff = (
        "diff --git a/config/example.yml b/config/example.yml\n"
        "--- a/config/example.yml\n"
        "+++ b/config/example.yml\n"
        "@@ -1,0 +1,2 @@\n"
        "+lan_ip: \"192.168.0.1\"\n"
        "+docs: \"192.0.2.1\"\n"
        "+++ 10.1.2.3\n"
        "+ula: fd12:3456::1:2\n"
        "+bind: 192.168.1.9:8080\n"
    )

    def fake_run_git_bytes(root, *args):
        """Stand-in for run_git_bytes returning the canned staged diff; asserts a cached diff is
        requested.
        """
        assert args[:2] == ("diff", "--cached")
        return subprocess.CompletedProcess(
            args=["git", *args], returncode=0, stdout=diff.encode(), stderr=b""
        )

    monkeypatch.setattr(core, "run_git_bytes", fake_run_git_bytes)
    errors = core.scan_staged_prohibited_address_literals(tmp_path)
    assert len(errors) == 4
    assert "config/example.yml:1" in errors[0]
    assert any("rfc1918" in error and "config/example.yml:3" in error for error in errors)
    assert any("ula" in error and "config/example.yml:4" in error for error in errors)
    assert any("rfc1918" in error and "config/example.yml:5" in error for error in errors)
    joined = "\n".join(errors)
    assert "192.168.0.1" not in joined
    assert "192.0.2.1" not in joined
    assert "10.1.2.3" not in joined
    assert "fd12:3456::1:2" not in joined


def test_placeholder_does_not_hide_another_value_on_the_line(tmp_path):
    """An env placeholder on a line does not excuse a phone number placed on the same line."""
    hygiene = load_repo_hygiene()
    placeholder = '{"apiKey":"${env:PROVIDER_KEY}"}'
    path = tmp_path / "settings.json"
    path.write_text(placeholder, encoding="utf-8")
    assert hygiene.scan_tracked_secrets(tmp_path, [path.name]) == []
    phone = "44" + "7700" + "900123"
    path.write_text(placeholder[:-1] + ',"allowFrom":["+' + phone + '"]}', encoding="utf-8")
    errors = hygiene.scan_tracked_secrets(tmp_path, [path.name])
    assert len(errors) == 1 and "phone_number" in errors[0]


def test_scan_tracked_secrets_blocks_real_looking_phone_numbers(tmp_path):
    """Numbers are assembled here so that this file never holds a literal one."""
    repo_hygiene = load_repo_hygiene()
    digits = "44" + "7700" + "900123"
    blocked = {
        "date_prefix.md": "tel:+" + "2011-12-31" + "1234",
        "channel.json": '{"allowFrom": ["whatsapp:+' + digits + '"]}',
        "bare_channel.md": "owner is tel:" + digits,
        "plus.md": "Your number (+" + digits + ") is the owner.",
        "spaced.md": "Call +" + " ".join(["44", "770", "090", "0123"]) + " today.",
        "grouped.md": "Call +" + " ".join(["44", "7700", "900123"]) + " today.",
        "pairs.md": "tel +" + " ".join(["33", "1", "99", "00", "12", "34"]),
        "trunk.md": "+" + "44 (0)" + " ".join(["7700", "900123"]),
        "channel_spaced.md": "whatsapp:+" + "-".join(["44", "7700", "900123"]),
        "joined.md": "Call +" + "447700" + " " + "900123",
        "channel_joined.md": "whatsapp:+" + "447700" + " " + "900123",
        # A number stays a number when more digits follow it on the line.
        "listed.md": "tel:" + digits + " " + digits,
        "trailing.md": "+" + digits + " 2026",
        "double.md": "Call +" + "44" + "  (7700)  " + "900123",
        # A year or a short suffix written after a grouped number does not hide it.
        "then_year.md": "+" + " ".join(["44", "7700", "900123", "2026"]),
        "channel_then_year.md": "whatsapp:+" + " ".join(["44", "7700", "900123", "2026"]),
        "then_suffix.md": "+" + " ".join(["44", "7700", "900123", "12", "345"]),
        # The fictional range excuses only itself, never a number written after it.
        "fiction_then_number.md": "whatsapp:+" + "1202" + "555" + "0143" + " " + digits,
        "fiction_then_split_number.md": "whatsapp:+" + "1202" + "555" + "0143" + " " + " ".join(["44", "770", "090", "012", "3"]),
    }
    allowed = {
        "env.json": '{"allowFrom": ["${env:OPENCLAW_OWNER_ID}"]}',
        "placeholder.md": "whatsapp:<YOUR_NUMBER_E164>",
        "fiction.md": "whatsapp:+" + "1202" + "555" + "0143",
        "math.py": "total = base+" + "1700000000" + "\nwhen = (a)+" + "1700000000",
        "telegram.md": "telegram:123456789",
        "fiction_spaced.md": "+" + " ".join(["1", "(202)", "555-0143"]),
        "dated.diff": "+" + "2026-11-28 notes",
        "stamped.diff": "+" + "2026-11-28 10:00 started",
        "sizes.md": "up +100 200 more, then +1 000 000 rows",
        "overlong.md": "+" + " ".join(["12", "3456", "7890", "1234", "5678"]),
        "fiction_split.md": "+" + " ".join(["1", "202", "555", "01", "43"]),
        "fiction_year.md": "+" + "1202" + "555" + "0143" + " 2026",
    }
    for name, text in {**blocked, **allowed}.items():
        (tmp_path / name).write_text(text + "\n", encoding="utf-8")

    errors = repo_hygiene.scan_tracked_secrets(tmp_path, sorted([*blocked, *allowed]))

    assert sorted(error.split(": ")[1].split(":")[0] for error in errors) == sorted(blocked)
    assert all("phone_number" in error and digits not in error for error in errors)


def test_registered_private_phone_is_blocked_even_without_a_prefix(tmp_path, monkeypatch):
    """A phone number in the private registry is reported even as bare digits with no prefix."""
    repo_hygiene = load_repo_hygiene()
    digits = "44" + "7700" + "900456"
    registry = tmp_path / "verboten.local"
    registry.write_text(f"private_phone={digits}\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))
    script = tmp_path / "verify.sh"
    script.write_text(f"for sentinel in '{digits}'; do :; done\n", encoding="utf-8")

    errors = repo_hygiene.scan_private_verboten_literals(tmp_path, ["verify.sh"])

    assert errors == ["private verboten literal in tracked file: verify.sh:1"]


def test_registered_private_phone_matches_grouped_in_exempt_file(tmp_path, monkeypatch):
    """A registered phone number written with spaces is reported even in an identity-exempt file."""
    hygiene = load_repo_hygiene()
    digits = "44" + "7700" + "900456"
    registry = tmp_path / "verboten.local"
    registry.write_text(f"private_phone={digits}\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))
    path = next(iter(hygiene.IDENTITY_DOC_EXCEPTIONS))
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(" ".join(["44", "7700", "900456"]), encoding="utf-8")
    assert hygiene.scan_private_verboten_literals(tmp_path, [path]) == [f"private verboten literal in tracked file: {path}:1"]


def test_scanning_a_long_run_of_short_groups_takes_linear_time(tmp_path):
    """Scanning a very long run of short digit groups finishes within two seconds."""
    repo_hygiene = load_repo_hygiene()
    (tmp_path / "long.md").write_text("+" + "12" + " 3" * 60000 + "\n", encoding="utf-8")
    started = time.monotonic()
    repo_hygiene.scan_tracked_secrets(tmp_path, ["long.md"])
    assert time.monotonic() - started < 2.0
