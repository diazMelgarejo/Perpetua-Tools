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
  # .venv; cloud-bootstrap.sh writes $HOME/.cursor. The hook does not escalate
  # and does not grant supervisor job authority.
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
.venv/bin/python -m pytest --version
bash scripts/cursor/cloud-bootstrap.sh
