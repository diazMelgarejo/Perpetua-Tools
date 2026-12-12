"""Staged markdownlint configuration reader for the markdown lint gate.

Imported by ``markdown_lint_snapshot.py``. Every staged configuration (JSONC, YAML, the
package.json key, each ``extends`` dependency) is interpreted here, before the linter runs, by one
reader per syntax, never by a pattern per spelling:

* JSON / JSONC go through the JSON decoder after comments and trailing commas are removed.
* YAML goes through a deliberately small block/flow subset that REFUSES, by name, every form it does
  not read (anchors, aliases, tags, directives, merge or complex keys, block scalars, several
  documents, tab indentation, multi-line scalars or flow collections, repeated keys).

The reader decides the option keys, their value types, ``extends`` and ``noProgress``. A
module-loading option (customRules, markdownItPlugins, outputFormatters) is refused whenever the key
is PRESENT, whatever its value. Refusals print ``check_markdown_lint: <message>`` and exit 1.
Standard library only.
"""

from __future__ import annotations

import json
import posixpath
import re
import sys
from typing import Any, NoReturn


def die(message: str) -> NoReturn:
    """Print a gate refusal on stderr and exit 1."""
    print("check_markdown_lint: " + message, file=sys.stderr)
    sys.exit(1)


def reject_constant(name: str) -> NoReturn:
    """json.loads hook: NaN and Infinity are not JSON, and the linter's JSONC parser refuses them."""
    raise ValueError("%s is not valid JSON" % name)


def strip_jsonc(text: str) -> Any:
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
    return json.loads("".join(result), parse_constant=reject_constant)


# ---- The one configuration reader -------------------------------------------------------------------
# Every staged configuration is interpreted here, by one reader per syntax, before the linter sees it:
#  * JSON / JSONC: the JSON decoder (so "customRules" is the key customRules, never a text match).
#  * YAML: a deliberately small block/flow subset below. The pinned linter bundles js-yaml and
#    jsonc-parser, but a PATH shim, an `npx` run or a stub linter gives the gate no stable way to load
#    them, and a second parser that guesses is worse than none. So the subset REFUSES, by name, every
#    construct it does not read: anchors, aliases, tags, directives, merge keys, complex keys, block
#    scalars, multiple documents, tabs for indentation, multi-line scalars or flow collections, and
#    repeated keys (js-yaml rejects those too).
YAML_NULLS = ("", "~", "null", "Null", "NULL")
YAML_NUMBER = re.compile(
    r"[-+]?(?:0b[01_]+|0x[0-9a-fA-F_]+|0o?[0-7_]+|[0-9][0-9_]*(?:\.[0-9_]*)?(?:[eE][-+]?[0-9]+)?"
    r"|\.[0-9_]+(?:[eE][-+]?[0-9]+)?|\.(?:inf|Inf|INF))|\.(?:nan|NaN|NAN)"
)
YAML_ESCAPES = {"0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n", "v": "\v", "f": "\f",
                "r": "\r", "e": "\x1b", " ": " ", '"': '"', "/": "/", "\\": "\\", "N": "\x85",
                "_": "\xa0", "L": " ", "P": " "}
YAML_INDICATORS = {"&": "an anchor", "*": "an alias", "!": "a tag", "|": "a block scalar",
                   ">": "a block scalar", "@": "a reserved indicator", "`": "a reserved indicator"}


