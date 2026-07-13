"""Stage orchestration for the deep C/C++ pass.

Runs as a registered ``LanguageResolver`` (see ``resolver.py``), so its inputs are
``(per_file, all_nodes, all_edges)`` — the tree-sitter baseline graph, mutated in
place. It has no direct access to the scan paths/root, but at resolver time (before
extract() relativizes them) node ``source_file`` fields are still ABSOLUTE, so we
reconstruct the C/C++ translation-unit set and the scan root from the baseline nodes.

Flow:
  1. Collect C/C++ source files + infer the scan root from baseline node source_files.
  2. compile_db: obtain per-TU compile flags + owning module.
  3. clang_index: parse each TU into symbol/call/macro records (PARALLEL).
  4. merge: fold records into all_nodes/all_edges (dedup by aligned id, add precise
     EXTRACTED cross-module calls, prune superseded INFERRED calls, add macro nodes).

Any failure raises out to ``resolver.resolve_cpp_deep`` which keeps the baseline.
"""
from __future__ import annotations

import gc
import json as _json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

_LOG = logging.getLogger(__name__)

_CPP_TU_SUFFIXES = {".c", ".cpp", ".cc", ".cxx", ".cu"}
_CPP_ANY_SUFFIXES = _CPP_TU_SUFFIXES | {".h", ".hpp", ".hh", ".hxx", ".cuh"}


def _status_file() -> Path | None:
    """Locate the graphify output directory for the progress status file."""
    env = os.environ.get("GRAPHIFY_OUT", "").strip()
    base = Path(env) if env else Path("graphify-out")
    base.mkdir(parents=True, exist_ok=True)
    return base / ".cpp_deep_status.json"


def _write_status(phase: str, total: int, completed: int, current: str,
                  elapsed_s: float, workers: int, avg_s_per_tu: float = 0.0) -> None:
    """Atomically write a progress status file. Fails silently on any error."""
    try:
        sf = _status_file()
        if sf is None:
            return
        est = 0.0
        if completed > 0 and avg_s_per_tu > 0:
            est = (total - completed) * avg_s_per_tu
        payload = _json.dumps({
            "phase": phase,
            "total": total,
            "completed": completed,
            "current": current,
            "elapsed_s": round(elapsed_s, 1),
            "workers": workers,
            "avg_s_per_tu": round(avg_s_per_tu, 2),
            "est_remaining_s": round(est, 1),
        }, ensure_ascii=False)
        tmp = sf.with_suffix(".tmp")
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(sf)
    except Exception:
        pass  # status file is best-effort; never block the parse on it


def _ensure_logging() -> None:
    """Guarantee that cpp-deep progress messages reach a log file and stderr.

    Python's root logger defaults to WARNING — all INFO messages are silently
    dropped without a configured handler. This function is called as the very
    first thing inside run_pipeline() so progress is ALWAYS visible, regardless
    of how graphify CLI / the skill / programmatic extract() was invoked.

    Idempotent: if handlers already exist, nothing is added.
    """
    root_logger = logging.getLogger("graphify.cpp_deep")
    if root_logger.handlers:
        return  # already configured (e.g. by __main__.py)

    root_logger.setLevel(logging.INFO)
    root_logger.propagate = False

    # stderr (direct terminal use)
    sh = logging.StreamHandler(sys.stderr)
    sh.setLevel(logging.INFO)
    sh.setFormatter(logging.Formatter("[graphify cpp-deep] %(message)s"))
    root_logger.addHandler(sh)

    # log file (survives stdout/stderr capture by host processes)
    try:
        _out = Path(os.environ.get("GRAPHIFY_OUT", "").strip() or "graphify-out")
        _out.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(str(_out / "cpp_deep.log"), encoding="utf-8")
        fh.setLevel(logging.INFO)
        fh.setFormatter(logging.Formatter("[graphify cpp-deep] %(message)s"))
        if hasattr(fh.stream, "reconfigure"):
            fh.stream.reconfigure(line_buffering=True)
        root_logger.addHandler(fh)
    except Exception:
        pass  # file handler is best-effort; stderr is the fallback


