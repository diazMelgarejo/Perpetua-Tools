#!/usr/bin/env bash
# Preventive markdown gate: lint every STAGED .md file with the same config CI uses
# Canonical rule: bin/orama-system/references/markdown-editing-rule.md (orama-system).
# (.markdownlint-cli2.jsonc, so its ignores apply). Fails closed: if markdownlint-cli2
# is missing the commit is rejected with install instructions, never silently skipped.
# Same script in orama-system and Perpetua-Tools; wired into .githooks/pre-commit.
#
# ONE STAGED UNIVERSE. The linter sees the INDEX, not the worktree (whatever GIT_INDEX_FILE points
# at, so commit-clean's frozen tree): the changed .md blobs plus the markdownlint configuration that
# governs them are materialized from the index into a temp dir at identical relative paths, and the
# pinned linter runs there. Unstaged edits can neither break nor mask a staged commit. The linter's
# stdout goes to stderr (commit-clean keeps stdout for the SHA).
#
# The pinned linter (markdownlint-cli2@0.17.2) is the only authority on which files are eligible:
#  * It enumerates the snapshot itself ('**/*.md', --no-globs so a config "globs" entry cannot add
#    files). The snapshot holds nothing but the staged Markdown and its configuration, so almost no
#    staged path is written as a glob: {a,b}.md or [x]/a.md need no escaping, and the linter's own
#    ignore handling (base ignores through its globby enumeration with dot:true, nested config
#    ignores per directory, inline disables) decides what is skipped. There is no second glob engine
#    here. (Handing explicit ':path' literals was rejected: the linter then applies its ignores with
#    micromatch without dot:true, which no longer ignores e.g. .claude/**/SKILL.md.)
#  * The one gap, measured: the linter's walker cannot see a path containing \n, \r, U+2028 or
#    U+2029. Those (and only those) are also handed as escaped static globs, the route CI takes. A
#    path that would need both that route and a character it cannot express is refused outright,
#    as is any path with a backslash (the linter rewrites it to '/' and then cannot open the file).
#  * A recorder rule, injected through --config, writes every path the linter really processed.
#    That set is verified against the staged set exactly: nothing outside it, nothing twice, never
#    more than the linter's own "Linting: N file(s)" count. The staged paths that were not
#    processed (ignored by the config, or disabled inline) are named on stderr.
#  * The count line must be present, well formed and unique, or the gate refuses.
#
# Configuration dependencies are read from the same index, never from the worktree: for the root and
# every ancestor directory of a staged file, the active .markdownlint-cli2.{jsonc,yaml} and
# .markdownlint.{jsonc,json,yaml,yml} (plus a root package.json that carries a "markdownlint-cli2"
# key) and the whole chain of repository-local `extends` files they name. A missing, deleted,
# unmerged or symlinked dependency, an `extends` that leaves the repository (absolute, ~, ../ above
# the root), a package-name `extends`, a cycle, and an executable config (.cjs/.mjs, which the linter
# would execute) are all refused with a message; nothing is guessed. Not supported by design: the
# linter's "gitignore" option (the snapshot has no .gitignore) and customRules/markdownItPlugins
# modules (they would not be in the snapshot, so the linter fails and the gate refuses).
set -uo pipefail
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT" || exit 1

# Work area: NUL listings captured from git (so a failing git command is seen, which a process
# substitution would hide) and the snapshot dir the linter runs in.
WORK="$(mktemp -d "${TMPDIR:-/tmp}/check_markdown_lint.XXXXXX")" || exit 1
trap 'rm -rf -- "$WORK"' EXIT
SNAP="$WORK/snap"
mkdir -p "$SNAP" || exit 1

# Collect changed .md blobs: "<blob id> <path>" pairs, regular files only. An empty successful
# diff is a pass; a failing diff (for example an unreadable diff.orderFile) fails the gate.
git diff --cached --raw -z --no-abbrev --no-renames --no-ext-diff --diff-filter=ACMRT -- '*.md' >"$WORK/diff.z"
diff_rc=$?
if [ "$diff_rc" -ne 0 ]; then
  echo "check_markdown_lint: git diff could not list the staged Markdown (exit ${diff_rc}); not linting" >&2
  exit 1
