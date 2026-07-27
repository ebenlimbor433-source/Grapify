"""Merge Roslyn-extracted records into the main graphify graph.

This module takes the per-file FileResult objects produced by roslyn_index
and folds them into the all_nodes/all_edges lists from the tree-sitter baseline.

Merge strategy:
    - Symbols are deduplicated by nid (aligned with tree-sitter stem)
    - Edges are added if not already present (EXTRACTED beats INFERRED)
    - Partial class members are merged into their parent class node
    - Dangling references create stub nodes for external types
"""
from __future__ import annotations

import logging

_LOG = logging.getLogger(__name__)


def merge_into_graph(
    results: list,
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Merge Roslyn results into the baseline graph in place."""
    if not results:
        return

    # Build lookup tables
    node_by_id: dict[str, dict] = {n.get("id"): n for n in all_nodes if n.get("id")}
    edge_set: set[tuple] = {
        (e.get("source"), e.get("target"), e.get("relation"))
        for e in all_edges
        if e.get("source") and e.get("target") and e.get("relation")
    }

    # Track which nodes were created as stubs
    stub_ids: set[str] = set()

    # Merge symbols
    new_nodes = 0
    for result in results:
        for symbol in result.symbols:
            nid = symbol.nid
            if nid in node_by_id:
                # Update existing node with Roslyn metadata
                node = node_by_id[nid]
                node["metadata"] = node.get("metadata") or {}
                node["metadata"]["roslyn"] = {
                    "fqn": symbol.fqn,
                    "accessibility": symbol.accessibility,
                    "is_static": symbol.is_static,
                    "is_partial": symbol.is_partial,
                }
            else:
                # Add new node
                node = {
                    "id": nid,
                    "label": symbol.label,
                    "type": symbol.kind,
                    "source_file": symbol.source_file,
                    "source_location": f"L{symbol.line}",
                    "file_type": "code",
                    "metadata": {
                        "roslyn": {
                            "fqn": symbol.fqn,
                            "accessibility": symbol.accessibility,
                            "is_static": symbol.is_static,
                            "is_partial": symbol.is_partial,
                        }
                    },
                }
                all_nodes.append(node)
                node_by_id[nid] = node
                new_nodes += 1

    # Merge edges
    new_edges = 0
    external_skipped = 0
    for result in results:
        for edge in result.edges:
            source_nid = edge.source_nid
            target_nid = edge.target_nid

            # Check semantic metadata from Roslyn
            callee_in_source = edge.metadata.get("callee_in_source", True)
            is_extension = edge.metadata.get("is_extension", False)
            callee_assembly = edge.metadata.get("callee_assembly", "")

            # P0: skip stub creation for external calls (BCL/NuGet)
            if target_nid not in node_by_id:
                if not callee_in_source:
                    external_skipped += 1
                    continue  # Don't create stub for BCL/external types

                # P1: mark stub as external origin for downstream filtering
                stub = {
                    "id": target_nid,
                    "label": target_nid.rsplit("_", 1)[0] if "_" in target_nid else target_nid,
                    "type": "class",
                    "source_file": "",
                    "source_location": "",
                    "file_type": "code",
                    "_origin": "stub",
                }
                all_nodes.append(stub)
                node_by_id[target_nid] = stub
                stub_ids.add(target_nid)

            # Check for duplicate edge
            edge_key = (source_nid, target_nid, edge.relation)
            if edge_key in edge_set:
                continue

            # Build context string and metadata
            ctx_parts = edge.context.split(",") if edge.context else []
            edge_ctx = ",".join(ctx_parts)

            # P2: pass through extension method context
            if is_extension and "extension_method" not in edge_ctx:
                edge_ctx = "extension_method" if not edge_ctx else f"{edge_ctx},extension_method"

            # P1: include cross-assembly info
            is_cross = bool(callee_assembly and callee_in_source)

            # Add edge with confidence (Roslyn = EXTRACTED)
            new_edge = {
                "source": source_nid,
                "target": target_nid,
                "relation": edge.relation,
                "source_file": edge.source_file,
                "confidence": "EXTRACTED",
                "metadata": {
                    "roslyn": {
                        "line": edge.line,
                        "context": edge_ctx,
                        "is_cross_assembly": is_cross,
                        "callee_assembly": callee_assembly,
                    }
                },
            }
            all_edges.append(new_edge)
            edge_set.add(edge_key)
            new_edges += 1

    # Add contains edges for member symbols
    for result in results:
        for symbol in result.symbols:
            if symbol.parent_nid and symbol.parent_nid in node_by_id:
                edge_key = (symbol.parent_nid, symbol.nid, "contains")
                if edge_key not in edge_set:
                    all_edges.append({
                        "source": symbol.parent_nid,
                        "target": symbol.nid,
                        "relation": "contains",
                        "confidence": "EXTRACTED",
                    })
                    edge_set.add(edge_key)
                    new_edges += 1

    _LOG.info(
        "csharp-deep merge: added %d nodes (%d stubs), %d edges, %d external skipped",
        new_nodes, len(stub_ids), new_edges, external_skipped)