#!/usr/bin/env bash
# =============================================================================
#  build_wheel.sh - One-shot: clean, build, and verify the graphify wheel.
#
#  Produces dist/graphifyy-<version>-py3-none-any.whl and checks it actually
#  contains the cpp_deep package + the [cpp] extra before declaring success.
#
#  Usage:  ./build_wheel.sh
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
PY="${PYTHON:-python}"

echo "[1/4] Cleaning old build artifacts..."
rm -rf dist/ build/ ./*.egg-info graphify/*.egg-info 2>/dev/null || true

echo "[2/4] Ensuring the 'build' backend is available..."
if ! "$PY" -c "import build" >/dev/null 2>&1; then
  if command -v uv >/dev/null 2>&1; then
    uv pip install build -q
  else
    "$PY" -m pip install build -q
  fi
fi

echo "[3/4] Building wheel..."
"$PY" -m build --wheel

echo "[4/4] Verifying wheel contents..."
"$PY" - <<'PYEOF'
import glob, os, sys, zipfile

whls = sorted(glob.glob("dist/graphifyy-*.whl"))
if not whls:
    print("  [ERROR] no wheel produced in dist/", file=sys.stderr); sys.exit(1)
whl = whls[-1]
zf = zipfile.ZipFile(whl)
names = zf.namelist()

cpp = [n for n in names if n.startswith("graphify/cpp_deep/") and n.endswith(".py")]
meta = zf.read([n for n in names if n.endswith("METADATA")][0]).decode("utf-8", "replace")
skills = [n for n in names if n.endswith("skill.md") or "/skills/" in n]

ok = True
def check(label, cond, detail=""):
    global ok
    mark = "OK " if cond else "FAIL"
    if not cond: ok = False
    print(f"  [{mark}] {label}{(' - ' + detail) if detail else ''}")

check(f"wheel present ({os.path.basename(whl)}, {os.path.getsize(whl)//1024} KB)", True)
check("cpp_deep modules bundled", len(cpp) >= 10, f"{len(cpp)} .py files")
check("[cpp] extra -> libclang", "libclang" in meta)
check("skill docs bundled", len(skills) >= 1, f"{len(skills)} files")
check("cpp-deep resolver present", "graphify/cpp_deep/resolver.py" in names)

if not ok:
    print("\n  Wheel is INCOMPLETE - do not distribute.", file=sys.stderr); sys.exit(1)
print(f"\n[DONE] {whl}")
print("  Copy this wheel + install.sh/install.bat to the target machine.")
PYEOF
