#!/usr/bin/env bash
# Cursor Cloud install hook: provision PT runtime and test dependencies.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"

# Parity with orama-system scripts/cursor/cloud-install.sh. Cloud shells may
# start without HOME; this default keeps the ~/.local/bin lookup defined.
HOME="${HOME:-/home/ubuntu}"
export HOME

# Astral CPython 3.13.18. On macOS that patch embeds SQLite 3.53.1; the linux
# gnu build embeds 3.54.1. Both clear the 3.51.3 floor. An older uv catalog
# (0.6.14) does not list this patch and does not refresh itself.
PYTHON_BUNDLE="3.13.18"

uv_supports_bundle() {
  local bin="$1"
  "$bin" python list --managed-python "${PYTHON_BUNDLE}" 2>/dev/null | grep -Fq "${PYTHON_BUNDLE}"
}

UV_BIN=""
if command -v uv >/dev/null 2>&1; then
  UV_BIN="$(command -v uv)"
elif [[ -x "${HOME}/.local/bin/uv" ]]; then
  # Later runs reuse this executable as-is. The hook does not check its
  # provenance or ownership; the Cloud VM is the trust boundary.
  UV_BIN="${HOME}/.local/bin/uv"
fi

if [[ -z "$UV_BIN" ]] || ! uv_supports_bundle "$UV_BIN"; then
  # Default Cursor Cloud images ship python3 without ensurepip / python3-venv.
  # Bootstrap uv via the standalone installer (no venv required).
  # The installer is unpinned and this script does not checksum the download.
  # That is the same trust class as the previous unpinned `pip install uv`.
  # Privileges: the installer writes the uv binary under $HOME/.local/bin.
  # Later steps also write uv's data and cache directories and this repo's
  # .venv; cloud-bootstrap.sh writes $HOME/.cursor. The uv installer step does
  # not escalate. The only escalation in this hook is the `sudo -n` link in
  # publish_on_default_path. The hook does not grant supervisor job authority.
  # Interruption: a killed download can leave an executable at
  # $HOME/.local/bin/uv. The next run reuses that file without a checksum
  # and without resuming the interrupted installer.
  UV_INSTALL_DIR="${HOME}/.local/bin"
  mkdir -p "$UV_INSTALL_DIR"
  curl -fsSL https://astral.sh/uv/install.sh | env \
    UV_INSTALL_DIR="$UV_INSTALL_DIR" \
    UV_NO_MODIFY_PATH=1 \
    sh
  UV_BIN="${UV_INSTALL_DIR}/uv"
fi

# The cloud image PATH includes /usr/local/bin and not $HOME/.local/bin.
# The Code-review-graph MCP server runs `uvx` from that PATH. gbrain is the
# garrytan/gbrain release binary, not a PyPI package. No database is created
# and no embedding model is loaded.
GBRAIN_VERSION="v0.60.809.0"
GBRAIN_SHA256="3bcf86c547f955bd3b38071698702a15f4842ed1dc6e74009c3442c00bcba33c"

# Links a tool into PUBLISH_BIN_DIR (default /usr/local/bin). When that
# directory is not writable, the link is created with `sudo -n` (non-interactive,
# never prompts); if that fails, the hook stops with a message naming the directory.
publish_on_default_path() {
  local name="$1"
  local target="$2"
  local root="${PUBLISH_BIN_DIR:-/usr/local/bin}"
  local dest="${root}/${name}"
  local current="" want=""
  want="$(readlink -f "$target")"
  if [[ -e "$dest" || -L "$dest" ]]; then
    current="$(readlink -f "$dest" 2>/dev/null || true)"
    [[ "$current" == "$want" ]] && return 0
  fi
  mkdir -p "$root"
  if [[ -w "$root" ]]; then
    ln -sfn "$target" "$dest"
  elif ! sudo -n ln -sfn "$target" "$dest" 2>/dev/null; then
    echo "cloud-install: ${root} is not writable and passwordless sudo is unavailable; cannot link ${name} (needs write access to ${root} or sudo -n)" >&2
    return 1
  fi
}

gbrain_is_pinned() {
  local reported
  reported="$("$1" --version 2>/dev/null | awk 'NR==1 { print $2 }')"
  [[ "$reported" == "${GBRAIN_VERSION#v}" ]]
}

install_local_search_tools() {
  local bin_dir gbrain tmp uv_dir
  uv_dir="$(dirname "$(readlink -f "$UV_BIN")")"
  bin_dir="${HOME}/.local/bin"
  mkdir -p "$bin_dir"
  gbrain="${bin_dir}/gbrain"
  if ! [[ -x "$gbrain" ]] || ! gbrain_is_pinned "$gbrain"; then
    tmp="$(mktemp)"
    if ! curl -fsSL -o "$tmp" "https://github.com/garrytan/gbrain/releases/download/${GBRAIN_VERSION}/gbrain-linux-x64" \
      || ! echo "${GBRAIN_SHA256}  ${tmp}" | sha256sum -c - >/dev/null \
      || ! install -m 755 "$tmp" "$gbrain"; then
      rm -f "$tmp"
      echo "cloud-install: gbrain ${GBRAIN_VERSION} download, checksum or install failed" >&2
      return 1
    fi
    rm -f "$tmp"
  fi
  publish_on_default_path uv "${uv_dir}/uv"
  publish_on_default_path uvx "${uv_dir}/uvx"
  publish_on_default_path gbrain "$gbrain"
  # Match the unpinned MCP command `uvx code-review-graph serve`.
  "${uv_dir}/uvx" code-review-graph --version >/dev/null
}

# Cursor base images ship /usr/bin/python3 3.12.3 linked to SQLite 3.45.1.
# private_authority refuses any interpreter below SQLite 3.51.3. A uv 3.12
# patch (3.12.13 embedded 3.50.4) is also below that floor. The selected
# Astral bundle is CPython 3.13.18. On macOS that patch embeds SQLite 3.53.1;
# the linux gnu build of the same patch embeds 3.54.1. Pin the patch, then
# refuse the venv if its linked SQLite is under the floor.
# --system skips a project .venv. --managed-python alone still returns that
# venv when its interpreter is a managed build, so a below-floor 3.13.18
# environment would fail the gate before the replacement below can run.
"$UV_BIN" python install "${PYTHON_BUNDLE}"
BUNDLE_PY="$("$UV_BIN" python find --system --managed-python "${PYTHON_BUNDLE}")"
if ! "$BUNDLE_PY" -c 'import sqlite3; raise SystemExit(0 if sqlite3.sqlite_version_info >= (3, 51, 3) else 1)'; then
  echo "cloud-install: CPython ${PYTHON_BUNDLE} embeds SQLite below 3.51.3" >&2
  exit 1
fi
if [[ -x .venv/bin/python ]] && ! .venv/bin/python -c 'import sqlite3; raise SystemExit(0 if sqlite3.sqlite_version_info >= (3, 51, 3) else 1)'; then
  echo ">>> [cloud-install] replacing .venv: embedded SQLite is below 3.51.3"
  rm -rf .venv
fi
"$UV_BIN" sync --extra dev --frozen --python "${PYTHON_BUNDLE}"
if ! .venv/bin/python -c 'import sqlite3; raise SystemExit(0 if sqlite3.sqlite_version_info >= (3, 51, 3) else 1)'; then
  echo "cloud-install: synced interpreter embeds SQLite below 3.51.3" >&2
  exit 1
fi
install_local_search_tools
.venv/bin/python -m pytest --version
bash scripts/cursor/cloud-bootstrap.sh
