#!/usr/bin/env python3
"""Compare the Roslyn probe output against graphify's tree-sitter graph.

Measures, on the SAME project, how much a Roslyn-backed C# deep pass would improve
the two metrics that quantified the baseline's failure:

  - cross-assembly call coverage (baseline: 1.8%)
  - isolated-method rate         (baseline: 48%)
  - dangling-to-stub call rate   (baseline: 53%)

Usage:
  python compare_roslyn_vs_treesitter.py <roslyn_out_dir> <graphify-out/graph.json>

<roslyn_out_dir> holds calls.json + symbols.json + summary.json from RoslynProbe.
Prints a side-by-side table; makes no changes.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def roslyn_metrics(out_dir: Path) -> dict:
    calls = _load(out_dir / "calls.json")
    symbols = _load(out_dir / "symbols.json")

    total = len(calls)
    cross = sum(1 for c in calls if c.get("IsCrossAssembly"))
    in_source = sum(1 for c in calls if c.get("CalleeInSource"))
    ext = sum(1 for c in calls if c.get("IsExtension"))

    defined = [s for s in symbols if s.get("Defined")]
    callers = {c["Caller"] for c in calls}
    callees = {c["Callee"] for c in calls}
    defined_keys = {s["Key"] for s in defined}
    isolated = sum(1 for k in defined_keys if k not in callers and k not in callees)

    n_def = max(len(defined_keys), 1)
    return {
        "engine": "Roslyn (semantic)",
        "unique_call_edges": total,
        "cross_assembly_pct": 100 * cross / max(total, 1),
        "callee_in_source_pct": 100 * in_source / max(total, 1),
        "callee_external_pct": 100 * (total - in_source) / max(total, 1),
        "extension_method_calls": ext,
        "defined_methods": len(defined_keys),
        "isolated_method_pct": 100 * isolated / n_def,
    }


def treesitter_metrics(graph_json: Path) -> dict:
    g = _load(graph_json)
    nodes = g.get("nodes", [])
    links = g.get("links", g.get("edges", []))
    nid2 = {n.get("id"): n for n in nodes}

    calls = [e for e in links if e.get("relation") == "calls"]
    total = len(calls)

    def is_source(n):
        return n and str(n.get("source_file", "")).lower().endswith(".cs")

    in_source = sum(1 for e in calls if is_source(nid2.get(e.get("target"))))

    # Isolated methods: labels like ".Foo()".
    method_ids = {
        n["id"] for n in nodes
        if str(n.get("label", "")).startswith(".") and str(n.get("label", "")).endswith("()")
    }
    callers = {e.get("source") for e in calls}
    callees = {e.get("target") for e in calls}
    isolated = sum(1 for m in method_ids if m not in callers and m not in callees)

    return {
        "engine": "tree-sitter (baseline)",
        "unique_call_edges": total,
        "cross_assembly_pct": None,  # baseline has no assembly awareness; measured separately
        "callee_in_source_pct": 100 * in_source / max(total, 1),
        "callee_external_pct": 100 * (total - in_source) / max(total, 1),
        "extension_method_calls": 0,  # baseline can't resolve extension dispatch
        "defined_methods": len(method_ids),
        "isolated_method_pct": 100 * isolated / max(len(method_ids), 1),
    }


def _fmt(v):
    if v is None:
        return "n/a"
    if isinstance(v, float):
        return f"{v:.1f}%"
    return f"{v:,}"


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    out_dir = Path(sys.argv[1])
    graph_json = Path(sys.argv[2])

    ts = treesitter_metrics(graph_json)
    rx = roslyn_metrics(out_dir)

    rows = [
        ("call edges", "unique_call_edges"),
        ("cross-assembly %", "cross_assembly_pct"),
        ("callee in-source %", "callee_in_source_pct"),
        ("callee external/stub %", "callee_external_pct"),
        ("extension-method calls", "extension_method_calls"),
        ("defined methods", "defined_methods"),
        ("ISOLATED method %", "isolated_method_pct"),
    ]

    w = 26
    print(f"\n{'metric':<{w}} {'tree-sitter':>20} {'Roslyn':>20}")
    print("-" * (w + 42))
    for label, key in rows:
        print(f"{label:<{w}} {_fmt(ts[key]):>20} {_fmt(rx[key]):>20}")
    print("\nLower ISOLATED% and external/stub%, higher cross-assembly% and in-source% = better.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