fi
# Report a malformed NUL stream from git and stop (never lint a partial list).
malformed() {
  echo "check_markdown_lint: malformed git diff output (${1}); not linting" >&2
  exit 1
}
BLOBS=()
FILES=()
meta=""
while IFS= read -r -d '' meta; do
  IFS= read -r -d '' path || malformed "metadata without a path"
  meta="${meta#:}"
  # shellcheck disable=SC2086 # intentional split: <old mode> <new mode> <old id> <new id> <status>
  set -- $meta
  [ "$#" -eq 5 ] || malformed "unexpected metadata fields"
  new_mode="$2"
  new_id="$4"
  case "$new_id" in
    "" | *[!0-9a-f]*) malformed "object id is not hexadecimal" ;;
  esac
  [ "${#new_id}" -ge 40 ] || malformed "object id is abbreviated"
  case "$new_mode" in
    100644|100755) ;;
    120000)
      echo "check_markdown_lint: skipping symlink ${path} (not linted)" >&2
      continue
      ;;
    *) continue ;;
  esac
  case "$path" in
    *.md) ;;
    *) continue ;;
  esac
  BLOBS+=("$new_id")
  FILES+=("$path")
  meta=""
done <"$WORK/diff.z"
[ -z "$meta" ] || malformed "unterminated record"
[ "${#FILES[@]}" -eq 0 ] && exit 0
printf '%s\0' "${FILES[@]}" >"$WORK/staged.z" || exit 1

if command -v markdownlint-cli2 >/dev/null 2>&1; then
  LINT=(markdownlint-cli2)
elif command -v npx >/dev/null 2>&1; then
  LINT=(npx --yes markdownlint-cli2@0.17.2)
else
  echo "check_markdown_lint: markdownlint-cli2 not found." >&2
  echo "  install: npm install -g markdownlint-cli2@0.17.2" >&2
  exit 1
fi

