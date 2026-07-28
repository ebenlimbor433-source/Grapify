"""Data structures for C# semantic extraction results.

Each parsed C# file yields a FileResult containing symbols (classes, methods,
properties, fields) and edges (calls, inherits, implements, references).

These records are serialised to JSON for caching and later merged into the
main graphify graph.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any


@dataclass
class SymbolRecord:
    """A single C# symbol (class, method, property, field, etc.)."""
    nid: str           # Graphify node ID (aligned with tree-sitter baseline)
    label: str         # Symbol name (e.g., "DoWork")
    kind: str          # "class", "method", "property", "field", "enum", "struct", "interface"
    fqn: str           # Fully qualified name (e.g., "MyApp.Services.Worker.DoWork")
    source_file: str   # Absolute source file path
    line: int          # Declaration line number
    accessibility: str  # "public", "private", "protected", "internal"
    is_static: bool
    is_partial: bool   # True for partial class/method members
    parent_nid: str | None = None  # Parent class/struct nid (for members)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "nid": self.nid,
            "label": self.label,
            "kind": self.kind,
            "fqn": self.fqn,
            "source_file": self.source_file,
            "line": self.line,
            "accessibility": self.accessibility,
            "is_static": self.is_static,
            "is_partial": self.is_partial,
            "parent_nid": self.parent_nid,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SymbolRecord":
        field_names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in field_names})


@dataclass
class EdgeRecord:
    """A semantic edge (call, inheritance, implementation, reference)."""
    source_nid: str    # Caller/derived symbol nid
    target_nid: str    # Callee/base symbol nid (may be stub if not resolved)
    relation: str      # "calls", "inherits", "implements", "references", "extends"
    source_file: str   # Source file where the edge originates
    line: int          # Line number of the edge
    context: str = ""  # Additional context (e.g., "virtual_call", "extension_method")
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_nid": self.source_nid,
            "target_nid": self.target_nid,
            "relation": self.relation,
            "source_file": self.source_file,
            "line": self.line,
            "context": self.context,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "EdgeRecord":
        field_names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in field_names})


@dataclass
class FileResult:
    """Extraction result for a single C# file."""
    path: str                          # Absolute file path
    symbols: list[SymbolRecord]        # Declared symbols in this file
    edges: list[EdgeRecord]            # Edges originating from this file
    diagnostics: list[str]             # Roslyn diagnostics (errors/warnings)
    elapsed_s: float = 0.0             # Parse time in seconds

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "symbols": [s.to_dict() for s in self.symbols],
            "edges": [e.to_dict() for e in self.edges],
            "diagnostics": self.diagnostics,
            "elapsed_s": self.elapsed_s,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "FileResult":
        return cls(
            path=d["path"],
            symbols=[SymbolRecord.from_dict(s) for s in d.get("symbols", [])],
            edges=[EdgeRecord.from_dict(e) for e in d.get("edges", [])],
            diagnostics=d.get("diagnostics", []),
            elapsed_s=d.get("elapsed_s", 0.0),
        )