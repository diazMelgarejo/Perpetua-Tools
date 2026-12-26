#!/usr/bin/env python3
"""Snapshot helpers for ``check_markdown_lint.sh`` (the staged-Markdown gate).

The shell wrapper runs this module as ``python3 markdown_lint_snapshot.py <subcommand> SNAP WORK``,
where SNAP is the snapshot directory the pinned linter will run in and WORK is the gate's scratch
directory. Two subcommands:

* ``materialize``: read the active markdownlint configuration (and the whole ``extends`` chain) for
  the root and every ancestor directory of a staged file from the git INDEX, write it into SNAP,
  and write the linter arguments (``args.z``), the ``no_progress`` marker, the recorder rule
  (``recorder.cjs``) and the gate's ``--config`` file into WORK. Configuration is interpreted by
  ``markdown_lint_config`` (one reader per syntax); anything unusable is refused by name.
* ``verify``: check what the linter says it did (count line, recorder output) against what was
  staged, failing closed on a missing, malformed, repeated or impossible count line, on a processed
  path that was not staged, and on a duplicate. Staged paths it did not process go to ``skipped.z``.
* ``unconfigure``: only when something was skipped, remove every configuration file from SNAP and
  write a root options file that enables only the gate's recorder, with inline configuration off.
* ``classify``: a skipped path that the second run (over that configuration-free snapshot) processes
  was excluded by configuration: an ignore, disabled rules or an inline disable. A path the linter
  cannot reach even then is an eligible file it missed, and the gate refuses. The linter decides;
  the gate never parses Markdown or matches globs itself.

Every refusal prints ``check_markdown_lint: <message>`` on stderr and exits 1. Standard library only.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import subprocess
import sys
from typing import Any, NoReturn

# python3 -I (isolated mode, as the wrapper runs it) leaves the script directory off sys.path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from markdown_lint_config import (  # noqa: E402
    die,
    js_truthy,
    read_config,
    resolve_extends,
    strip_jsonc,
)

Index = dict[str, tuple[str, str]]

CLI2 = (".markdownlint-cli2.jsonc", ".markdownlint-cli2.yaml", ".markdownlint-cli2.cjs", ".markdownlint-cli2.mjs")
MDL = (".markdownlint.jsonc", ".markdownlint.json", ".markdownlint.yaml", ".markdownlint.yml",
       ".markdownlint.cjs", ".markdownlint.mjs")
# Names the linter's walker cannot see, and names a static glob cannot express (see build_arguments).
WALKER_BLIND = ("\n", "\r", "\u2028", "\u2029")
GLOB_BLIND = ('"', "\\", "{", "|", "}")


def git(*args: str) -> bytes:
    """Run a git command and return its stdout; a failure refuses the gate."""
    done = subprocess.run(["git", *args], stdout=subprocess.PIPE)
    if done.returncode != 0:
        die("git %s could not list the index (exit %d); not linting" % (args[0], done.returncode))
    return done.stdout


def load_index() -> tuple[Index, set[str]]:
    """The stage-0 index entries (path -> (mode, blob)) and the set of unmerged paths."""
    index: Index = {}
    unmerged: set[str] = set()
    for record in git("ls-files", "-s", "-z").split(b"\0"):
        if not record:
            continue
        meta, _, raw_path = record.partition(b"\t")
        mode, blob, stage = meta.decode("ascii").split()
        path = os.fsdecode(raw_path)
        if stage == "0":
            index[path] = (mode, blob)
        else:
            unmerged.add(path)
    return index, unmerged


def staged_dirs(work: str) -> tuple[list[str], set[str]]:
    """The staged paths and the set of their ancestor directories (the root is ``""``)."""
    with open(os.path.join(work, "staged.z"), "rb") as handle:
        staged = [os.fsdecode(item) for item in handle.read().split(b"\0") if item]
    dirs = {""}
    for name in staged:
        parent = posixpath.dirname(name)
        while parent and parent not in dirs:
            dirs.add(parent)
            parent = posixpath.dirname(parent)
    return staged, dirs


def require_own_names(snap: str, paths: list[str]) -> set[str]:
    """Refuse unless every path is in SNAP under exactly its Git name; returns the names in SNAP.

    Git tells ``a.json`` from ``A.json`` and ``docs/`` from ``Docs/``, but a volume that ignores case
    keeps one file under the name that was written first. A later path would then replace it, and the
    linter would read other rules or another document than the staged ones. Asking the volume what it
    holds covers every such rule (case, Unicode form, trailing dots) without guessing any of them.
    """
    held = {os.path.relpath(os.path.join(directory, name), snap).replace(os.sep, "/")
            for directory, _dirs, names in os.walk(snap) for name in names}
    for path in paths:
        if path not in held:
            die("the scratch volume does not hold staged path %s under its own name (another staged path "
                "may differ from it only in case); rename one" % ascii(path))
    return held


def refuse_aliased_config(snap: str, dirs: set[str], held: set[str]) -> None:
    """Refuse a file that the linter would open as a configuration although Git names it otherwise.

    An ``extends`` target ``.MARKDOWNLINT.json`` is no active configuration in Git, but on a volume
    that ignores case the linter finds it as ``.markdownlint.json``. HELD are the names in SNAP. A
    folder with such a name is no configuration.
    """
    for directory in sorted(dirs):
        for name in (*CLI2, *MDL, "package.json"):
            path = posixpath.join(directory, name)
            if path not in held and os.path.isfile(os.path.join(snap, path)):
                die("the scratch volume opens a staged file as the markdownlint configuration %s, but its "
                    "staged name differs; rename that file" % ascii(path))


def fetch(path: str, snap: str, index: Index, unmerged: set[str], fetched: set[str]) -> str:
    """Materialize one stage-zero regular blob and note it in FETCHED; returns its text."""
    if path in unmerged and path not in index:
        die("config file %r is unmerged in the index; resolve it first" % path)
    entry = index.get(path)
    if entry is None:
        die("config dependency %r is missing from the index (never staged, deleted, or a "
            "package/external reference); stage it or fix the extends" % path)
    mode, blob = entry
    if mode == "120000":
        die("config dependency %r is a symlink in the index; symlinked config is not supported" % path)
    if mode not in ("100644", "100755"):
        die("config dependency %r is not a regular file in the index (mode %s)" % (path, mode))
    data = git("cat-file", "blob", blob)
    destination = os.path.join(snap, path)
    try:
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        with open(destination, "wb") as handle:
            handle.write(data)
    except OSError as error:
        die("cannot materialize %r: %s" % (path, error))
    fetched.add(path)
    return data.decode("utf-8", "replace")


def walk(path: str, kind: str, chain: tuple[str, ...], snap: str, index: Index, unmerged: set[str],
         staged: frozenset[str], fetched: set[str]) -> dict[str, Any] | None:
    """Materialize a configuration file and its `extends` chain; returns the file's options (or None).

    A Markdown `extends` target that is not itself staged is refused: the snapshot is enumerated with
    '**/*.md', so the unstaged file would be linted as if it were part of the commit. Keeping it out
    would need negated globs for an arbitrary path, a second glob engine this gate deliberately lacks.
    """
    if path in chain:
        die("extends cycle: %s" % " -> ".join(chain + (path,)))
    if len(chain) > 32:
        die("extends chain deeper than 32 files at %r" % path)
    if kind == "dep" and path.endswith(".md") and path not in staged:
        die("config dependency %r is a Markdown file that is not staged; the snapshot would lint it as a "
            "document of this commit. Point extends at a .json/.jsonc/.yaml file, or stage the Markdown "
            "file" % path)
    options, refs = read_config(fetch(path, snap, index, unmerged, fetched), path, kind)
    for ref in refs:
        walk(resolve_extends(path, ref), "dep", chain + (path,), snap, index, unmerged, staged, fetched)
    return options


def active(directory: str, names: tuple[str, ...], index: Index, unmerged: set[str]) -> str | None:
    """The first configuration file of ``names`` present in ``directory``; executable ones are refused."""
    for name in names:
        path = posixpath.join(directory, name)
        if path in index or path in unmerged:
            if name.endswith((".cjs", ".mjs")):
                die("executable markdownlint config %r would run staged code; use .jsonc/.json/.yaml "
                    "(refusing)" % path)
            return path
    return None


def build_arguments(staged: list[str], work: str) -> None:
    """Write the linter arguments (``args.z``): the linter's own enumeration plus static globs.

    The arguments are the linter's own enumeration of the snapshot ('**/*.md') plus, only for the few
    names its walker cannot see (a newline, CR, U+2028 or U+2029 in the path: the walker's regular
    expressions do not match them, measured on 0.17.2), the path as an escaped static glob. The static
    route cannot express a path containing a double quote, backslash, '{', '|' or '}', so a name that
    needs both routes is refused here rather than being silently skipped.
    """
    arguments = ["**/*.md"]
    for name in staged:
        if "\\" in name:
            die("staged path %s cannot be handed to the linter (it rewrites a backslash to '/' and then "
                "cannot open the file); rename it" % ascii(name))
        if not any(ch in name for ch in WALKER_BLIND):
            continue
        if any(ch in name for ch in GLOB_BLIND):
            die("staged path %s cannot be handed to the linter (it needs both a line separator and a "
                "glob-hostile character); rename it" % ascii(name))
        escaped = "".join("\\" + ch if ch in "*?[](){}" else ch for ch in name)
        # A leading ':' is the linter's literal-file selector (it would strip it and open another path);
        # '-', '!', '#', '@' and '+' are an option, a negation, a negation and CLI syntax. './' disarms all.
        arguments.append("./" + escaped if name[:1] in "-!#@+:" else escaped)
    with open(os.path.join(work, "args.z"), "wb") as handle:
        for argument in arguments:
            handle.write(os.fsencode(argument) + b"\0")


