"""Cross-module / cross-DLL call resolution by USR, plus module tagging.

The user's corpus is a set of Visual Studio projects, each compiling into its own
DLL/exe, all with source available. A function in ``AppModule`` that calls a function
defined in ``UtilLib`` is a *cross-DLL* call — the exact chain the tree-sitter
baseline can only guess at by bare name (and drops when the name is ambiguous).

libclang already resolved every call to its callee's USR (see ``clang_index``), and
USRs are global across translation units. So this stage is a precise join:

  1. Build ``usr -> node_id`` across ALL TUs (definitions win over declarations),
     and ``node_id -> module`` from the symbols.
  2. For each call record with a ``callee_usr`` we can resolve, emit an EXTRACTED
     ``calls`` edge caller_id -> callee_id. When the caller's module differs from the
     callee's module, tag the edge ``cross_module`` and stamp both module names —
     this is what lets a query group / traverse the call chain by DLL.
  3. Calls whose USR is unknown (function pointers, or callee outside the corpus)
     fall back to a bare-name lookup against a single unambiguous definition, mirroring
     the C/C++ exemption the tree-sitter cross-file pass already grants; ambiguous
     names are left for that pass rather than guessed here.

Returns a list of edge dicts; node module tags are applied to the symbol nodes by
the caller (``merge``) since it owns node creation.
"""
from __future__ import annotations

from graphify.cpp_deep.records import TUResult


def build_symbol_index(results: list[TUResult]) -> tuple[dict[str, str], dict[str, str]]:
    """Return (usr -> node_id, node_id -> module) across all TUs.

    Definitions take precedence over declarations for BOTH the USR mapping and the
    module tag: a symbol is *declared* in a header that many modules include, but it
    is *defined* in exactly one module — that defining module is its true owner and
    is what makes a call from another module a genuine cross-DLL edge. A
    declaration-only symbol (no definition anywhere in the corpus) falls back to its
    declaration module.
    """
    usr_to_id: dict[str, str] = {}
    id_to_module: dict[str, str] = {}
    id_has_def_module: set[str] = set()
    # First pass: definitions own the id -> module mapping.
    for res in results:
        for s in res.symbols:
            if s.usr and s.is_definition:
                usr_to_id[s.usr] = s.node_id
            if s.is_definition and s.module:
                id_to_module[s.node_id] = s.module   # definition wins, overrides decl
                id_has_def_module.add(s.node_id)
    # Second pass: fill USR + module ONLY where a definition didn't already claim it.
    for res in results:
        for s in res.symbols:
            if s.usr and s.usr not in usr_to_id:
                usr_to_id[s.usr] = s.node_id
            if s.module and s.node_id not in id_has_def_module:
                id_to_module.setdefault(s.node_id, s.module)
    return usr_to_id, id_to_module


def resolve_cross_module_calls(
    results: list[TUResult],
    usr_to_id: dict[str, str],
    id_to_module: dict[str, str],
) -> list[dict]:
    """Emit EXTRACTED `calls` edges from USR-resolved call records, tagged by module."""
    # Bare-name fallback index: name -> set of definition node_ids.
    name_to_ids: dict[str, set[str]] = {}
    for res in results:
        for s in res.symbols:
            if s.kind in ("function", "method") and s.is_definition:
                # label is "name()" — strip the parens for name matching.
                nm = s.label[:-2] if s.label.endswith("()") else s.label
                name_to_ids.setdefault(nm, set()).add(s.node_id)

    edges: list[dict] = []
    seen: set[tuple] = set()

    for res in results:
        for c in res.calls:
            target_id = ""
            if c.callee_usr and c.callee_usr in usr_to_id:
                target_id = usr_to_id[c.callee_usr]
            elif c.callee_name and c.callee_name in name_to_ids:
                ids = name_to_ids[c.callee_name]
                if len(ids) == 1:  # single unambiguous definition
                    target_id = next(iter(ids))
            if not target_id:
                continue
            key = (c.caller_id, target_id)
            if c.caller_id == target_id or key in seen:
                continue
            seen.add(key)

            caller_mod = id_to_module.get(c.caller_id, "")
            callee_mod = id_to_module.get(target_id, "")
            cross = bool(caller_mod and callee_mod and caller_mod != callee_mod)
            edge = {
                "source": c.caller_id,
                "target": target_id,
                "relation": "calls",
                "context": "cross_module_call" if cross else "call",
                "confidence": "EXTRACTED",
                "confidence_score": 1.0,
                "source_file": c.source_file,
                "source_location": f"L{c.line}" if c.line else None,
                "weight": 1.0,
            }
            if cross:
                edge["metadata"] = {
                    "cross_module": True,
                    "caller_module": caller_mod,
                    "callee_module": callee_mod,
                }
            edges.append(edge)
    return edges
