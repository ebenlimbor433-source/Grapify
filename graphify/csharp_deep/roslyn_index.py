"""Roslyn-based C# semantic analysis via CLI subprocess.

This module calls the CSharpDeepAnalyzer CLI tool to parse C# files
with full semantic information (type resolution, inheritance, method calls).

The CLI tool is built from CSharpDeepAnalyzer.cs using dotnet publish.
If the tool is not found, it will be compiled automatically (requires .NET SDK).
"""
from __future__ import annotations

import json
import logging
import platformdirs
import subprocess
import sys
import threading
import time
from pathlib import Path

from graphify.csharp_deep.records import FileResult, SymbolRecord, EdgeRecord

_LOG = logging.getLogger(__name__)


def _get_dotnet_rid() -> str:
    """Return the .NET Runtime Identifier for the current platform."""
    system = sys.platform
    if system == "win32":
        arch = "x64" if sys.maxsize > 2**32 else "x86"
        return f"win-{arch}"
    elif system == "darwin":
        import platform
        machine = platform.machine().lower()
        arch = "arm64" if machine in ("arm64", "aarch64") else "x64"
        return f"osx-{arch}"
    else:  # linux
        import platform
        machine = platform.machine().lower()
        arch = "arm64" if machine in ("aarch64",) else "x64"
        return f"linux-{arch}"


_DOTNET_RID = _get_dotnet_rid()


def _get_analyzer_paths():
    """Get possible analyzer locations."""
    # Source directory (development)
    src_root = Path(__file__).parent.parent.parent
    src_analyzer = src_root / "tools" / "roslyn_analyzer"

    # User cache directory (persistent across runs)
    cache_dir = Path(platformdirs.user_cache_dir("graphify", "graphify")) / "roslyn_analyzer"

    return [
        # Source directory (if running from source)
        src_analyzer / "bin" / "Release" / "net7.0" / _DOTNET_RID,
        # User cache (auto-built)
        cache_dir,
    ]


_analyzer_paths = None
_compiled = False
_build_lock = threading.Lock()


