"""Fold libclang-derived symbols/calls/macros into the tree-sitter graph, in place.

By the time this runs, ``all_nodes`` / ``all_edges`` already hold the tree-sitter
baseline. The deep pass reinforces it:

  * Symbol nodes: clang node IDs are aligned (via ``usr_id``) to the tree-sitter IDs,
    so a clang function/method/class lands on the SAME node the baseline created. We
    therefore only ADD nodes the baseline missed (e.g. macro-generated functions,
    macros themselves) and enrich existing ones with a ``module`` tag — never
    duplicate. This is the header-dedup win: one symbol, one node, regardless of how
    many TUs included its header.

  * Call edges: clang calls are EXTRACTED and precise (USR-resolved, cross-module
    aware). We add them and prune the baseline's now-redundant INFERRED ``calls``
    edges between the same endpoints, so the graph keeps the stronger evidence and
    the community structure tightens around real call density.

  * Macro nodes/edges from ``macro.py``.

Everything is additive-or-dedup; nothing the baseline got right is removed. The whole
function is wrapped by the caller in try/except so any failure leaves the baseline
intact.
"""
from __future__ import annotations

import logging

from graphify.cpp_deep.crossmod import build_symbol_index, resolve_cross_module_calls
from graphify.cpp_deep.macro import macro_nodes_and_edges
from graphify.cpp_deep.records import TUResult

_LOG = logging.getLogger(__name__)


def merge_into_graph(
    results: list[TUResult],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> dict:
    """Merge parsed TU results into all_nodes/all_edges in place. Returns a stats dict."""
    existing_ids = {n.get("id") for n in all_nodes if isinstance(n, dict)}
    node_by_id = {n.get("id"): n for n in all_nodes if isinstance(n, dict)}

    usr_to_id, id_to_module = build_symbol_index(results)

    added_nodes = 0
    enriched = 0

    # 1. Symbol nodes: add missing, enrich existing with module tag. Module comes
    # from id_to_module (definition-owned), NOT the per-symbol declaration module, so
    # a header-declared symbol is tagged with the module that actually defines it.
    #
    # Canonicalize by USR first: the same symbol is seen once per TU that includes
    # its header, and with an include/ + src/ split the declaration file and the
    # definition file have DIFFERENT stems (``_file_stem`` only unifies foo.h/foo.c in
    # the same dir). Clang gives every occurrence the same USR, so we fold each
    # symbol onto the node id its USR resolves to (the definition's, preferred by
    # build_symbol_index) — collapsing the cross-directory / cross-project duplicates
    # that stem-alignment alone can't. Only when a USR has no definition anywhere do
    # we keep the symbol's own id.
    for res in results:
        for s in res.symbols:
            canonical_id = usr_to_id.get(s.usr, s.node_id) if s.usr else s.node_id
            sym_module = id_to_module.get(canonical_id) or id_to_module.get(s.node_id) or s.module
            if canonical_id in existing_ids:
                # Enrich: stamp module for cross-DLL grouping without disturbing the
                # baseline node's label/source_file.
                n = node_by_id.get(canonical_id)
                if n is not None and sym_module:
                    meta = n.setdefault("metadata", {})
                    if isinstance(meta, dict) and not meta.get("module"):
                        meta["module"] = sym_module
                        enriched += 1
                continue
            # New node the tree-sitter baseline missed (macro-generated defs, or a
            # symbol only clang's preprocessed view sees). Use the canonical id.
            new_node = {
                "id": canonical_id,
                "label": s.label,
                "file_type": "code",
                "source_file": s.source_file,
                "source_location": f"L{s.line}" if s.line else None,
                "_origin": "cpp_deep",
            }
            if sym_module:
                new_node["metadata"] = {"module": sym_module}
            all_nodes.append(new_node)
            node_by_id[canonical_id] = new_node
            existing_ids.add(canonical_id)
            added_nodes += 1
            # contains/method edge to its parent, if the parent node exists.
            # Use canonical_id for the target: when USR folds this symbol onto a
            # definition in a different file (e.g. declaration in include/foo.h →
            # definition in src/foo.cpp), s.node_id reflects the declaration's stem
            # while canonical_id is the definition's — the node we just created.
            if s.parent_id and s.parent_id in existing_ids:
                all_edges.append({
                    "source": s.parent_id,
                    "target": canonical_id,
                    "relation": s.parent_relation,
                    "context": "cpp_deep",
                    "confidence": "EXTRACTED",
                    "confidence_score": 1.0,
                    "source_file": s.source_file,
                    "source_location": f"L{s.line}" if s.line else None,
                    "weight": 1.0,
                })

    # 2. Cross-module (and same-module) precise call edges.
    call_edges = resolve_cross_module_calls(results, usr_to_id, id_to_module)
    # Only keep edges whose endpoints are real nodes (a callee outside the corpus
    # has no node — leave that to nothing, don't dangle).
    valid = set(existing_ids)
    call_edges = [e for e in call_edges if e["source"] in valid and e["target"] in valid]

    # Prune baseline INFERRED calls superseded by an EXTRACTED clang call between the
    # same endpoints, so we don't double-count and the stronger evidence wins.
    precise_pairs = {(e["source"], e["target"]) for e in call_edges}
    before = len(all_edges)
    all_edges[:] = [
        e for e in all_edges
        if not (
            e.get("relation") == "calls"
            and e.get("confidence") == "INFERRED"
            and (e.get("source"), e.get("target")) in precise_pairs
        )
    ]
    pruned = before - len(all_edges)

    # De-dup call edges against surviving baseline EXTRACTED calls (same endpoints).
    existing_call_pairs = {
        (e.get("source"), e.get("target"))
        for e in all_edges if e.get("relation") == "calls"
    }
    added_calls = 0
    cross_calls = 0
    for e in call_edges:
        if (e["source"], e["target"]) in existing_call_pairs:
            continue
        all_edges.append(e)
        existing_call_pairs.add((e["source"], e["target"]))
        added_calls += 1
        if e.get("context") == "cross_module_call":
            cross_calls += 1

    # 3. Macro nodes + (contains, uses) edges.
    macro_ns, macro_es = macro_nodes_and_edges(results)
    added_macros = 0
    for mn in macro_ns:
        if mn["id"] in existing_ids:
            continue
        all_nodes.append(mn)
        existing_ids.add(mn["id"])
        node_by_id[mn["id"]] = mn
        added_macros += 1
    valid = set(existing_ids)
    macro_edge_pairs = {(e.get("source"), e.get("target"), e.get("relation")) for e in all_edges}
    added_macro_edges = 0
    for e in macro_es:
        if e["source"] not in valid or e["target"] not in valid:
            continue
        k = (e["source"], e["target"], e["relation"])
        if k in macro_edge_pairs:
            continue
        all_edges.append(e)
        macro_edge_pairs.add(k)
        added_macro_edges += 1

    stats = {
        "added_nodes": added_nodes,
        "enriched_nodes": enriched,
        "added_calls": added_calls,
        "cross_module_calls": cross_calls,
        "pruned_inferred_calls": pruned,
        "added_macros": added_macros,
        "added_macro_edges": added_macro_edges,
    }
    _LOG.info("cpp-deep merge: %s", stats)
    return stats
