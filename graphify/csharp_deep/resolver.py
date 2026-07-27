"""The registered cross-file resolver entry point for the deep C# pass.

Signature matches ``graphify.resolver_registry.LanguageResolver.resolve``:
``resolve(per_file, all_nodes, all_edges) -> None``, mutating ``all_nodes`` /
``all_edges`` in place. The registry only calls this when a C# suffix is present
in the corpus AND the package gate (``csharp_deep.maybe_register``) registered us,
so by the time we run Roslyn is known-available and the user opted in.

Orchestration (each stage is a separate module, all failure-isolated):

    1. roslyn_index - parse each C# file into symbol/call/type records
    2. merge        - fold the Roslyn records into all_nodes/all_edges

This module stays thin: it wires the stages and guarantees the whole thing is
inert on any error. The heavy lifting lives in the sibling modules so each is
testable in isolation.
"""
from __future__ import annotations

import logging

_LOG = logging.getLogger(__name__)


def resolve_csharp_deep(per_file: list[dict], all_nodes: list[dict], all_edges: list[dict]) -> None:
    """Run the deep C# enhancement over the already-extracted graph, in place."""
    # Re-check the opt-in gate at RUN time, not just at registration.
    from graphify.csharp_deep import is_enabled

    if not is_enabled():
        return

    try:
        from graphify.csharp_deep.pipeline import run_pipeline
    except Exception as exc:
        _LOG.warning("csharp-deep pipeline unavailable, skipping: %s", exc)
        return

    try:
        run_pipeline(per_file, all_nodes, all_edges)
    except Exception as exc:
        # Never abort a build. The tree-sitter baseline is already in all_nodes.
        _LOG.warning("csharp-deep pipeline failed, keeping tree-sitter baseline: %s", exc)