def _build_analyzer() -> bool:
    """Build the C# analyzer if not present. Returns True if available."""
    global _compiled, _analyzer_paths

    with _build_lock:
        if _analyzer_paths is None:
            _analyzer_paths = _get_analyzer_paths()

        # Check if already built
        for path in _analyzer_paths:
            exe = path / "CSharpDeepAnalyzer.exe" if sys.platform == "win32" else path / "CSharpDeepAnalyzer"
            dll = path / "CSharpDeepAnalyzer.dll"
            if exe.exists():
                _compiled = True
                return True
            if dll.exists():
                _compiled = True
                return True

        if _compiled:
            return False  # Already tried and failed

        # Try to find source files for building
        src_root = Path(__file__).parent.parent.parent
        src_analyzer = src_root / "tools" / "roslyn_analyzer"
        src_cs = src_analyzer / "CSharpDeepAnalyzer.cs"
        src_csproj = src_analyzer / "CSharpDeepAnalyzer.csproj"

        if not src_cs.exists() or not src_csproj.exists():
            _LOG.warning("CSharpDeepAnalyzer source files not found")
            _LOG.warning("Please build manually:")
            _LOG.warning("  git clone https://github.com/alibaba/graphify")
            _LOG.warning("  cd graphify/tools/roslyn_analyzer")
            _LOG.warning("  dotnet publish -c Release -r %s --self-contained true", _DOTNET_RID)
            _compiled = True
            return False

        # Check for dotnet
        try:
            result = subprocess.run(
                ["dotnet", "--version"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode != 0:
                _LOG.warning("dotnet not available. Install .NET SDK from https://dotnet.microsoft.com/download")
                _compiled = True
                return False
        except Exception:
            _LOG.warning("dotnet not found. Install .NET SDK")
            _compiled = True
            return False

        # Build to user cache directory
        cache_dir = Path(platformdirs.user_cache_dir("graphify", "graphify")) / "roslyn_analyzer"
        cache_dir.mkdir(parents=True, exist_ok=True)

        _LOG.info("Building CSharpDeepAnalyzer (first-time setup)...")
        _LOG.info("Platform: %s, RID: %s, Output: %s", sys.platform, _DOTNET_RID, cache_dir)

        try:
            result = subprocess.run(
                ["dotnet", "publish", "-c", "Release", "-r", _DOTNET_RID,
                 "--self-contained", "true", "-o", str(cache_dir)],
                capture_output=True,
                text=True,
                timeout=120,
                cwd=str(src_analyzer),
                encoding='utf-8',
                errors='replace',
            )
            if result.returncode == 0:
                _LOG.info("CSharpDeepAnalyzer built successfully")
                _compiled = True
                return True
            else:
                _LOG.warning("Build failed: %s", result.stderr[:200] if result.stderr else "unknown error")
                _compiled = True
                return False
        except Exception as e:
            _LOG.warning("Build error: %s", e)
            _compiled = True
            return False


def _analyzer_path() -> str | None:
    """Find the analyzer executable, building if necessary."""
    global _analyzer_paths

    with _build_lock:
        if _analyzer_paths is None:
            _analyzer_paths = _get_analyzer_paths()

        for path in _analyzer_paths:
            exe = path / "CSharpDeepAnalyzer.exe" if sys.platform == "win32" else path / "CSharpDeepAnalyzer"
            if exe.exists():
                return str(exe)
            dll = path / "CSharpDeepAnalyzer.dll"
            if dll.exists():
                return str(dll)

        if _build_analyzer():
            for path in _analyzer_paths:
                exe = path / "CSharpDeepAnalyzer.exe" if sys.platform == "win32" else path / "CSharpDeepAnalyzer"
                if exe.exists():
                    return str(exe)
                dll = path / "CSharpDeepAnalyzer.dll"
                if dll.exists():
                    return str(dll)

    return None


def parse_file(
    file_path: str,
    stem_of: callable,
    file_id_of: callable,
    predefined_symbols: list[str] | None = None,
) -> FileResult:
    """Parse a single C# file using the CSharpDeepAnalyzer CLI.

    Args:
        file_path: Absolute path to the .cs file
        stem_of: Function to get baseline stem for a path
        file_id_of: Function to get baseline file node ID for a path
        predefined_symbols: Preprocessor symbols (e.g., ["DEBUG", "TRACE"])

    Returns:
        FileResult with extracted symbols and edges
    """
    t0 = time.perf_counter()
    symbols: list[SymbolRecord] = []
    edges: list[EdgeRecord] = []
    diagnostics: list[str] = []

    analyzer = _analyzer_path()
    if not analyzer:
        diagnostics.append("CSharpDeepAnalyzer not found. Run: dotnet publish -c Release")
        return FileResult(
            path=file_path,
            symbols=symbols,
            edges=edges,
            diagnostics=diagnostics,
            elapsed_s=0.0,
        )

    try:
        # Run the analyzer (no timeout - let it run as long as needed)
        cmd = ["dotnet", analyzer, file_path] if analyzer.endswith(".dll") else [analyzer, file_path]

        # Add predefined symbols if provided
        if predefined_symbols:
            cmd.extend(["--define", ",".join(predefined_symbols)])

        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            cwd=str(Path(file_path).parent),
        )

        if result.returncode != 0:
            diagnostics.append(f"Analyzer error: {result.stderr[:200]}")
        else:
            # Parse JSON output
            data = json.loads(result.stdout)
            stem = stem_of(Path(file_path)) or Path(file_path).stem
            file_nid = file_id_of(Path(file_path)) or ""

            # Convert symbols with full Roslyn FQN and parent linkage
            for s in data.get("symbols", []):
                line = s.get("line", 0)
                name = s.get("name", "")
                fqn = s.get("fqn", name)
                kind = s.get("kind", "unknown")
                # Use FQN in nid for better cross-file dedup
                nid = f"{stem}_{fqn}".lower().replace(".", "_")

                # Compute parent class nid from FQN: strip last component
                # "TestNamespace.Calculator.Add" → "TestNamespace.Calculator"
                parent_nid = None
                parent_class = s.get("parent_class") or ""
                if parent_class and "." in fqn:
                    parent_fqn = fqn.rsplit(".", 1)[0]
                    parent_nid = f"{stem}_{parent_fqn}".lower().replace(".", "_")

                symbols.append(SymbolRecord(
                    nid=nid,
                    label=name + "()" if kind == "method" else name,
                    kind=kind,
                    fqn=fqn,
                    source_file=file_path,
                    line=line,
                    accessibility="public" if "public" in s.get("modifiers", []) else "private",
                    is_static=s.get("is_static", False),
                    is_partial=s.get("is_partial", False),
                    parent_nid=parent_nid,
                ))

            # Convert edges with full semantic context
            for e in data.get("edges", []):
                source = e.get("source", "")
                target = e.get("target", "")
                line = e.get("line", 0)
                source_fqn = e.get("source_fqn", source)
                target_fqn = e.get("target_fqn") or target

                # Build nids using FQN for cross-file stability
                source_nid = f"{stem}_{source_fqn}".lower().replace(".", "_")
                # For target: use Roslyn FQN if available, fall back to name
                target_nid = target_fqn.lower().replace(".", "_") if "." in target_fqn else f"{target}".lower().replace(".", "_")

                # Semantic context flags from Roslyn
                callee_in_source = e.get("callee_in_source", True)
                is_extension = e.get("is_extension", False)
                callee_assembly = e.get("callee_assembly") or ""

                # Context string encodes semantic info for merge.py filtering
                parts = []
                if is_extension:
                    parts.append("extension_method")
                if not callee_in_source:
                    parts.append("external")
                context = ",".join(parts)

                edges.append(EdgeRecord(
                    source_nid=source_nid,
                    target_nid=target_nid,
                    relation=e.get("relation", "calls"),
                    source_file=file_path,
                    line=line,
                    context=context,
                    metadata={
                        "callee_in_source": callee_in_source,
                        "callee_assembly": callee_assembly,
                        "is_extension": is_extension,
                        "target_fqn": target_fqn,
                    },
                ))

            # Collect stats
            stats = data.get("stats", {})
            _LOG.debug("Parsed %s: %d symbols, %d edges",
                       Path(file_path).name, stats.get("symbols", 0), stats.get("edges", 0))

    except json.JSONDecodeError as e:
        diagnostics.append(f"JSON parse error: {e}")
    except Exception as e:
        diagnostics.append(f"Parse error: {e}")

    elapsed = time.perf_counter() - t0
    return FileResult(
        path=file_path,
        symbols=symbols,
        edges=edges,
        diagnostics=diagnostics,
        elapsed_s=elapsed,
    )


def parse_project(
    project_files: list[str],
    outfile: str,
    stem_of: callable,
    file_id_of: callable,
) -> list[FileResult]:
    """Parse a group of C# files as a single Roslyn Compilation.

    Creates one CSharpCompilation with all project source files as
    syntax trees, enabling cross-file symbol resolution within the
    project and across ProjectReference dependencies.

    Args:
        project_files: Absolute paths to all .cs files in the compilation.
        outfile: Temp file for the analyzer JSON output.
        stem_of: Function to get baseline stem for a path.
        file_id_of: Function to get baseline file node ID for a path.

    Returns:
        List of FileResults, one per source file in the project.
    """
    t0 = time.perf_counter()
    results: list[FileResult] = []

    analyzer = _analyzer_path()
    if not analyzer:
        _LOG.warning("CSharpDeepAnalyzer not found for project compilation")
        return results

    # Write file list to a temp file to avoid command-line length limit
    try:
        # Write file list to a temp list file
        import tempfile as _tempfile
        list_file = _tempfile.mktemp(suffix=".txt", prefix="csproj_files_")
        Path(list_file).write_text("\n".join(project_files), encoding="utf-8")

        cmd = (
            ["dotnet", analyzer, "--project", outfile, "--filelist", list_file] if analyzer.endswith(".dll")
            else [analyzer, "--project", outfile, "--filelist", list_file]
        )

        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            cwd=str(Path(project_files[0]).parent) if project_files else ".",
        )

        # Clean up temp list file
        try:
            Path(list_file).unlink(missing_ok=True)
        except Exception:
            pass

        if result.returncode != 0:
            _LOG.warning("Project compilation failed: %s", result.stderr[:200])
            return results

        # Read analyzer output from file
        data = json.loads(Path(outfile).read_text("utf-8"))

        for file_data in data.get("files", []):
            file_path = file_data.get("path", "")
            stem = stem_of(Path(file_path)) or Path(file_path).stem

            syms: list[SymbolRecord] = []
            edgs: list[EdgeRecord] = []

            # Convert symbols (same logic as parse_file)
            for s in file_data.get("symbols", []):
                line = s.get("line", 0)
                name = s.get("name", "")
                fqn = s.get("fqn", name)
                kind = s.get("kind", "unknown")
                nid = f"{stem}_{fqn}".lower().replace(".", "_")

                parent_nid = None
                parent_class = s.get("parent_class") or ""
                if parent_class and "." in fqn:
                    parent_fqn = fqn.rsplit(".", 1)[0]
                    parent_nid = f"{stem}_{parent_fqn}".lower().replace(".", "_")

                syms.append(SymbolRecord(
                    nid=nid, label=name + "()" if kind == "method" else name,
                    kind=kind, fqn=fqn, source_file=file_path, line=line,
                    accessibility="public" if "public" in s.get("modifiers", []) else "private",
                    is_static=s.get("is_static", False),
                    is_partial=s.get("is_partial", False),
                    parent_nid=parent_nid,
                ))

            # Convert edges (same logic as parse_file)
            for e in file_data.get("edges", []):
                source = e.get("source", ""); target = e.get("target", "")
                line = e.get("line", 0)
                source_fqn = e.get("source_fqn", source)
                target_fqn = e.get("target_fqn") or target
                source_nid = f"{stem}_{source_fqn}".lower().replace(".", "_")
                target_nid = target_fqn.lower().replace(".", "_") if "." in target_fqn else f"{target}".lower().replace(".", "_")
                callee_in_source = e.get("callee_in_source", True)
                is_extension = e.get("is_extension", False)
                callee_assembly = e.get("callee_assembly") or ""
                parts = []
                if is_extension: parts.append("extension_method")
                if not callee_in_source: parts.append("external")

                edgs.append(EdgeRecord(
                    source_nid=source_nid, target_nid=target_nid,
                    relation=e.get("relation", "calls"),
                    source_file=file_path, line=line,
                    context=",".join(parts),
                    metadata={
                        "callee_in_source": callee_in_source,
                        "callee_assembly": callee_assembly,
                        "is_extension": is_extension,
                        "target_fqn": target_fqn,
                    },
                ))

            results.append(FileResult(
                path=file_path, symbols=syms, edges=edgs,
                diagnostics=file_data.get("diagnostics", []),
                elapsed_s=time.perf_counter() - t0,
            ))

    except Exception as e:
        _LOG.warning("Project compilation error: %s", e)

    return results