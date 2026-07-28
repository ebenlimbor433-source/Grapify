"""Per-file disk cache for Roslyn parse results.

Each C# file's extracted symbols/edges are serialised to a compact JSON file
in the cache directory so that:

    * Memory peaks at ~1 file's records rather than all files at once.
    * A crash mid-parse only loses the un-cached files (not the entire run).
    * Future ``--update`` runs can skip files whose source is unchanged.

Cache files are named ``<hash>.json`` where *hash* is the hex digest of
``(resolved_abs_path, source_content_hash)``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
from pathlib import Path

from graphify.csharp_deep.records import FileResult

_LOG = logging.getLogger(__name__)


def cache_dir() -> Path:
    """Return the cache directory, creating it if necessary."""
    import os
    env = os.environ.get("GRAPHIFY_OUT", "")
    base = Path(env) if env else Path("graphify-out")
    cd = base / "roslyn_cache"
    cd.mkdir(parents=True, exist_ok=True)
    return cd


def cache_key(file_path: str) -> str:
    """Stable hex digest of the file identity."""
    h = hashlib.sha256()
    h.update(Path(file_path).resolve().as_posix().encode())
    h.update(b"\x00")
    # Include source content so edits invalidate cache
    try:
        h.update(Path(file_path).read_bytes())
    except Exception:
        # File may be locked (MSBuild) or have special permissions;
        # fall back to mtime for generated files
        try:
            mtime = Path(file_path).stat().st_mtime
            h.update(str(mtime).encode())
        except Exception:
            pass
    return h.hexdigest()[:16]


def cache_path(file_path: str) -> Path | None:
    """Full path of the cache file, or None if no cache dir."""
    try:
        cd = cache_dir()
        return cd / f"{cache_key(file_path)}.json"
    except Exception:
        _LOG.warning("csharp-deep cache: cannot create cache path for %s", Path(file_path).name)
        return None


def write(result: FileResult) -> None:
    """Serialise a FileResult to its cache file. Fails silently."""
    cp = cache_path(result.path)
    if cp is None:
        return
    try:
        payload = json.dumps(result.to_dict(), ensure_ascii=False, separators=(",", ":"))
        tmp = cp.with_suffix(".tmp")
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(cp)
    except Exception as e:
        _LOG.warning("csharp-deep cache: failed to write %s: %s", Path(result.path).name, e)


def load(file_path: str) -> FileResult | None:
    """Load a cached FileResult, or None if absent/corrupt."""
    cp = cache_path(file_path)
    if cp is None or not cp.is_file():
        return None
    try:
        payload = json.loads(cp.read_text(encoding="utf-8"))
        return FileResult.from_dict(payload)
    except Exception:
        return None


def exists(file_path: str) -> bool:
    """True if this file has a valid cache entry."""
    try:
        cp = cache_path(file_path)
        return cp is not None and cp.is_file()
    except Exception:
        return False


def clear() -> None:
    """Remove the entire cache directory (called after successful merge)."""
    cd = cache_dir()
    if cd is not None and cd.exists():
        try:
            shutil.rmtree(cd, ignore_errors=True)
        except Exception:
            pass