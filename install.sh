#!/usr/bin/env bash
# =============================================================================
#  install.sh - Install graphify 0.9.8 (with cpp-deep) from the bundled wheel.
#               Auto-detects uv vs pip and uses the right command.
#
#  Usage:
#    ./install.sh                 Install from the wheel next to this script.
#    ./install.sh MIRROR_URL      Also pass a pip index URL (internal mirror).
#
#  Examples:
#    ./install.sh
#    ./install.sh http://af.hikvision.com.cn/artifactory/api/pypi/pypi/simple/
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
MIRROR="${1:-}"
PY="${PYTHON:-python}"

# --- detect installer: uv pip (pip-compat mode) or plain pip ---
INSTALL_CMD=("$PY" -m pip)
UNINSTALL_CMD=("$PY" -m pip uninstall graphifyy -y)
if command -v uv >/dev/null 2>&1 && uv --version >/dev/null 2>&1; then
  echo "[info] uv detected ($(uv --version 2>&1 | head -1)) - using uv pip install."
  INSTALL_CMD=(uv pip install)
  UNINSTALL_CMD=(uv pip uninstall graphifyy --quiet)
fi

# --- locate the wheel (prefer dist/, else script dir) ---
WHEEL="$(ls -1 "$SCRIPT_DIR"/dist/graphifyy-*.whl 2>/dev/null | head -1 || true)"
[ -z "$WHEEL" ] && WHEEL="$(ls -1 "$SCRIPT_DIR"/graphifyy-*.whl 2>/dev/null | head -1 || true)"
if [ -z "$WHEEL" ]; then
  echo "[ERROR] No graphifyy-*.whl found next to this script or in dist/." >&2
  echo "        Build it first:  ./build_wheel.sh" >&2
  exit 1
fi
echo "[1/4] Wheel: $WHEEL"

# --- build index args if a mirror was given ---
IDX=()
if [ -n "$MIRROR" ]; then
  HOST="$(printf '%s' "$MIRROR" | sed -E 's#^https?://([^/]+).*#\1#')"
  IDX=(--index-url "$MIRROR" --trusted-host "$HOST")
  echo "[info] Using mirror: $MIRROR (trusted-host $HOST)"
fi

# --- remove any old public build so imports resolve to this one ---
echo "[2/4] Removing any previously installed graphifyy..."
"$PY" -m pip uninstall graphifyy -y >/dev/null 2>&1 || true
uv tool uninstall graphifyy >/dev/null 2>&1 || true   # uv tool-installed path

# --- install the wheel ---
# --force-reinstall / --reinstall ensures extras (libclang) are processed even if a
# graphify is already present (a stale install short-circuits the resolver).
case "${INSTALL_CMD[0]}" in
  uv)
    # uv pip install uses --reinstall (not --force-reinstall) + local wheel with extras.
    echo "[3/4] Installing graphify with [cpp] extra (uv pip)..."
    if ! uv pip install --reinstall "${WHEEL}[cpp]" "${IDX[@]}" 2>&1; then
      echo "[WARN] Install with [cpp] failed (libclang may be unavailable)." >&2
      echo "       Retrying core-only (C/C++ deep pass falls back to tree-sitter)..." >&2
      uv pip install --reinstall "$WHEEL" "${IDX[@]}"
    fi
    ;;
  *)
    echo "[3/4] Installing graphify with [cpp] extra (pip)..."
    if ! "$PY" -m pip install --force-reinstall "${WHEEL}[cpp]" "${IDX[@]}"; then
      echo "[WARN] Install with [cpp] failed (libclang may be unavailable)." >&2
      echo "       Retrying core-only (C/C++ deep pass falls back to tree-sitter)..." >&2
      "$PY" -m pip install --force-reinstall "$WHEEL" "${IDX[@]}"
    fi
    ;;
esac

# --- verify + sync skill docs ---
echo "[4/4] Verifying..."
"$PY" -c "import graphify.cpp_deep, graphify; print('  graphify at:', graphify.__file__)"
VER="$(graphify --version 2>/dev/null || echo '?')"
echo "  version: $VER"
"$PY" -c "import graphify.cpp_deep as c; ok,d=c.libclang_status(); print('  libclang:', 'AVAILABLE' if ok else 'MISSING -> tree-sitter fallback ('+d+')')"

echo "  Syncing skill docs (graphify install)..."
graphify install >/dev/null 2>&1 || true

echo
echo "[DONE] Installed. Try:  graphify extract <path> --cpp-deep"
