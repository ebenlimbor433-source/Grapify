"""Opt-in deep C/C++ semantic enhancement for Graphify.

Graphify's default C/C++ path is tree-sitter only (``graphify.extract._extract_generic``
with ``_C_CONFIG`` / ``_CPP_CONFIG``). tree-sitter is fast and dependency-free but
structurally shallow for C/C++: it never expands the preprocessor, so

  * function-like macro call sites resolve to nothing (the macro is not a node),
  * macro-generated function definitions are invisible,
  * ``#ifdef`` keeps *both* arms, producing duplicate/contradictory nodes, and
  * cross-translation-unit / cross-DLL calls are matched only by bare name.

This package adds a libclang-backed pass that parses the *fully preprocessed* AST
(macros instantiated, one active ``#ifdef`` arm) and uses Clang USRs (Unified Symbol
Resolutions) as translation-unit-independent symbol identities. It plugs into the
existing ``graphify.resolver_registry`` seam — the same mechanism the built-in
per-language member-call resolvers use — so nothing in ``extract()``'s body changes
and the whole feature is inert unless explicitly enabled.

Activation is deliberately conservative and two-gated:

  1. The caller opts in (``--cpp-deep`` flag, surfaced as ``GRAPHIFY_CPP_DEEP=1``).
  2. libclang is importable AND a usable ``libclang`` shared library is found.

If either gate is closed the resolver never registers and the corpus falls back to
the tree-sitter baseline unchanged. Any failure inside the pass is caught and logged;
it never aborts a build.

See ``docs/cpp-deep-enhancement-design.md`` for the full design.
"""
from __future__ import annotations

import logging
import os

_LOG = logging.getLogger(__name__)

# Suffixes this enhancement claims. Mirrors the C/C++ suffixes the tree-sitter
# dispatch already routes to extract_c / extract_cpp (``.h`` is shared with ObjC
# but libclang parses it fine as C/C++; ObjC-specific handling stays on its own
# resolver). CUDA/Metal are included because clang can parse them given flags.
CPP_SUFFIXES = frozenset({
    ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx", ".cu", ".cuh",
})

# Env var the CLI sets when --cpp-deep is passed. Kept as an env toggle (not a
# function argument) so the resolver — which the registry calls with a fixed
# (per_file, all_nodes, all_edges) signature — can read it without threading a
# flag through extract()'s body.
_ENABLE_ENV = "GRAPHIFY_CPP_DEEP"

_registered = False


def is_enabled() -> bool:
    """True when the caller opted into the deep C/C++ pass via --cpp-deep."""
    return os.environ.get(_ENABLE_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def libclang_status() -> tuple[bool, str]:
    """Probe for a usable libclang without importing heavy machinery eagerly.

    Returns ``(available, detail)``. ``detail`` is a human-readable string suitable
    for a one-line tip when unavailable (never raises).
    """
    try:
        from graphify.cpp_deep.clang_index import probe_libclang
    except Exception as exc:  # pragma: no cover - import wiring only
        return False, f"cpp_deep import failed: {exc}"
    return probe_libclang()


def maybe_register() -> bool:
    """Register the deep C/C++ resolver iff opted-in and libclang is usable.

    Idempotent. Returns True if the resolver is (now or already) registered. Safe to
    call unconditionally at extract-time; it self-gates and never raises.
    """
    global _registered
    if _registered:
        return True
    if not is_enabled():
        return False

    available, detail = libclang_status()
    if not available:
        _LOG.warning(
            "cpp-deep requested but libclang is unavailable (%s); "
            "falling back to tree-sitter for C/C++. Install with: "
            "pip install 'graphifyy[cpp]'",
            detail,
        )
        return False

    try:
        from graphify.resolver_registry import LanguageResolver
        from graphify.resolver_registry import register as _register
        from graphify.cpp_deep.resolver import resolve_cpp_deep

        _register(LanguageResolver("cpp_deep", CPP_SUFFIXES, resolve_cpp_deep))
        _registered = True
        _LOG.info("cpp-deep resolver registered (%s)", detail)
        return True
    except Exception as exc:  # pragma: no cover - defensive
        _LOG.warning("cpp-deep registration failed, skipping: %s", exc)
        return False