def write_recorder(work: str) -> None:
    """Write the recorder rule (it only notes which files the linter processed) and the --config."""
    recorder = os.path.join(work, "recorder.cjs")
    with open(recorder, "w", encoding="utf-8") as handle:
        handle.write(
            '"use strict";\n'
            'const fs = require("node:fs");\n'
            # Loaded once per run, even when every file is ignored (measured on 0.17.2 and 0.24.2): the
            # evidence that the linter reached its lint stage when noProgress hides the count line.
            'if (process.env.ORAMA_MDLINT_LOADED) { fs.writeFileSync(process.env.ORAMA_MDLINT_LOADED, "1"); }\n'
            "module.exports = {\n"
            '  names: ["orama-staged-recorder"], description: "records processed files", tags: ["orama"],\n'
            '  parser: "none",\n'
            '  function: (params) => { fs.appendFileSync(process.env.ORAMA_MDLINT_RECORD, params.name + "\\0"); },\n'
            "};\n"
        )
    # customRules only: a competing `config` object here would override inherited Markdown rule
    # settings from a root .markdownlint.json when a child supplies ignores-only CLI2 options.
    with open(os.path.join(work, "gate.markdownlint-cli2.jsonc"), "w", encoding="utf-8") as handle:
        json.dump({"customRules": [recorder]}, handle)