def parse_yaml(text: str, path: str) -> Any:
    """Parse the supported YAML subset into Python values; every other form is refused by name."""

    def bad(why: str, number: int | None = None) -> NoReturn:
        """Refuse the file: name the unsupported YAML form and, when known, its line number."""
        where = "" if number is None else " (line %d)" % number
        die("unsupported YAML in %r%s: %s; use JSONC or a plainer YAML form" % (path, where, why))

    def resolve(plain: str) -> Any:
        """Type a plain (unquoted) scalar the YAML 1.2 core way: null, bool, int, float or string."""
        if plain in YAML_NULLS:
            return None
        if plain in ("true", "True", "TRUE"):
            return True
        if plain in ("false", "False", "FALSE"):
            return False
        if YAML_NUMBER.fullmatch(plain):
            digits = plain.replace("_", "")
            try:
                return int(digits, 0)
            except ValueError:
                try:
                    return float(digits.replace(".inf", "inf").replace(".Inf", "inf")
                                 .replace(".INF", "inf").replace(".nan", "nan").replace(".NaN", "nan")
                                 .replace(".NAN", "nan"))
                except ValueError:
                    return plain
        return plain

    def quoted(s: str, i: int, number: int) -> tuple[str, int]:
        """Decode the quoted scalar starting at s[i]; returns (value, index after the closing quote)."""
        quote, out, i = s[i], [], i + 1
        while i < len(s):
            ch = s[i]
            if quote == "'":
                if ch == "'":
                    if s.startswith("''", i):
                        out.append("'")
                        i += 2
                        continue
                    return "".join(out), i + 1
                out.append(ch)
                i += 1
            elif ch == '"':
                return "".join(out), i + 1
            elif ch == "\\":
                if i + 1 >= len(s):
                    bad("a quoted scalar continued on the next line", number)
                code = s[i + 1]
                width = {"x": 2, "u": 4, "U": 8}.get(code)
                if width:
                    digits = s[i + 2:i + 2 + width]
                    if len(digits) != width or not re.fullmatch(r"[0-9a-fA-F]+", digits):
                        bad("a malformed escape in a quoted scalar", number)
                    try:
                        out.append(chr(int(digits, 16)))
                    except (ValueError, OverflowError):
                        bad("an out-of-range escape in a quoted scalar", number)
                    i += 2 + width
                elif code in YAML_ESCAPES:
                    out.append(YAML_ESCAPES[code])
                    i += 2
                else:
                    bad("an unknown escape in a quoted scalar", number)
            else:
                out.append(ch)
                i += 1
        bad("a quoted scalar continued on the next line", number)

    def skip(s: str, i: int) -> int:
        """Index of the first character at or after ``i`` that is not a space or a tab."""
        while i < len(s) and s[i] in " \t":
            i += 1
        return i

    def only_comment(rest: str, number: int) -> None:
        """Accept only whitespace or a ' #' comment after a value; anything else is refused."""
        stripped = rest.strip()
        if stripped and not (stripped.startswith("#") and rest[:1] in " \t"):
            bad("unexpected text after a value", number)

    def flow_node(s: str, i: int, number: int, depth: int) -> tuple[Any, int]:
        """One node of a single-line flow collection; returns (value, next index)."""
        i = skip(s, i)
        if i >= len(s):
            bad("a flow collection continued on the next line", number)
        ch = s[i]
        if ch in "[{":
            if depth > 16:
                bad("flow collections nested too deeply", number)
            return flow_collection(s, i, number, depth + 1)
        if ch in "\"'":
            return quoted(s, i, number)
        if ch in YAML_INDICATORS:
            bad(YAML_INDICATORS[ch], number)
        start = i
        while i < len(s):
            if s[i] in ",]}":
                break
            if s[i] == ":" and (i + 1 >= len(s) or s[i + 1] in " \t,]}"):
                break
            if s[i] == "#" and i > start and s[i - 1] in " \t":
                break
            i += 1
        plain = s[start:i].strip()
        if not plain:
            bad("an empty entry in a flow collection", number)
        return resolve(plain), i

    def flow_collection(s: str, i: int, number: int, depth: int) -> tuple[Any, int]:
        """A flow sequence or mapping that opens at s[i] and closes on this line."""
        is_seq = s[i] == "["
        close = "]" if is_seq else "}"
        out = [] if is_seq else {}
        i += 1
        while True:
            i = skip(s, i)
            if i >= len(s):
                bad("a flow collection continued on the next line", number)
            if s[i] == close:
                return out, i + 1
            if is_seq:
                value, i = flow_node(s, i, number, depth)
                out.append(value)
            else:
                key, i = flow_node(s, i, number, depth)
                if not isinstance(key, str):
                    key = str(key)
                i = skip(s, i)
                if i >= len(s) or s[i] != ":":
                    bad("a flow mapping entry without ':'", number)
                if key in out:
                    die("duplicate key %r in %r" % (key, path))
                value, i = flow_node(s, i + 1, number, depth)
                out[key] = value
            i = skip(s, i)
            if i < len(s) and s[i] == ",":
                i += 1
            elif i >= len(s) or s[i] != close:
                bad("a malformed flow collection", number)

    def inline(rest: str, number: int) -> Any:
        """A value written after 'key:' or '- ' on one line."""
        s = rest.strip()
        if not s or (s.startswith("#") and rest[:1] in " \t"):
            return None
        ch = s[0]
        if ch in "\"'":
            value, end = quoted(s, 0, number)
            only_comment(s[end:], number)
            return value
        if ch in "[{":
            value, end = flow_collection(s, 0, number, 0)
            only_comment(s[end:], number)
            return value
        if ch in YAML_INDICATORS:
            bad(YAML_INDICATORS[ch], number)
        if s.startswith(("- ", "? ")) or s in ("-", "?"):
            bad("a block indicator inside a value", number)
        cut = re.search(r"[ \t]#", s)
        plain = (s[:cut.start()] if cut else s).strip()
        if ": " in plain or plain.endswith(":") or ":\t" in plain:
            bad("a mapping nested on one line or a colon inside a plain scalar", number)
        return resolve(plain)

    def split_key(content: str, number: int) -> tuple[str, str]:
        """(key, remainder) of a 'key: value' line; refuses what is not a plain or quoted key."""
        if content[0] in "\"'":
            key, end = quoted(content, 0, number)
            after = content[end:].lstrip(" \t")
            if not after.startswith(":") or (len(after) > 1 and after[1] not in " \t"):
                bad("a quoted scalar that is not a mapping key", number)
            return key, after[1:]
        if content[0] in YAML_INDICATORS:
            bad(YAML_INDICATORS[content[0]], number)
        if content[0] == "?" and (len(content) == 1 or content[1] in " \t"):
            bad("a complex mapping key", number)
        if content[0] in "[{":
            bad("a flow collection used as a mapping key", number)
        found = re.search(r":(?:[ \t]|$)", content)
        if not found:
            bad("a line that is not 'key: value'", number)
        key = content[:found.start()].strip()
        if not key or re.search(r"[ \t]#", key):
            bad("an empty or commented mapping key", number)
        if key == "<<":
            bad("a merge key", number)
        # From just after the colon, so a comment right after it ('key: # note') keeps its leading
        # space and is recognized as a comment rather than read as the scalar '# note'.
        return key, content[found.start() + 1:]

    if text.startswith("﻿"):
        text = text[1:]
    text = text.replace("\r\n", "\n")
    if "\r" in text or any(ord(c) < 32 and c not in "\t\n" for c in text) or "\x7f" in text:
        bad("a control character")
    lines, seen_marker = [], False
    for number, raw in enumerate(text.split("\n"), 1):
        body = raw.lstrip(" ")
        if not body.strip() or body.lstrip().startswith("#") and body[:1] != "\t":
            continue
        if body[:1] == "\t":
            bad("a tab used for indentation", number)
        indent = len(raw) - len(body)
        content = body.rstrip()
        if content.startswith("%") and indent == 0:
            bad("a directive", number)
        if indent == 0 and (content == "---" or re.match(r"---[ \t]+#", content)):
            if lines or seen_marker:
                bad("more than one document", number)
            seen_marker = True
            continue
        if indent == 0 and (content.startswith(("--- ", "...")) or content == "..."):
            bad("a document marker with content or a document end", number)
        lines.append((number, indent, content))
    if not lines:
        return None
    pos = [0]

    def node(indent: int) -> Any:
        """Parse the block collection (sequence or mapping) that starts at the current line."""
        number, here, content = lines[pos[0]]
        if content == "-" or content.startswith("- "):
            return sequence(here)
        return mapping(here)

    def child(indent: int, number: int) -> Any:
        """The value of an empty 'key:' / '-' entry: a deeper block, or null."""
        if pos[0] < len(lines) and lines[pos[0]][1] > indent:
            return node(lines[pos[0]][1])
        return None

    def sequence(indent: int) -> list[Any]:
        """Parse a block sequence whose '- ' entries sit at ``indent``."""
        items = []
        while pos[0] < len(lines):
            number, here, content = lines[pos[0]]
            if here != indent or not (content == "-" or content.startswith("- ")):
                if here > indent:
                    bad("inconsistent indentation (a wrapped scalar?)", number)
                break
            pos[0] += 1
            rest = content[1:]
            if not rest.strip() or (rest.strip().startswith("#") and rest[:1] in " \t"):
                items.append(child(indent, number))
            else:
                items.append(inline(rest, number))
        return items

    def mapping(indent: int) -> dict[str, Any]:
        """Parse a block mapping whose keys sit at ``indent``; repeated keys are refused."""
        result = {}
        while pos[0] < len(lines):
            number, here, content = lines[pos[0]]
            if here < indent:
                break
            if here > indent:
                bad("inconsistent indentation (a wrapped scalar?)", number)
            if content == "-" or content.startswith("- "):
                bad("a sequence entry where a mapping key was expected", number)
            key, rest = split_key(content, number)
            if key in result:
                die("duplicate key %r in %r (line %d)" % (key, path, number))
            pos[0] += 1
            if not rest.strip() or (rest.strip().startswith("#") and rest[:1] in " \t"):
                if (pos[0] < len(lines) and lines[pos[0]][1] == indent
                        and (lines[pos[0]][2] == "-" or lines[pos[0]][2].startswith("- "))):
                    result[key] = sequence(indent)  # 'key:' followed by a same-indent '- ' list
                else:
                    result[key] = child(indent, number)
            else:
                result[key] = inline(rest, number)
        return result

    first_number, first_indent, first = lines[0]
    if first[0] in "[{" and len(lines) == 1:
        pos[0] = 1
        return inline(first, first_number)
    if len(lines) == 1 and not (first == "-" or first.startswith("- ")) \
            and first[0] not in "\"'" and not re.search(r":(?:[ \t]|$)", first):
        pos[0] = 1
        return inline(first, first_number)  # a bare scalar document
    value = node(first_indent)
    if pos[0] < len(lines):
        bad("content after the end of the document structure", lines[pos[0]][0])
    return value


