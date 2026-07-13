"""The registered cross-file resolver entry point for the deep C/C++ pass.

Signature matches ``graphify.resolver_registry.LanguageResolver.resolve``:
``resolve(per_file, all_nodes, all_edges) -> None``, mutating ``all_nodes`` /
``all_edges`` in place. The registry only calls this when a C/C++ suffix is present
in the corpus AND the package gate (``cpp_deep.maybe_register``) registered us, so by
the time we run libclang is known-available and the user opted in.

Orchestration (each stage is a separate module, all failure-isolated):

  1. compile_db  — obtain compile commands (compile_commands.json, or synthesize
     from .sln/.vcxproj, or heuristics).
  2. clang_index — parse each translation unit into symbol/call/type records keyed
     by USR and by canonical (tree-sitter-aligned) node ID.
  3. macro       — add macro nodes + expansion edges + macro-generated functions.
  4. crossmod    — resolve calls across modules/DLLs by USR and tag nodes with module.
  5. merge       — fold the clang records into all_nodes/all_edges, preferring
     EXTRACTED clang edges over the tree-sitter INFERRED ones.

This module stays thin: it wires the stages and guarantees the whole thing is inert
on any error. The heavy lifting lives in the sibling modules so each is testable in
isolation.
"""
from __future__ import annotations

import logging

_LOG = logging.getLogger(__name__)


def resolve_cpp_deep(per_file: list[dict], all_nodes: list[dict], all_edges: list[dict]) -> None:
    """Run the deep C/C++ enhancement over the already-extracted graph, in place."""
    # Re-check the opt-in gate at RUN time, not just at registration. The registry is
    # process-global and registration is sticky (idempotent), so once a --cpp-deep run
    # registers us we stay registered for the life of the process. A later run in the
    # same process that did NOT opt in must be a no-op — otherwise the enhancement
    # leaks into unrelated extractions (e.g. back-to-back CLI calls, or tests).
    from graphify.cpp_deep import is_enabled

    if not is_enabled():
        return

    try:
        from graphify.cpp_deep.pipeline import run_pipeline
    except Exception as exc:  # pragma: no cover - import wiring
        _LOG.warning("cpp-deep pipeline unavailable, skipping: %s", exc)
        return

    try:
        run_pipeline(per_file, all_nodes, all_edges)
    except Exception as exc:
        # Never abort a build. The tree-sitter baseline is already in all_nodes.
        _LOG.warning("cpp-deep pipeline failed, keeping tree-sitter baseline: %s", exc)