def write_package_options(snap: str, options: dict | None) -> None:
    """Hand the root package.json options to the linter as a root ``.markdownlint-cli2.jsonc``.

    markdownlint-cli2 reads the package.json key only up to some releases (0.24.2 no longer does), so
    the gate would otherwise lint under different rules depending on the runner on PATH. The synthetic
    file carries the same options object that the gate validated; it exists only in the snapshot and
    only when the index has no root CLI2 options file of its own.
    """
    with open(os.path.join(snap, ".markdownlint-cli2.jsonc"), "w", encoding="utf-8") as handle:
        json.dump(options or {}, handle)


def materialize(snap: str, work: str) -> None:
    """Materialize the configuration (and the recorder) from the index; see the module docstring."""
    index, unmerged = load_index()
    staged, dirs = staged_dirs(work)
    staged_set = frozenset(staged)
    fetched: set[str] = set()
    root_options = None
    for directory in sorted(dirs):
        options_path = active(directory, CLI2, index, unmerged)
        if options_path:
            found_options = walk(options_path, "cli2", (), snap, index, unmerged, staged_set, fetched)
            if directory == "":
                root_options = found_options
        elif directory == "" and "package.json" in index:
            entry_text = git("cat-file", "blob", index["package.json"][1]).decode("utf-8", "replace")
            try:
                package = strip_jsonc(entry_text)
            except ValueError:
                die("cannot parse the root package.json")
            if isinstance(package, dict) and "markdownlint-cli2" in package:
                root_options = walk("package.json", "pkg", (), snap, index, unmerged, staged_set, fetched)
                write_package_options(snap, root_options)
        config = active(directory, MDL, index, unmerged)
        if config:
            walk(config, "mdl", (), snap, index, unmerged, staged_set, fetched)
    # One scan for all names; the wrapper wrote the staged Markdown before this ran.
    held = require_own_names(snap, [*staged, *sorted(fetched)])
    refuse_aliased_config(snap, dirs, held)

    # Progress. The linter prints "Linting: N file(s)" unless the ROOT options say noProgress (nested
    # options never do). The root options override --config (measured: mergeOptions(argv, root)), so the
    # gate cannot force progress back on for its own run. When silence was requested the gate therefore
    # decides from the recorder and the exit code instead; it records that decision for the verifier.
    if root_options is not None and js_truthy(root_options.get("noProgress")):
        with open(os.path.join(work, "no_progress"), "w", encoding="utf-8") as handle:
            handle.write("1")
    build_arguments(staged, work)
    write_recorder(work)


