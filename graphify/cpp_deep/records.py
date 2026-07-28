"""Intermediate records produced by the libclang pass, consumed by macro/crossmod/merge.

These are plain dataclasses (no clang types leak out) so the downstream stages —
and the tests — never need libclang imported. Every symbol carries both its Clang
USR (translation-unit-independent identity, used to link a call to the exact
definition across TUs/DLLs) and its Graphify canonical ``node_id`` (aligned to the
tree-sitter extractor so the two passes reinforce instead of fragment).

All record types support ``to_dict()`` / ``from_dict()`` for caching to disk so
large multi-TU projects can stream results through files instead of accumulating
everything in memory.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any


@dataclass
class SymbolRecord:
    """A defined or declared C/C++ symbol (function, method, class/struct)."""

    usr: str                      # Clang USR — stable cross-TU identity
    node_id: str                  # Graphify canonical id (tree-sitter-aligned)
    label: str
    kind: str                     # "function" | "method" | "class" | "struct" | "macro"
    source_file: str              # repo-relative posix path
    line: int
    module: str = ""              # owning DLL/exe/lib target
    is_definition: bool = False
    parent_id: str = ""           # container node id (file or class) for contains/method edge
    parent_relation: str = "contains"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SymbolRecord:
        return cls(**d)


@dataclass
class CallRecord:
    """A resolved call site: caller symbol -> callee (by USR when known)."""

    caller_id: str
    callee_usr: str = ""
    callee_name: str = ""
    source_file: str = ""
    line: int = 0
    via_macro: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CallRecord:
        return cls(**d)


@dataclass
class MacroRecord:
    """A macro definition and (optionally) what its expansions call."""

    node_id: str
    label: str
    source_file: str
    line: int
    is_function_like: bool = False
    module: str = ""
    file_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MacroRecord:
        return cls(**d)


@dataclass
class MacroUse:
    """A macro expansion site inside a function body (caller uses macro)."""

    caller_id: str
    macro_name: str
    source_file: str
    line: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MacroUse:
        return cls(**d)


@dataclass
class TUResult:
    """Everything extracted from one translation unit."""

    path: str
    module: str = ""
    symbols: list[SymbolRecord] = field(default_factory=list)
    calls: list[CallRecord] = field(default_factory=list)
    macros: list[MacroRecord] = field(default_factory=list)
    macro_uses: list[MacroUse] = field(default_factory=list)
    usr_to_id: dict[str, str] = field(default_factory=dict)
    diagnostics: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "module": self.module,
            "symbols": [s.to_dict() for s in self.symbols],
            "calls": [c.to_dict() for c in self.calls],
            "macros": [m.to_dict() for m in self.macros],
            "macro_uses": [u.to_dict() for u in self.macro_uses],
            "usr_to_id": dict(self.usr_to_id),
            "diagnostics": list(self.diagnostics),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TUResult:
        return cls(
            path=d.get("path", ""),
            module=d.get("module", ""),
            symbols=[SymbolRecord.from_dict(s) for s in d.get("symbols", [])],
            calls=[CallRecord.from_dict(c) for c in d.get("calls", [])],
            macros=[MacroRecord.from_dict(m) for m in d.get("macros", [])],
            macro_uses=[MacroUse.from_dict(u) for u in d.get("macro_uses", [])],
            usr_to_id=dict(d.get("usr_to_id", {})),
            diagnostics=list(d.get("diagnostics", [])),
        )