def js_truthy(value: Any) -> bool:
    """JavaScript truthiness of a parsed value (how the linter tests an option such as noProgress)."""
    if value is None or value is False:
        return False
    if isinstance(value, (int, float)):
        return not (value == 0 or value != value)
    if isinstance(value, str):
        return value != ""
    return True  # true, any list, any mapping (an empty array is truthy in JavaScript)


MODULE_OPTION_KEYS = ("customRules", "markdownItPlugins", "outputFormatters")


def parse_config(text: str, path: str, how: str) -> Any:
    """Parse one staged configuration file: how is 'jsonc', 'yaml' or 'either' (JSONC first, then YAML,
    the order the linter itself tries for .markdownlint.* files and `extends` dependencies)."""
    if how == "yaml":
        return parse_yaml(text, path)
    try:
        return strip_jsonc(text)
    except ValueError as error:
        if how == "jsonc":
            die("cannot parse %r as JSONC (%s)" % (path, error))
    return parse_yaml(text, path)


def options_of(obj: Any, path: str, kind: str) -> dict[str, Any]:
    """The options object of a markdownlint-cli2 file; refuses a wrong shape and any module loading.

    A module-loading key is refused whatever its value: even `customRules: []` or `null` replaces the
    gate's own recorder when the linter merges options (measured on 0.17.2 and 0.24.2), so merely
    ignoring "empty" values would silently remove the gate's evidence.
    """
    if kind == "pkg":
        if not isinstance(obj, dict):
            die("%r must contain a JSON object" % path)
        options, what = obj.get("markdownlint-cli2"), "the markdownlint-cli2 key of %r" % path
    else:
        options, what = obj, repr(path)
    if options is None:
        return {}
    if not isinstance(options, dict):
        die("%s must be an object (a mapping of options)" % what)
    for key in MODULE_OPTION_KEYS:
        if key in options:
            die("staged config %s sets %s (module loading escapes the snapshot); remove it "
                "(the gate-owned recorder is the only allowed custom rule)" % (what, key))
    if js_truthy(options.get("fix")):
        die("staged config %s enables fix; the gate lints a throwaway snapshot, so fixes would never reach "
            "your files. Set fix to false, apply the fixes in your working tree and stage them, then retry"
            % what)
    if js_truthy(options.get("gitignore")):
        die("staged config %s enables gitignore, but the snapshot holds no .gitignore or other ignore "
            "files, so it cannot be honored; set gitignore to false and list the paths in the ignores "
            "option instead" % what)
    return options