def refuse(message: str) -> NoReturn:
    """Refuse the run: the linter's account of itself does not match what was staged."""
    print("check_markdown_lint: " + message + "; refusing", file=sys.stderr)
    sys.exit(1)


def staged_name(snap: str, path: str) -> str | None:
    """Return ``path`` relative to the resolved snapshot, or ``None`` if it is outside it.

    On Windows the linter reports ``C:/...`` while Python resolves ``C:\\...``, and the case of the
    prefix may differ. A backslash cannot be part of a Windows file name, so both become ``/``.
    """
    if os.name == "nt":
        snap, path = snap.replace("\\", "/"), path.replace("\\", "/")
        inside = path.lower().startswith(snap.lower() + "/")
    else:
        inside = path.startswith(snap + "/")
    return path[len(snap) + 1:] if inside else None


def verify(snap: str, work: str) -> None:
    """Verify the linter's count line and the recorder's processed set against the staged set."""
    snap = os.path.realpath(snap)
    with open(os.path.join(work, "staged.z"), "rb") as handle:
        staged = [os.fsdecode(item) for item in handle.read().split(b"\0") if item]
    with open(os.path.join(work, "linted.z"), "rb") as handle:
        processed = [item.decode("utf-8", "surrogateescape") for item in handle.read().split(b"\0") if item]
    with open(os.path.join(work, "lint.out"), "rb") as handle:
        lines = handle.read().decode("utf-8", "replace").split("\n")

    silent = os.path.exists(os.path.join(work, "no_progress"))
    loaded = os.path.exists(os.path.join(work, "recorder.loaded"))
    if not loaded:
        # The recorder loads once per real run, even when every file is ignored. A count line alone can be
        # printed by anything, so without the marker nothing shows that the linter ran the gate's rules.
        refuse("the gate's recorder never ran, so nothing shows that the linter checked anything")
    counts = [line for line in lines if line.startswith("Linting:")]
    count = None
    if counts or not silent:
        if len(counts) != 1:
            refuse("linter count line is %s (expected exactly one 'Linting: N file(s)')"
                   % ("missing" if not counts else "repeated"))
        # 0.17.2 prints "N file(s)"; later releases print "1 file" / "N files".
        found = re.fullmatch(r"Linting: (\d+) (?:file\(s\)|files?)", counts[0])
        if not found:
            refuse("linter count line is malformed: %r" % counts[0])
        count = int(found.group(1))

    relative = []
    for path in processed:
        name = staged_name(snap, path)
        if name is None:
            refuse("linter processed a path outside the staged snapshot: %r" % path)
        relative.append(name)
    known = set(staged)
    seen = set(relative)
    unexpected = [path for path in relative if path not in known]
    if unexpected:
        refuse("linter processed %d path(s) that were not staged, e.g. %r" % (len(unexpected), unexpected[0]))
    if len(seen) != len(relative):
        refuse("linter processed a staged path more than once")
    if count is not None and not len(relative) <= count <= len(staged):
        refuse("linter count %d is inconsistent with %d processed of %d staged file(s)"
               % (count, len(relative), len(staged)))

    skipped = [path for path in staged if path not in seen]
    if skipped:
        print("check_markdown_lint: %d of %d staged Markdown file(s) not linted (excluded by the markdownlint "
              "config ignores, or disabled inline):" % (len(skipped), len(staged)), file=sys.stderr)
        for path in skipped:
            print("  " + ascii(path), file=sys.stderr)
    with open(os.path.join(work, "skipped.z"), "wb") as handle:
        for path in skipped:
            handle.write(os.fsencode(path) + b"\0")


