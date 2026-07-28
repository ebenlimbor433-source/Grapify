"""Turn macro records into graph nodes and edges (Graphify node/edge dicts).

The tree-sitter baseline produces NO macro nodes at all and drops function-like
macro call sites. This stage adds, for each TU's macros:

  * a macro NODE (``file_type: "code"``, label = macro name) so a macro is a
    first-class, queryable entity in the graph;
  * a ``contains`` edge from the defining file to the macro;
  * a ``uses`` edge from each function that expands the macro to the macro node,
    recording provenance (``caller -> LOG``) — the *expanded* call
    (``caller -> log_write``) is emitted separately by the call stage, so the graph
    shows both "went through macro LOG" and "which really landed on log_write".

Node/edge dicts follow the schema the rest of graphify uses (see
``graphify/build.py`` / ``validate.py``): nodes need ``id, label, file_type,
source_file``; edges need ``source, target, relation, confidence, source_file``.
All macro edges are EXTRACTED — clang saw the real definition and expansion.
"""
from __future__ import annotations

from graphify.cpp_deep.records import TUResult
from graphify.cpp_deep.usr_id import file_node_id


def macro_nodes_and_edges(results: list[TUResult]) -> tuple[list[dict], list[dict]]:
    """Build macro nodes + (contains, uses) edges from parsed TU results.

    De-duplicates macro nodes by id (the same header macro appears in every TU that
    includes it) so a macro defined once but expanded across many files is ONE node —
    the same header-dedup discipline the whole pass follows.
    """
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    seen_edges: set[tuple] = set()

    def _add_edge(src: str, tgt: str, relation: str, source_file: str, line: int, context: str) -> None:
        key = (src, tgt, relation)
        if src == tgt or key in seen_edges:
            return
        seen_edges.add(key)
        edges.append({
            "source": src,
            "target": tgt,
            "relation": relation,
            "context": context,
            "confidence": "EXTRACTED",
            "confidence_score": 1.0,
            "source_file": source_file,
            "source_location": f"L{line}" if line else None,
            "weight": 1.0,
        })

    for res in results:
        for m in res.macros:
            if m.node_id not in nodes:
                nodes[m.node_id] = {
                    "id": m.node_id,
                    "label": m.label,
                    "file_type": "code",
                    "source_file": m.source_file,
                    "source_location": f"L{m.line}" if m.line else None,
                    "type": "macro",
                    "metadata": {"function_like": m.is_function_like, "module": m.module},
                    "_origin": "cpp_deep",
                }
                # File -> macro `contains`, mirroring how functions attach to files.
                # Use the baseline-aligned file id the parser stamped, not a
                # recomputed one (which could miss the baseline's root convention).
                file_id = m.file_id or file_node_id(m.source_file)
                _add_edge(file_id, m.node_id, "contains", m.source_file, m.line, "macro_def")

        for use in res.macro_uses:
            # caller -> macro node. The macro node id is derived the same way as the
            # definition id, so this resolves even across TUs.
            # Find the macro's defining source_file via the node registry when known;
            # fall back to the use site's file for the edge's source_file field.
            _add_edge(
                use.caller_id,
                _macro_id_for(use.macro_name, res),
                "uses",
                use.source_file,
                use.line,
                "macro_expansion",
            )

    # Only keep `uses` edges whose target is a real macro node we created; a use of a
    # macro defined outside the corpus (system header) has no node and would dangle.
    valid = set(nodes)
    kept_edges = [
        e for e in edges
        if e["relation"] != "uses" or e["target"] in valid
    ]
    return list(nodes.values()), kept_edges


def _macro_id_for(macro_name: str, res: TUResult) -> str:
    """Resolve a macro name to its node id using the macros seen in this TU.

    Macro uses and defs are correlated within a translation unit (the use only
    exists because the def was visible via an include in the same TU), so the TU's
    own macro list is the correct scope to resolve the name against.
    """
    for m in res.macros:
        if m.label == macro_name:
            return m.node_id
    # Unknown (shouldn't happen — filtered by known_macros upstream); return a
    # sentinel that won't match any node so the edge is dropped.
    return f"__unknown_macro__{macro_name}"