def read_config(text: str, path: str, kind: str) -> tuple[dict[str, Any] | None, list[str]]:
    """Parse staged options and collect every rule config's repository-local dependency."""
    if kind == "cli2":
        how = "yaml" if path.endswith(".yaml") else "jsonc"
    elif kind == "pkg":
        how = "jsonc"
    else:
        how = "either"
    obj = parse_config(text, path, how)
    options = None
    configs = [obj]
    if kind in ("cli2", "pkg"):
        options = options_of(obj, path, kind)
        configs = [options.get("config")]
        overrides = options.get("overrides")
        if not js_truthy(overrides):
            overrides = []
        if not isinstance(overrides, list):
            die("overrides in %r must be an array" % path)
        for override in overrides:
            if not isinstance(override, dict):
                die("each override in %r must be an object" % path)
            configs.append(override.get("config"))

    refs = []
    for config in configs:
        if config is None:
            continue
        if not isinstance(config, dict):
            die("config in %r must be an object (a mapping of rules)" % path)
        ref = config.get("extends")
        if js_truthy(ref):
            if not isinstance(ref, str):
                die("extends in %r must be a string" % path)
            refs.append(ref)
    return options, refs


def resolve_extends(config: str, ref: str) -> str:
    """Repository-relative path of an ``extends`` reference; refuses external or escaping ones."""
    if ref == "~" or ref.startswith("~/") or ref.startswith("/") or "\\" in ref or re.match(r"[A-Za-z]:", ref):
        die("extends %r in %r is an external or non-portable path; only repository-local "
            "relative paths are supported" % (ref, config))
    if "\0" in ref:
        die("extends in %r contains a NUL byte" % config)
    target = posixpath.normpath(posixpath.join(posixpath.dirname(config), ref))
    if target == "." or target == ".." or target.startswith("../"):
        die("extends %r in %r points outside the repository snapshot" % (ref, config))
    return target