BARE_OPTIONS = {"config": {"default": False, "orama-staged-recorder": True}, "noInlineConfig": True}


def unconfigure(snap: str, work: str) -> None:
    """Strip SNAP down to the staged Markdown plus a root options file that enables only the recorder.

    Every markdownlint configuration the first run used (CLI2 options, rule files, the package.json
    key, at any depth) is removed, so nothing can exclude a file: no ignores, no disabled rules, and
    with ``noInlineConfig`` no inline disable. The extends targets left behind are no longer referenced.
    """
    del work  # the signature matches the other subcommands
    for directory, _dirs, names in os.walk(snap):
        for name in names:
            if name in CLI2 or name in MDL or name == "package.json":
                os.remove(os.path.join(directory, name))
    with open(os.path.join(snap, ".markdownlint-cli2.jsonc"), "w", encoding="utf-8") as handle:
        json.dump(BARE_OPTIONS, handle)


def classify(snap: str, work: str) -> None:
    """Refuse when a skipped staged path is not processed even by the configuration-free second run."""
    snap = os.path.realpath(snap)
    with open(os.path.join(work, "skipped.z"), "rb") as handle:
        skipped = [os.fsdecode(item) for item in handle.read().split(b"\0") if item]
    if not os.path.exists(os.path.join(work, "recorder2.loaded")):
        refuse("the second linter run (configuration removed) never loaded the gate's recorder, so the "
               "%d skipped file(s) cannot be accounted for" % len(skipped))
    with open(os.path.join(work, "linted2.z"), "rb") as handle:
        second = {staged_name(snap, item.decode("utf-8", "surrogateescape"))
                  for item in handle.read().split(b"\0") if item}
    missed = [path for path in skipped if path not in second]
    if missed:
        refuse("the linter skipped %d eligible staged Markdown file(s) that it does not reach even with all "
               "configuration removed, e.g. %s" % (len(missed), ascii(missed[0])))


SUBCOMMANDS = {"materialize": materialize, "verify": verify, "unconfigure": unconfigure,
               "classify": classify}


def main(argv: list[str]) -> int:
    """Dispatch a subcommand on SNAP WORK; any other call is a usage error (exit 2)."""
    if len(argv) != 4 or argv[1] not in SUBCOMMANDS:
        print("usage: markdown_lint_snapshot.py {%s} SNAP WORK" % "|".join(SUBCOMMANDS), file=sys.stderr)
        return 2
    SUBCOMMANDS[argv[1]](argv[2], argv[3])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
