"""Opt-in deep C# semantic enhancement for Graphify.

Graphify's default C# path is tree-sitter only (``graphify.extract._extract_generic``
with ``_CSHARP_CONFIG``). tree-sitter is fast and dependency-free but structurally
shallow for C#:

    * partial class members stay file-contained (no cross-file merge)
    * extension methods are not attributed to their static classes
    * generic type arguments are not expanded (List<T> vs List<int>)
    * conditional compilation (#if DEBUG) keeps both arms
    * cross-project/DLL calls are matched only by bare name

This package adds a Roslyn-backed pass that uses Roslyn's CSharpCompilation
to parse the fully resolved semantic model and emit precise cross-file edges.
It plugs into the existing ``graphify.resolver_registry`` seam — the same mechanism
the built-in per-language member-call resolvers use.

Activation is deliberately conservative and two-gated:

    1. The caller opts in (``--csharp-deep`` flag, surfaced as ``GRAPHIFY_CSHARP_DEEP=1``).
    2. Roslyn analyzer is available (dotnet SDK + CSharpDeepAnalyzer compiled).

If either gate is closed the resolver never registers and the corpus falls back
to the tree-sitter baseline unchanged. Any failure inside the pass is caught and
logged; it never aborts a build.

See ``docs/csharp-deep-enhancement-design.md`` for the full design.
"""
from __future__ import annotations

import logging
import os
import threading

_LOG = logging.getLogger(__name__)

# Suffixes this enhancement claims.
CSHARP_SUFFIXES = frozenset({".cs", ".csx"})

# Env var the CLI sets when --csharp-deep is passed.
_ENABLE_ENV = "GRAPHIFY_CSHARP_DEEP"

_registered = False
_register_lock = threading.Lock()


def is_enabled() -> bool:
    """True when the caller opted into the deep C# pass via --csharp-deep."""
    return os.environ.get(_ENABLE_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def roslyn_status() -> tuple[bool, str]:
    """Probe for a usable Roslyn environment.

    Returns ``(available, detail)``. ``detail`` is a human-readable string
    suitable for a one-line tip when unavailable (never raises).
    """
    try:
        from graphify.csharp_deep.roslyn_index import _analyzer_path
        analyzer = _analyzer_path()
        if analyzer:
            return True, f"Roslyn analyzer available at {analyzer}"
        # Check if dotnet is available
        import subprocess
        try:
            result = subprocess.run(
                ["dotnet", "--version"],
                capture_output=True,
                text=True,
                timeout=10
            )
            if result.returncode == 0:
                return False, "Roslyn analyzer not built. Will auto-build on first use (requires .NET SDK)"
            return False, "dotnet not found. Install .NET SDK from https://dotnet.microsoft.com/download"
        except Exception:
            return False, "dotnet not available. Install .NET SDK"
    except Exception as exc:
        return False, f"Roslyn probe failed: {exc}"


def maybe_register() -> bool:
    """Register the deep C# resolver iff opted-in and Roslyn is usable.

    Idempotent and thread-safe. Returns True if the resolver is
    (now or already) registered. Safe to call unconditionally at
    extract-time; it self-gates and never raises.
    """
    global _registered, _register_lock
    if _registered:
        return True
    if not is_enabled():
        return False

    with _register_lock:
        if _registered:
            return True

        available, detail = roslyn_status()
        if not available:
            _LOG.warning(
                "csharp-deep requested but Roslyn is unavailable (%s); "
                "falling back to tree-sitter for C#. Build with: "
                "cd tools/roslyn_analyzer && dotnet publish -c Release",
                detail,
            )
            return False

        try:
            from graphify.resolver_registry import LanguageResolver
            from graphify.resolver_registry import register as _register
            from graphify.csharp_deep.resolver import resolve_csharp_deep

            _register(LanguageResolver("csharp_deep", CSHARP_SUFFIXES, resolve_csharp_deep))
            _registered = True
            _LOG.info("csharp-deep resolver registered (%s)", detail)
            return True
        except Exception as exc:
            _LOG.warning("csharp-deep registration failed, skipping: %s", exc)
            return False