def run_pipeline(per_file: list[dict], all_nodes: list[dict], all_edges: list[dict]) -> None:
    """Enhance the graph in place with the libclang-derived C/C++ semantics."""
    _ensure_logging()

    from graphify.cpp_deep.compile_db import obtain_compile_units
    from graphify.cpp_deep.clang_index import parse_translation_unit
    from graphify.cpp_deep.merge import merge_into_graph

    cpp_files, root = _collect_cpp_files(all_nodes)

    # Honour .graphifyignore (+ .gitignore): clang may discover symbols inside
    # headers that the user marked as ignored (e.g. generated .ph.h, precompiled
    # headers). We filter BEFORE the TU list is built so ignored directories
    # don't even enter the parse queue.
    ignore_patterns = _load_ignore_patterns(root)
    if ignore_patterns:
        before = len(cpp_files)
        cpp_files = [f for f in cpp_files if not _is_ignored_path(f, root, ignore_patterns)]
        skipped_ignored = before - len(cpp_files)
        if skipped_ignored:
            _LOG.info("cpp-deep: skipped %d file(s) matching .graphifyignore", skipped_ignored)

    if not cpp_files:
        _LOG.info("cpp-deep: no C/C++ source files found in baseline; nothing to do")
        _write_status("skipped", 0, 0, "no C/C++ source files in corpus", 0, 0, 0)
        return

    tu_files = [p for p in cpp_files if p.suffix.lower() in _CPP_TU_SUFFIXES]
    if not tu_files:
        _LOG.info("cpp-deep: only headers present (%d header files), no translation units to parse",
                   len(cpp_files))
        _write_status("skipped", 0, 0, "only headers, no .c/.cpp files", 0, 0, 0)
        return

    compile_db = os.environ.get("GRAPHIFY_CPP_COMPILE_DB", "").strip() or None
    units = obtain_compile_units(tu_files, root, compile_db=compile_db)
    if not units:
        _LOG.warning("cpp-deep: no compile units resolved (%d C/C++ files found); keeping tree-sitter baseline",
                      len(tu_files))
        _write_status("skipped", len(tu_files), 0, "no compile units resolved", 0, 0, 0)
        return

    _LOG.info("cpp-deep: %d translation units to parse", len(units))

    # Map resolved abs source path -> baseline SYMBOL STEM (for symbol ids) and ->
    # baseline FILE-NODE id (for `contains` parents), so cpp_deep ids key off exactly
    # what the tree-sitter baseline produced — the header-dedup correctness hinge,
    # robust to whatever cache_root the baseline ran with.
    stem_map = _baseline_file_ids(all_nodes)
    file_id_map = _baseline_file_node_ids(all_nodes)

    def _stem_of(abs_path: Path) -> str:
        rp = abs_path.resolve()
        return stem_map.get(rp) or stem_map.get(rp.with_suffix("")) or ""

    def _file_id_of(abs_path: Path) -> str:
        rp = abs_path.resolve()
        return file_id_map.get(rp, "")

    # ── parallel libclang parse ──────────────────────────────────────────
    # libclang parse is I/O-bound native code (.parse calls release the GIL), so
    # ThreadPoolExecutor gives near-linear speedup. Default to min(cpu_count, 4)
    # since too many concurrent parses can thrash memory on header-heavy projects.
    # Honour GRAPHIFY_CPP_WORKERS (--cpp-workers flag) if set.
    max_w = int(os.environ.get("GRAPHIFY_CPP_WORKERS", "0") or "0")
    if max_w <= 0:
        cpu = os.cpu_count() or 1
        max_w = min(cpu, 4)
    workers = min(max_w, len(units))

    # Build an ignore-filter callback for clang's _in_corpus: prevents recording
    # symbols discovered in user-ignored headers (generated .ph.h, precompiled, etc.)
    def _ignore_filter(abs_path: Path) -> bool:
        return _is_ignored_path(abs_path, root, ignore_patterns) if ignore_patterns else False

    def _parse_and_cache(unit):
        """Worker: parse one TU, write its result to disk cache, return metadata only.
        Skips the expensive libclang parse if a valid cache file already exists (crash
        recovery / re-run)."""
        from graphify.cpp_deep.cache import exists as _cache_exists, write as _cache_write
        t0 = time.perf_counter()
        if _cache_exists(str(unit.path), unit.args):
            elapsed = 0.0
            diags: list[str] = []
            return unit, diags, elapsed, True
        res = parse_translation_unit(unit, root, stem_of=_stem_of, file_id_of=_file_id_of,
                                      ignore_filter=_ignore_filter)
        elapsed = time.perf_counter() - t0
        _cache_write(res, unit.args)
        return unit, res.diagnostics, elapsed, False

    _GC_INTERVAL = 20  # force GC every N TUs to reclaim disposed libclang native memory

    def _maybe_gc() -> None:
        gc.collect()

    parse_errors = 0
    cache_hits = 0
    started = time.perf_counter()
    _write_status("parsing", len(units), 0, "", 0, workers)

    if workers > 1 and len(units) > 1:
        _LOG.info("cpp-deep: parsing %d TUs with %d workers (parallel)", len(units), workers)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_to_idx = {pool.submit(_parse_and_cache, u): i for i, u in enumerate(units)}
            done_count = 0
            for future in as_completed(future_to_idx):
                unit, diags, elapsed, cached = future.result()
                done_count += 1
                if cached:
                    cache_hits += 1
                total = len(units)
                avg = (time.perf_counter() - started) / max(done_count, 1)
                if done_count % max(total // 20, 5) == 0 or elapsed > 30:
                    tag = " (cached)" if cached else (" - SLOW" if elapsed > 30 else "")
                    _LOG.info(
                        "cpp-deep: [%d/%d] %s (%.1fs)%s",
                        done_count, total, unit.path.name, elapsed, tag,
                    )
                _write_status("parsing", total, done_count, unit.path.name,
                              time.perf_counter() - started, workers, avg)
                if diags:
                    parse_errors += 1
                if done_count % _GC_INTERVAL == 0:
                    _maybe_gc()
        _maybe_gc()
    else:
        _LOG.info("cpp-deep: parsing %d TUs sequentially (single worker)", len(units))
        for i, unit in enumerate(units):
            unit, diags, elapsed, cached = _parse_and_cache(unit)
            if cached:
                cache_hits += 1
            total = len(units)
            avg = (time.perf_counter() - started) / max(i + 1, 1)
            if (i + 1) % max(total // 20, 5) == 0 or elapsed > 30:
                tag = " (cached)" if cached else (" - SLOW" if elapsed > 30 else "")
                _LOG.info(
                    "cpp-deep: [%d/%d] %s (%.1fs)%s",
                    i + 1, total, unit.path.name, elapsed, tag,
                )
            _write_status("parsing", total, i + 1, unit.path.name,
                          time.perf_counter() - started, workers, avg)
            if diags:
                parse_errors += 1
            if (i + 1) % _GC_INTERVAL == 0:
                _maybe_gc()
        _maybe_gc()

    fresh = len(units) - cache_hits
    total_elapsed = time.perf_counter() - started
    _LOG.info(
        "cpp-deep: %d/%d TUs parsed (fresh), %d cached, %.1fs total (%.1f s/TU avg, %d with diagnostics)",
        fresh, len(units), cache_hits,
        total_elapsed,
        total_elapsed / max(fresh, 1) if fresh else 0.0,
        parse_errors,
    )
    _write_status("parsing_done", len(units), len(units), "",
                  total_elapsed, workers,
                  total_elapsed / max(len(units), 1))

    # ── load cached results & merge ──────────────────────────────────────
    # All TUResults are deserialised at once for the merge phase. Each is
    # ~100 KB of Python records (not the native TU which is already disposed),
    # so 812 TUs ≈ 80 MB — a small fraction of the original multi-GB footprint.
    # One-shot loading preserves USR-based dedup across all TUs.
    _write_status("merging", len(units), len(units), "",
                  time.perf_counter() - started, workers,
                  total_elapsed / max(len(units), 1))
    from graphify.cpp_deep.cache import load as _cache_load
    _LOG.info("cpp-deep: loading %d cached results for merge...", len(units))
    results = []
    cache_misses = 0
    for unit in units:
        r = _cache_load(str(unit.path), unit.args)
        if r is not None:
            results.append(r)
        else:
            cache_misses += 1
            _LOG.error("cpp-deep: cache miss for %s — TU will be ABSENT from graph", unit.path.name)
    if cache_misses:
        _LOG.error("cpp-deep: %d cache misses — %d TUs are MISSING from the graph", cache_misses, cache_misses)
    stats = merge_into_graph(results, all_nodes, all_edges)
    _LOG.info("cpp-deep merge: %s", stats)

    # Remove status file only (cache is preserved for incremental --update).
    try:
        sf = _status_file()
        if sf is not None and sf.exists():
            sf.unlink(missing_ok=True)
    except Exception:
        pass


def _baseline_file_ids(all_nodes: list[dict]) -> dict[Path, str]:
    """Map resolved abs source path -> baseline SYMBOL STEM for that file.

    cpp_deep must key its symbol ids off the SAME stem the tree-sitter baseline used
    (``make_id(_file_stem(path), name)``) or a symbol splits into two nodes. The
    file-node id is NOT a reliable source for that stem: depending on cache_root it
    can be ``make_id(abs_path)`` or a doubled relativized form, and neither equals
    ``make_id(_file_stem(path))``.

    Instead we recover the stem from the baseline's own SYMBOL nodes: a function node
    has id ``make_id(stem, name)`` and label ``name()``. Stripping the normalized
    ``_<name>`` suffix from the id yields exactly the stem, whatever root the baseline
    used. We take the first symbol per file; all symbols in a file share the stem.
    """
    from graphify.ids import normalize_id

    out: dict[Path, str] = {}
    for n in all_nodes:
        if not isinstance(n, dict):
            continue
        sf = n.get("source_file")
        nid = n.get("id")
        label = n.get("label")
        if not sf or not nid or not label:
            continue
        p = Path(str(sf))
        if p.suffix.lower() not in _CPP_ANY_SUFFIXES:
            continue
        try:
            key = p.resolve()
        except Exception:
            continue
        if key in out:
            continue
        if not (isinstance(label, str) and label.endswith("()")):
            continue
        # Skip method nodes (label starts with ".") — their id contains an
        # extra class-name segment (make_id(stem, "Foo", "bar")) that we cannot
        # strip cleanly. File-level free functions give us the correct stem.
        if label.startswith("."):
            continue
        name = label[:-2]
        if not name:
            continue
        suffix = "_" + normalize_id(name)
        sid = str(nid)
        if sid.endswith(suffix):
            stem = sid[: -len(suffix)]
            out[key] = stem
            # Extension-dropped alias so a header declaration resolves to the same
            # stem as its sibling source definition (baseline collapses Foo.h/Foo.c).
            out.setdefault(key.with_suffix(""), stem)
    return out


def _baseline_file_node_ids(all_nodes: list[dict]) -> dict[Path, str]:
    """Map resolved abs source path -> baseline FILE-NODE id (label == basename)."""
    out: dict[Path, str] = {}
    for n in all_nodes:
        if not isinstance(n, dict):
            continue
        sf = n.get("source_file")
        nid = n.get("id")
        if not sf or not nid or n.get("label") != Path(str(sf)).name:
            continue
        p = Path(str(sf))
        if p.suffix.lower() not in _CPP_ANY_SUFFIXES:
            continue
        try:
            out[p.resolve()] = str(nid)
        except Exception:
            continue
    return out


def _collect_cpp_files(all_nodes: list[dict]) -> tuple[list[Path], Path]:
    """Return (unique C/C++ file paths, inferred scan root) from baseline nodes.

    At resolver time source_file is absolute; we take the set of C/C++ source files
    and infer the root as their longest common directory prefix (matching how
    extract() itself infers the cache root).
    """
    files: set[Path] = set()
    for n in all_nodes:
        if not isinstance(n, dict):
            continue
        sf = n.get("source_file")
        if not sf:
            continue
        p = Path(str(sf))
        if p.suffix.lower() in _CPP_ANY_SUFFIXES and p.is_absolute() and p.is_file():
            files.add(p.resolve())

    if not files:
        return [], Path(".")

    root = _common_root(files)
    return sorted(files), root


def _common_root(files: set[Path]) -> Path:
    """Longest common directory prefix of the given files."""
    parts_lists = [list(f.parts) for f in files]
    common: list[str] = []
    for tup in zip(*parts_lists):
        if len(set(tup)) == 1:
            common.append(tup[0])
        else:
            break
    if not common:
        return Path(next(iter(files)).anchor or ".")
    root = Path(*common)
    return root if root.is_dir() else root.parent


def _load_ignore_patterns(root: Path) -> list[tuple[Path, str]]:
    """Load .graphifyignore + .gitignore patterns, matching graphify's detect.py."""
    try:
        from graphify.detect import _load_graphifyignore
        return _load_graphifyignore(root)
    except Exception:
        return []


def _is_ignored_path(path: Path, root: Path,
                     patterns: list[tuple[Path, str]]) -> bool:
    """Check if a path matches any ignore pattern, reusing graphify's logic."""
    try:
        from graphify.detect import _is_ignored
        return _is_ignored(path, root, patterns)
    except Exception:
        return False