# Write one blob into the snapshot dir at its repo-relative path: materialize <blob id> <path>.
# The parent comes from parameter expansion, not dirname inside $(...), which would drop a
# trailing newline of the last directory component.
materialize() {
  local dir="."
  [[ "$2" == */* ]] && dir="${2%/*}"
  mkdir -p -- "$SNAP/$dir" || return 1
  git cat-file blob "$1" >"$SNAP/$2" || return 1
}

i=0
while [ "$i" -lt "${#FILES[@]}" ]; do
  materialize "${BLOBS[$i]}" "${FILES[$i]}" || {
    echo "check_markdown_lint: cannot read staged blob for ${FILES[$i]}" >&2
    exit 1
  }
  i=$((i + 1))
done

# Materialize the configuration (and the recorder) from the index. See the header for the rules.
python3 -I - "$SNAP" "$WORK" <<'PY' || exit 1
import json, os, posixpath, re, subprocess, sys

snap, work = sys.argv[1], sys.argv[2]


def die(message):
    print("check_markdown_lint: " + message, file=sys.stderr)
    sys.exit(1)


def git(*args):
    done = subprocess.run(["git", *args], stdout=subprocess.PIPE)
    if done.returncode != 0:
        die("git %s could not list the index (exit %d); not linting" % (args[0], done.returncode))
    return done.stdout


index, unmerged = {}, set()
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

with open(os.path.join(work, "staged.z"), "rb") as handle:
    staged = [os.fsdecode(item) for item in handle.read().split(b"\0") if item]
dirs = {""}
for name in staged:
    parent = posixpath.dirname(name)
    while parent and parent not in dirs:
        dirs.add(parent)
        parent = posixpath.dirname(parent)


def strip_jsonc(text):
    """Comments and trailing commas removed outside strings; raises ValueError if still not JSON."""
    if text.startswith("﻿"):
        text = text[1:]
    out, i, n, in_string = [], 0, len(text), False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            in_string = ch != '"'
            i += 1
        elif ch == '"':
            in_string = True
            out.append(ch)
            i += 1
        elif text.startswith("//", i):
            while i < n and text[i] not in "\r\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                raise ValueError("unterminated comment")
            out.append(" ")
            i = end + 2
        else:
            out.append(ch)
            i += 1
    text = "".join(out)
    result, in_string, i = [], False, 0
    while i < len(text):
        ch = text[i]
        if in_string:
            result.append(ch)
            if ch == "\\" and i + 1 < len(text):
                result.append(text[i + 1])
                i += 2
                continue
            in_string = ch != '"'
        elif ch == '"':
            in_string = True
            result.append(ch)
        elif ch == ",":
            j = i + 1
            while j < len(text) and text[j] in " \t\r\n":
                j += 1
            if j >= len(text) or text[j] not in "}]":
                result.append(ch)
        else:
            result.append(ch)
        i += 1
    return json.loads("".join(result))


def yaml_extends(text, path):
    """`extends:` scalars of a block-style YAML config; anything cleverer is refused."""
    found = []
    for line in text.split("\n"):
        match = re.match(r"^\s*extends\s*:(.*)$", line)
        if not match:
            continue
        value = match.group(1).strip()
        if value[:1] in ("'", '"'):
            end = value.find(value[0], 1)
            if end < 0 or "\\" in value[:end]:
                die("cannot read the extends value in %r; use a plain relative path" % path)
            value = value[1:end]
        else:
            value = re.split(r"\s#", value, maxsplit=1)[0].strip()
            if value[:1] in ("[", "{", "|", ">", "&", "*", "!"):
                die("unsupported extends syntax in %r; use a plain relative path" % path)
        if value:
            found.append(value)
    return found


def extends_of(text, path, kind):
    try:
        obj = strip_jsonc(text)
    except ValueError:
        if kind == "pkg":
            die("cannot parse %r" % path)
        return yaml_extends(text, path)
    if kind in ("cli2", "pkg"):
        if kind == "pkg":
            obj = obj.get("markdownlint-cli2") if isinstance(obj, dict) else None
        obj = obj.get("config") if isinstance(obj, dict) else None
    refs = obj.get("extends") if isinstance(obj, dict) else None
    if not refs:
        return []
    if not isinstance(refs, str):
        die("extends in %r must be a string" % path)
    return [refs]


def resolve(config, ref):
    if ref == "~" or ref.startswith("~/") or ref.startswith("/") or "\\" in ref or re.match(r"[A-Za-z]:", ref):
        die("extends %r in %r is an external or non-portable path; only repository-local "
            "relative paths are supported" % (ref, config))
    if "\0" in ref:
        die("extends in %r contains a NUL byte" % config)
    target = posixpath.normpath(posixpath.join(posixpath.dirname(config), ref))
    if target == "." or target == ".." or target.startswith("../"):
        die("extends %r in %r points outside the repository snapshot" % (ref, config))
    return target


def fetch(path):
    """Materialize one stage-zero regular blob; returns its text."""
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
    return data.decode("utf-8", "replace")


def walk(path, kind, chain):
    if path in chain:
        die("extends cycle: %s" % " -> ".join(chain + (path,)))
    if len(chain) > 32:
        die("extends chain deeper than 32 files at %r" % path)
    for ref in extends_of(fetch(path), path, kind):
        walk(resolve(path, ref), "dep", chain + (path,))


def active(directory, names):
    for name in names:
        path = posixpath.join(directory, name)
        if path in index or path in unmerged:
            if name.endswith((".cjs", ".mjs")):
                die("executable markdownlint config %r would run staged code; use .jsonc/.json/.yaml "
                    "(refusing)" % path)
            return path
    return None


CLI2 = (".markdownlint-cli2.jsonc", ".markdownlint-cli2.yaml", ".markdownlint-cli2.cjs", ".markdownlint-cli2.mjs")
MDL = (".markdownlint.jsonc", ".markdownlint.json", ".markdownlint.yaml", ".markdownlint.yml",
       ".markdownlint.cjs", ".markdownlint.mjs")
for directory in sorted(dirs):
    options = active(directory, CLI2)
    if options:
        walk(options, "cli2", ())
    elif directory == "" and "package.json" in index:
        entry_text = git("cat-file", "blob", index["package.json"][1]).decode("utf-8", "replace")
        try:
            has_key = isinstance(strip_jsonc(entry_text), dict) and "markdownlint-cli2" in strip_jsonc(entry_text)
        except ValueError:
            die("cannot parse the root package.json")
        if has_key:
            walk("package.json", "pkg", ())
    config = active(directory, MDL)
    if config:
        walk(config, "mdl", ())

# Linter arguments: the linter's own enumeration of the snapshot ('**/*.md') plus, only for the few
# names its walker cannot see (a \n, \r, U+2028 or U+2029 in the path: the walker's regular
# expressions do not match them, measured on 0.17.2), the path as an escaped static glob. The static
# route cannot express a path containing '"', '\\', '{', '|' or '}', so a name that needs both routes
# is refused here rather than being silently skipped.
WALKER_BLIND = ("\n", "\r", "\u2028", "\u2029")
GLOB_BLIND = ('"', "\\", "{", "|", "}")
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
    arguments.append("./" + escaped if name[:1] in "-!#@+" else escaped)
with open(os.path.join(work, "args.z"), "wb") as handle:
    for argument in arguments:
        handle.write(os.fsencode(argument) + b"\0")

# The recorder: a markdownlint rule that only notes which files the linter really processed.
recorder = os.path.join(work, "recorder.cjs")
with open(recorder, "w", encoding="utf-8") as handle:
    handle.write(
        '"use strict";\n'
        'const fs = require("node:fs");\n'
        "module.exports = {\n"
        '  names: ["orama-staged-recorder"], description: "records processed files", tags: ["orama"],\n'
        '  parser: "none",\n'
        '  function: (params) => { fs.appendFileSync(process.env.ORAMA_MDLINT_RECORD, params.name + "\\0"); },\n'
        "};\n"
    )
with open(os.path.join(work, "gate.markdownlint-cli2.jsonc"), "w", encoding="utf-8") as handle:
    json.dump({"customRules": [recorder], "config": {"orama-staged-recorder": True}}, handle)
PY

LINT_ARGS=()
while IFS= read -r -d '' arg; do
  LINT_ARGS+=("$arg")
done <"$WORK/args.z"
[ "${#LINT_ARGS[@]}" -ge 1 ] || { echo "check_markdown_lint: no linter arguments; not linting" >&2; exit 1; }
LINT_OUT="$WORK/lint.out"
: >"$WORK/linted.z"
(cd "$SNAP" && ORAMA_MDLINT_RECORD="$WORK/linted.z" "${LINT[@]}" --no-globs \
  --config "$WORK/gate.markdownlint-cli2.jsonc" "${LINT_ARGS[@]}") >"$LINT_OUT" 2>&1
lint_rc=$?
cat -- "$LINT_OUT" >&2
if [ "$lint_rc" -ne 0 ]; then
  echo "check_markdown_lint: staged markdown violates the CI lint rules (see above)." >&2
  echo "  Rule of thumb: wrap prose at 100 columns (tables, headings, code are exempt)." >&2
  exit 1
fi

# Verify what the linter says it did against what was staged. Fails closed on a missing, malformed,
# repeated or impossible count line, on a processed path that was not staged, and on a duplicate.
python3 -I - "$SNAP" "$WORK" <<'PY' || exit 1
import os, re, sys

snap, work = os.path.realpath(sys.argv[1]), sys.argv[2]


def refuse(message):
    print("check_markdown_lint: " + message + "; refusing", file=sys.stderr)
    sys.exit(1)


with open(os.path.join(work, "staged.z"), "rb") as handle:
    staged = [os.fsdecode(item) for item in handle.read().split(b"\0") if item]
with open(os.path.join(work, "linted.z"), "rb") as handle:
    processed = [item.decode("utf-8", "surrogateescape") for item in handle.read().split(b"\0") if item]
with open(os.path.join(work, "lint.out"), "rb") as handle:
    lines = handle.read().decode("utf-8", "replace").split("\n")

counts = [line for line in lines if line.startswith("Linting:")]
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
    if not path.startswith(snap + "/"):
        refuse("linter processed a path outside the staged snapshot: %r" % path)
    relative.append(path[len(snap) + 1:])
known = set(staged)
unexpected = [path for path in relative if path not in known]
if unexpected:
    refuse("linter processed %d path(s) that were not staged, e.g. %r" % (len(unexpected), unexpected[0]))
if len(set(relative)) != len(relative):
    refuse("linter processed a staged path more than once")
if not len(relative) <= count <= len(staged):
    refuse("linter count %d is inconsistent with %d processed of %d staged file(s)"
           % (count, len(relative), len(staged)))

skipped = [path for path in staged if path not in set(relative)]
if skipped:
    print("check_markdown_lint: %d of %d staged Markdown file(s) not linted (excluded by the markdownlint "
          "config ignores, or disabled inline):" % (len(skipped), len(staged)), file=sys.stderr)
    for path in skipped:
        print("  " + ascii(path), file=sys.stderr)
PY
