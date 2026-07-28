"""Stage orchestration for the deep C# pass.

Runs as a registered ``LanguageResolver`` (see ``resolver.py``), so its inputs are
``(per_file, all_nodes, all_edges)`` — the tree-sitter baseline graph, mutated in
place. It reconstructs the C# file set and scan root from the baseline nodes.

Flow:
    1. Collect C# source files + infer scan root from baseline node source_files.
    2. roslyn_index: parse each file into symbol/call records (PARALLEL).
    3. merge: fold records into all_nodes/all_edges (dedup by aligned id).

Any failure raises out to ``resolver.resolve_csharp_deep`` which keeps the baseline.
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

_CSHARP_SUFFIXES = {".cs", ".csx"}


def _find_csproj_files(source_root: Path,
                       ignore_patterns: list | None = None) -> list[Path]:
    """Find ALL .csproj files under the project scan root.

    The source_root from _collect_csharp_files is the deepest common parent
    of all .cs files — too deep for .csproj discovery. We detect the actual
    scan root by looking for .graphify_root or graphify-out, then search
    recursively from there.
    """
    # Find the real scan root: walk up until we find graphify-out or .graphify_root
    current = source_root.resolve()
    scan_root = current
    for _ in range(12):
        if (current / "graphify-out").is_dir() or (current / ".graphify_root").exists():
            scan_root = current
            break
        parent = current.parent
        if parent == current:
            break
        current = parent

    proj_set = set()
    for proj in scan_root.rglob("*.csproj"):
        rp = proj.resolve()
        if "/obj/" in str(rp) or "/bin/" in str(rp):
            continue
        if ignore_patterns and _is_ignored_path(rp, scan_root, ignore_patterns):
            continue
        proj_set.add(rp)
    return sorted(proj_set)


def _status_file() -> Path:
    """Locate the graphify output directory for the progress status file."""
    env = os.environ.get("GRAPHIFY_OUT", "").strip()
    base = Path(env) if env else Path("graphify-out")
    base.mkdir(parents=True, exist_ok=True)
    return base / ".csharp_deep_status.json"


def _write_status(phase: str, total: int, completed: int, current: str,
                  elapsed_s: float, workers: int, avg_s_per_file: float = 0.0) -> None:
    """Atomically write a progress status file."""
    try:
        sf = _status_file()
        if sf is None:
            return
        est = 0.0
        if completed > 0 and avg_s_per_file > 0:
            est = (total - completed) * avg_s_per_file
        payload = _json.dumps({
            "phase": phase,
            "total": total,
            "completed": completed,
            "current": current,
            "elapsed_s": round(elapsed_s, 1),
            "workers": workers,
            "avg_s_per_file": round(avg_s_per_file, 2),
            "est_remaining_s": round(est, 1),
        }, ensure_ascii=False)
        tmp = sf.with_suffix(".tmp")
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(sf)
    except Exception:
        _LOG.debug("Failed to write status file", exc_info=True)


def _ensure_logging() -> None:
    """Guarantee that csharp-deep progress messages reach a log file and stderr."""
    root_logger = logging.getLogger("graphify.csharp_deep")
    if root_logger.handlers:
        return

    root_logger.setLevel(logging.INFO)
    root_logger.propagate = False

    sh = logging.StreamHandler(sys.stderr)
    sh.setLevel(logging.INFO)
    sh.setFormatter(logging.Formatter("[graphify csharp-deep] %(message)s"))
    root_logger.addHandler(sh)

    try:
        _out = Path(os.environ.get("GRAPHIFY_OUT", "").strip() or "graphify-out")
        _out.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(str(_out / "csharp_deep.log"), encoding="utf-8")
        fh.setLevel(logging.INFO)
        fh.setFormatter(logging.Formatter("[graphify csharp-deep] %(message)s"))
        if hasattr(fh.stream, "reconfigure"):
            fh.stream.reconfigure(line_buffering=True)
        root_logger.addHandler(fh)
    except Exception:
        _LOG.debug("Failed to create log file handler", exc_info=True)


def _collect_csharp_files(all_nodes: list[dict]) -> tuple[list[Path], Path]:
    """Collect C# source files and infer scan root from baseline nodes.

    Deduplicates files: multiple .csproj may reference the same .cs file
    (shared source), so we resolve each path and keep only unique entries.
    """
    files: set[Path] = set()
    roots = set()
    for node in all_nodes:
        sf = node.get("source_file")
        if not sf or not isinstance(sf, str):
            continue
        p = Path(sf)
        if p.suffix.lower() in _CSHARP_SUFFIXES and p.is_absolute() and p.is_file():
            files.add(p.resolve())
            roots.add(p.parent)

    # Pick the deepest common root
    root = Path.cwd()
    if roots:
        root = max(roots, key=lambda p: len(p.parts))
    return sorted(files), root


def _baseline_file_ids(all_nodes: list[dict]) -> dict[Path, str]:
    """Map resolved source paths to baseline file-node IDs."""
    mapping = {}
    for node in all_nodes:
        sf = node.get("source_file")
        if not sf:
            continue
        nid = node.get("id")
        if nid and isinstance(nid, str) and sf.endswith(".cs"):
            mapping[Path(sf).resolve()] = nid
    return mapping


def _baseline_file_stems(all_nodes: list[dict]) -> dict[Path, str]:
    """Map resolved source paths to baseline file stems (for symbol ID alignment)."""
    mapping = {}
    for node in all_nodes:
        sf = node.get("source_file")
        if not sf or not sf.endswith(".cs"):
            continue
        nid = node.get("id", "")
        if nid:
            # Extract stem from file node ID (before the .cs suffix)
            stem = nid.rsplit("_", 1)[0] if "_" in nid else Path(sf).stem
            mapping[Path(sf).resolve()] = stem
    return mapping


def run_pipeline(per_file: list[dict], all_nodes: list[dict], all_edges: list[dict]) -> None:
    """Enhance the graph in place with Roslyn-derived C# semantics."""
    _ensure_logging()

    from graphify.csharp_deep.roslyn_index import parse_file
    from graphify.csharp_deep.merge import merge_into_graph
    from graphify.csharp_deep.cache import exists as cache_exists, write as cache_write

    cs_files, root = _collect_csharp_files(all_nodes)

    # Honour .graphifyignore (+ .gitignore): Roslyn may parse generated files
    # or external directories that the user wants to exclude.
    ignore_patterns = _load_ignore_patterns(root)
    if ignore_patterns:
        before = len(cs_files)
        cs_files = [f for f in cs_files if not _is_ignored_path(f, root, ignore_patterns)]
        skipped_ignored = before - len(cs_files)
        if skipped_ignored:
            _LOG.info("csharp-deep: skipped %d file(s) matching .graphifyignore", skipped_ignored)

    if not cs_files:
        _LOG.info("csharp-deep: no C# source files found in baseline; nothing to do")
        _write_status("skipped", 0, 0, "no C# files", 0, 0, 0)
        return

    # ── Project discovery ─────────────────────────────────────────────
    # 1. Find ALL .csproj under root (excluding ignored), parse sources
    # 2. Collect ALL .cs files (already ignore-filtered) → set B
    # 3. Project files = sources ∩ B → project-level compilation
    # 4. Orphan files = B - sources → single-file fallback
    from graphify.csharp_deep.sln_discovery import sort_by_deps, parse_csproj

    env_sln = os.environ.get("GRAPHIFY_CSHARP_SLN", "").strip() or None

    if env_sln:
        from graphify.csharp_deep.sln_discovery import discover_projects
        disc = discover_projects(Path(env_sln), cs_files)
        projects = sort_by_deps(disc.projects)
        stats = disc.stats()
        discovery = disc
    else:
        # Step 1: find ALL .csproj, parse sources, dedup
        csproj_files = _find_csproj_files(root, ignore_patterns)
        all_proj_sources: set[Path] = set()
        projects = []
        for cp in csproj_files:
            info = parse_csproj(cp)
            if info and info.sources:
                projects.append(info)
                for s in info.sources:
                    all_proj_sources.add(s.resolve())

        # Step 2: all .cs files (already ignore-filtered)
        cs_set = {f.resolve() for f in cs_files}

        # Step 3+4: split into project-covered vs orphan
        proj_covered = all_proj_sources & cs_set
        orphan = sorted(cs_set - all_proj_sources)

        stats = {
            "projects": len(projects),
            "proj_files": len(proj_covered),
            "orphan_files": len(orphan),
        }
        discovery = type("Discovery", (), {
            "projects": sort_by_deps(projects),
            "orphan_files": orphan,
            "stats": lambda: stats,
        })()

    _LOG.info(
        "csharp-deep: %d projects, %d proj files, %d orphan files",
        stats["projects"],
        stats.get("proj_files", 0),
        stats.get("orphan_files", 0),
    )

    stem_map = _baseline_file_stems(all_nodes)
    file_id_map = _baseline_file_ids(all_nodes)

    def _stem_of(p: Path) -> str:
        return stem_map.get(p.resolve(), p.stem)

    def _file_id_of(p: Path) -> str:
        return file_id_map.get(p.resolve(), "")

    # Worker count
    max_w = int(os.environ.get("GRAPHIFY_CSHARP_WORKERS", "0") or "0")
    if max_w <= 0:
        cpu = os.cpu_count() or 1
        max_w = min(cpu, 4)

    all_results: list = []
    total_units = len(projects) + (1 if (discovery and discovery.orphan_files) else 0)
    completed = 0
    t_start = time.perf_counter()
    cache_hits = 0
    slow_units: list[str] = []

    _LOG.info("csharp-deep: starting compilation with %d workers", max_w)

    # Phase A: Project-level compilation with dependency-aware batching.
    # We use ThreadPoolExecutor at project granularity (not file granularity)
    # because each project compilation handles all its files internally.
    # Dependency sort ensures libs compile before dependents.
    import tempfile as _tempfile
    from graphify.csharp_deep.roslyn_index import parse_project as _parse_project

    def _compile_project(proj):
        """Worker: compile one project with all dependency sources included."""
        t0 = time.perf_counter()
        # Include dependency project sources for cross-project symbol resolution
        src_paths = [str(s) for s in proj_path_to_sources.get(proj.path, proj.sources)]
        tmp = _tempfile.mktemp(suffix=".json", prefix=f"proj_{proj.assembly_name}_")
        try:
            results = _parse_project(src_paths, tmp, _stem_of, _file_id_of)
            elapsed = time.perf_counter() - t0
            return proj, results, elapsed
        finally:
            try:
                Path(tmp).unlink(missing_ok=True)
            except Exception:
                pass

    # Collect dependency sources for each project.
    # 1. ProjectReference: match by .csproj path
    # 2. DLL Reference: match <Reference Include="X"> against <AssemblyName>X</AssemblyName>
    # Build assembly_name → ProjectInfo lookup
    asm_to_proj: dict[str, list[Path]] = {}
    for p in projects:
        asm_to_proj.setdefault(p.assembly_name, []).extend(s.resolve() for s in p.sources)

    proj_path_to_sources = {}
    dll_matched = 0
    for p in projects:
        all_srcs = list(p.sources)
        # ProjectReference matching
        for ref_path in p.project_refs:
            for dep in projects:
                if dep.path.resolve() == ref_path.resolve():
                    all_srcs.extend(dep.sources)
        # DLL Reference matching: <Reference Include="X"> → find project with AssemblyName=X
        for dll_name in p.dll_refs:
            if dll_name in asm_to_proj:
                all_srcs.extend(asm_to_proj[dll_name])
                dll_matched += 1
        proj_path_to_sources[p.path] = all_srcs

    if dll_matched:
        _LOG.info("csharp-deep: matched %d DLL references to source projects", dll_matched)

    if projects:
        workers = min(max_w, len(projects))
        _write_status("parsing", len(projects), 0, "project compilation", 0, workers)
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {executor.submit(_compile_project, p): p for p in projects}
            for future in as_completed(futures):
                proj, results, elapsed = future.result()
                completed += 1
                if results:
                    all_results.extend(results)
                if elapsed > 30.0:
                    slow_units.append(f"{proj.assembly_name} ({elapsed:.1f}s)")
                if completed % 5 == 0 or completed == len(projects):
                    avg_s = (time.perf_counter() - t_start) / completed
                    _LOG.info(
                        "csharp-deep: [%d/%d projects] %s (%.1fs)%s",
                        completed, len(projects), proj.assembly_name, elapsed,
                        " [SLOW]" if elapsed > 30 else "",
                    )
                    _write_status(
                        "parsing_projects", len(projects), completed, proj.assembly_name,
                        time.perf_counter() - t_start, workers,
                        avg_s,
                    )

    # Phase B: Orphan files — single-file fallback compilation
    if discovery and discovery.orphan_files:
        orphan_files = discovery.orphan_files
        workers = min(max_w, len(orphan_files))

        def _parse_orphan(file_path: Path):
            t0 = time.perf_counter()
            if cache_exists(str(file_path)):
                return file_path, None, 0.0, True
            result = parse_file(str(file_path), _stem_of, _file_id_of)
            elapsed = time.perf_counter() - t0
            cache_write(result)
            return file_path, result, elapsed, False

        _write_status("parsing_orphans", len(orphan_files), 0, "orphan files", 0, workers)
        orphan_completed = 0
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {executor.submit(_parse_orphan, f): f for f in orphan_files}
            for future in as_completed(futures):
                file_path, result, elapsed, from_cache = future.result()
                orphan_completed += 1
                if from_cache:
                    cache_hits += 1
                elif result:
                    all_results.append(result)
                if orphan_completed % 20 == 0 or orphan_completed == len(orphan_files):
                    _LOG.info(
                        "csharp-deep: [orphan %d/%d] %s",
                        orphan_completed, len(orphan_files), file_path.name,
                    )
                if orphan_completed % 20 == 0:
                    gc.collect()

    total_files = len(cs_files)

    # Merge results into graph
    if all_results:
        _LOG.info("csharp-deep: merging %d file results into graph", len(all_results))
        merge_into_graph(all_results, all_nodes, all_edges)

    # Summary
    total_elapsed = time.perf_counter() - t_start
    _LOG.info(
        "csharp-deep: completed %d files in %.1fs (%d cache hits, %d slow units)",
        total_files, total_elapsed, cache_hits, len(slow_units)
    )
    if slow_units:
        _LOG.info("csharp-deep: slow units: %s", ", ".join(slow_units[:5]))

    _write_status("completed", total_files, total_files, "", total_elapsed, workers, 0)

    # Clear cache after successful merge
    try:
        from graphify.csharp_deep.cache import clear as clear_cache
        clear_cache()
    except Exception:
        pass


def _load_ignore_patterns(root: Path) -> list[tuple[Path, str]]:
    """Load .graphifyignore + .gitignore patterns, matching graphify's detect.py."""
    try:
        from graphify.detect import _load_graphifyignore
        return _load_graphifyignore(root)
    except Exception:
        _LOG.debug("Failed to load ignore patterns", exc_info=True)
        return []


def _is_ignored_path(path: Path, root: Path,
                     patterns: list[tuple[Path, str]]) -> bool:
    """Check if a path matches any ignore pattern, reusing graphify's logic."""
    try:
        from graphify.detect import _is_ignored
        return _is_ignored(path, root, patterns)
    except Exception:
        _LOG.debug("Failed to check ignore path", exc_info=True)
        return False