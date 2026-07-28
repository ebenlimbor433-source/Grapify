"""Per-TU disk cache for libclang parse results.

Each translation unit's extracted symbols/calls/macros are serialised to a
compact JSON file in the cache directory so that:

  * Memory peaks at ~1 TU's records rather than all TUs at once.
  * A crash mid-parse only loses the un-cached TUs (not the entire run).
  * Future ``--update`` runs can skip TUs whose source + compile flags are
    unchanged (hash-based key).

Cache files are named ``<hash>.json`` where *hash* is the hex digest of
``(resolved_abs_path, flags_string)`` so the same file compiled with the same
flags always maps to the same cache entry.

The cache directory lives at ``<graphify-out>/clang_cache/`` and is emptied on
a clean build (successful completion of the whole pass).
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
from pathlib import Path

from graphify.cpp_deep.records import TUResult

_LOG = logging.getLogger(__name__)


def cache_dir() -> Path | None:
    """Return the cache directory, creating it if necessary.

    Reads ``GRAPHIFY_OUT`` (the ``--out`` flag) then falls back to
    ``graphify-out/`` under CWD, mirroring the status-file convention.
    """
    import os
    env = os.environ.get("GRAPHIFY_OUT", "").strip()
    base = Path(env) if env else Path("graphify-out")
    cd = base / "clang_cache"
    cd.mkdir(parents=True, exist_ok=True)
    return cd


def cache_key(tu_path: str, args: list[str]) -> str:
    """Stable hex digest of the TU identity so same file + flags → same cache."""
    h = hashlib.sha256()
    h.update(Path(tu_path).resolve().as_posix().encode())
    h.update(b"\x00")
    # Preserve flag order — some flags like -include are order-dependent.
    h.update(" ".join(args).encode())
    h.update(b"\x00")
    # Include source-file content so editing the file invalidates the cache.
    try:
        h.update(Path(tu_path).read_bytes())
    except Exception:
        pass
    return h.hexdigest()[:16]


def cache_path(tu_path: str, args: list[str]) -> Path | None:
    """Full path of the cache file for this TU, or None if no cache dir."""
    cd = cache_dir()
    if cd is None:
        return None
    return cd / f"{cache_key(tu_path, args)}.json"


def write(result: TUResult, args: list[str]) -> None:
    """Serialise a TUResult to its cache file. Fails silently (best-effort)."""
    cp = cache_path(result.path, args)
    if cp is None:
        return
    try:
        payload = json.dumps(result.to_dict(), ensure_ascii=False, separators=(",", ":"))
        # Atomic: write .tmp then rename so no half-written file survives a crash.
        tmp = cp.with_suffix(".tmp")
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(cp)
    except Exception:
        _LOG.warning("cpp-deep cache: failed to write %s", Path(result.path).name)


def load(tu_path: str, args: list[str]) -> TUResult | None:
    """Load a cached TUResult, or None if the file is absent/corrupt."""
    cp = cache_path(tu_path, args)
    if cp is None or not cp.is_file():
        return None
    try:
        payload = json.loads(cp.read_text(encoding="utf-8"))
        return TUResult.from_dict(payload)
    except Exception:
        return None


def exists(tu_path: str, args: list[str]) -> bool:
    """True if this TU has a valid cache file."""
    try:
        cp = cache_path(tu_path, args)
        return cp is not None and cp.is_file()
    except Exception:
        return False


# FIXME: this function is currently unused (dead code). If resurrected, convert
# to a generator (yield instead of accumulating) so memory stays bounded as the
# docstring claims. Otherwise delete.
def load_all(unit_paths: list[str], args: list[str]) -> list[TUResult]:
    """Stream-load all cached TUResults in batch order.

    Each file is loaded and immediately yielded so memory holds at most one
    deserialised TUResult at a time.
    """
    results: list[TUResult] = []
    for path in unit_paths:
        r = load(path, args)
        if r is not None:
            results.append(r)
        else:
            _LOG.warning("cpp-deep cache: missing entry for %s", Path(path).name)
    return results


def clear() -> None:
    """Remove the entire cache directory (called after a successful merge)."""
    cd = cache_dir()
    if cd is not None and cd.exists():
        try:
            shutil.rmtree(cd, ignore_errors=True)
        except Exception:
            pass
