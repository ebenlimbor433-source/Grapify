"""libclang wrapper: locate the shared library, parse translation units, and walk
Clang cursors into Graphify-shaped symbol/call/macro records.

Everything here is import-safe even when the ``clang`` Python package or the
``libclang`` shared library is absent: ``probe_libclang`` reports availability and
the parse functions raise a clear ``ClangUnavailable`` that callers already treat as
"skip, fall back to tree-sitter".

libclang is configured exactly once per process. The Python binding ships in two
shapes on PyPI:

  * ``libclang`` — bundles a prebuilt ``libclang`` shared library AND the ``clang``
    Python package; ``clang.cindex.Config`` finds the bundled library automatically.
  * ``clang`` — only the Python binding; needs a system ``libclang.(dll|so|dylib)``.

We support both: try the binding as-is first (covers the ``libclang`` wheel), then
fall back to searching common locations / ``GRAPHIFY_LIBCLANG`` for the ``clang``
wheel case.
"""
from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

_LOG = logging.getLogger(__name__)


class ClangUnavailable(RuntimeError):
    """Raised when a parse is attempted but libclang could not be initialized."""


# Process-wide init memo: None = not attempted, True/False = result.
_INIT_OK: bool | None = None
_INIT_DETAIL: str = "not initialized"

# Env override pointing directly at a libclang shared library file.
_LIB_ENV = "GRAPHIFY_LIBCLANG"


def _candidate_library_files() -> list[str]:
    """Best-effort list of libclang shared-library paths to try (order matters)."""
    cands: list[str] = []
    env = os.environ.get(_LIB_ENV, "").strip()
    if env:
        cands.append(env)

    # A `clang` / `clang-cl` on PATH usually sits beside or near the shared lib.
    for exe in ("clang", "clang-cl", "clangd"):
        found = shutil.which(exe)
        if found:
            base = Path(found).resolve().parent
            # bin/ -> ../lib on unix installs; dll sits in bin/ on Windows.
            for name in ("libclang.dll", "libclang.so", "libclang.dylib"):
                cands.append(str(base / name))
                cands.append(str(base.parent / "lib" / name))

    # Common fixed locations.
    common = [
        r"C:\Program Files\LLVM\bin\libclang.dll",
        r"C:\Program Files (x86)\LLVM\bin\libclang.dll",
        "/usr/lib/llvm/lib/libclang.so",
        "/usr/lib/x86_64-linux-gnu/libclang-1.so",
        "/usr/local/opt/llvm/lib/libclang.dylib",
        "/Library/Developer/CommandLineTools/usr/lib/libclang.dylib",
    ]
    cands.extend(common)
    # De-dup preserving order, keep only existing files.
    seen: set[str] = set()
    out: list[str] = []
    for c in cands:
        if c and c not in seen and Path(c).is_file():
            seen.add(c)
            out.append(c)
    return out


def _init_clang() -> tuple[bool, str]:
    """Initialize clang.cindex once; return (ok, detail). Never raises."""
    global _INIT_OK, _INIT_DETAIL
    if _INIT_OK is not None:
        return _INIT_OK, _INIT_DETAIL

    try:
        from clang import cindex
    except Exception as exc:
        _INIT_OK, _INIT_DETAIL = False, f"python 'clang' binding not importable: {exc}"
        return _INIT_OK, _INIT_DETAIL

    # 1) Try the binding as shipped (the `libclang` wheel bundles the library and
    #    resolves it here without any explicit path).
    try:
        idx = cindex.Index.create()
        del idx
        _INIT_OK, _INIT_DETAIL = True, "libclang via bundled/binding default"
        return _INIT_OK, _INIT_DETAIL
    except Exception:
        pass

    # 2) Fall back to explicitly pointing at a discovered library file.
    for lib in _candidate_library_files():
        try:
            cindex.Config.set_library_file(lib)
            idx = cindex.Index.create()
            del idx
            _INIT_OK, _INIT_DETAIL = True, f"libclang at {lib}"
            return _INIT_OK, _INIT_DETAIL
        except Exception:
            # Config is process-global; once set_library_file is called it can't be
            # meaningfully reset, but a failed create means this lib was wrong. Keep
            # trying — a later successful set overrides the path.
            continue

    _INIT_OK, _INIT_DETAIL = False, (
        "no usable libclang shared library found "
        f"(set {_LIB_ENV} or `pip install 'graphifyy[cpp]'`)"
    )
    return _INIT_OK, _INIT_DETAIL


def probe_libclang() -> tuple[bool, str]:
    """Public availability probe used by the package gate. Never raises."""
    return _init_clang()


def _require_clang():
    ok, detail = _init_clang()
    if not ok:
        raise ClangUnavailable(detail)
    from clang import cindex
    return cindex


# ── Translation-unit parsing → records ───────────────────────────────────────


def parse_translation_unit(unit, root: Path, stem_of=None, file_id_of=None,
                           ignore_filter=None) -> "TUResult":
    """Parse one TranslationUnit into a TUResult of symbols/calls/macros.

    ``unit`` is a ``compile_db.TranslationUnit``. ``root`` relativizes source paths so
    node IDs match the tree-sitter side (which stores repo-relative source_file).

    ``stem_of`` (optional) maps a resolved absolute source path to the exact SYMBOL
    STEM the tree-sitter baseline used for that file (``_file_stem(path)`` run through
    make_id). Keying symbol ids off this guarantees byte-identical ids regardless of
    the baseline's cache_root. ``file_id_of`` similarly maps to the baseline FILE-NODE
    id, used as the parent of `contains` edges for newly-added nodes. When either is
    absent, ids fall back to a root-relativized derivation.

    ``ignore_filter`` (optional) returns True for paths that should be excluded
    (matching .graphifyignore/.gitignore patterns), preventing symbols from
    ignored headers being recorded as graph nodes.
    """
    cindex = _require_clang()
    from graphify.cpp_deep.records import (
        CallRecord, MacroRecord, MacroUse, SymbolRecord, TUResult,
    )
    from graphify.cpp_deep.usr_id import canonical_stem
    from graphify.ids import make_id

    result = TUResult(path=str(unit.path), module=unit.module)

    # Resolve a source file to (symbol_stem, file_node_id) aligned to the baseline.
    def _ids_for(abs_src: str) -> tuple[str, str]:
        stem = ""
        file_id = ""
        rp = None
        try:
            rp = Path(abs_src).resolve()
        except Exception:
            rp = None
        if stem_of is not None and rp is not None:
            try:
                stem = stem_of(rp) or ""
            except Exception:
                stem = ""
        if file_id_of is not None and rp is not None:
            try:
                file_id = file_id_of(rp) or ""
            except Exception:
                file_id = ""
        if not stem:
            stem = canonical_stem(_rel(abs_src))
        if not file_id:
            file_id = make_id(stem)
        return stem, file_id

    def _file_node_id(abs_src: str) -> str:
        return _ids_for(abs_src)[1]

    def _file_symbol_id(abs_src: str, name: str) -> str:
        return make_id(_ids_for(abs_src)[0], name)

    def _type_id(abs_src: str, qualified_parts: list[str]) -> str:
        return make_id(_ids_for(abs_src)[0], *qualified_parts)

    def _member_symbol_id(class_id: str, name: str) -> str:
        return make_id(class_id, name)




    index = cindex.Index.create()
    # DETAILED_PROCESSING_RECORD is what surfaces macro definitions and
    # expansions as cursors; without it the preprocessor is invisible (the exact
    # tree-sitter gap we're closing). Function bodies are kept (default) because we
    # need the CALL_EXPR sites inside them.
    opts = (
        cindex.TranslationUnit.PARSE_DETAILED_PROCESSING_RECORD
        | cindex.TranslationUnit.PARSE_INCOMPLETE
    )
    try:
        tu = index.parse(str(unit.path), args=unit.args, options=opts)
    except Exception as exc:
        result.diagnostics.append(f"parse failed: {exc}")
        return result

    for diag in tu.diagnostics:
        # Only keep errors; warnings are noise for our purposes.
        if diag.severity >= cindex.Diagnostic.Error:
            result.diagnostics.append(str(diag.spelling))

    tu_file = str(unit.path)

    def _rel(path: str) -> str:
        try:
            return Path(path).resolve().relative_to(root).as_posix()
        except Exception:
            return Path(path).as_posix()

    def _in_corpus(cursor) -> bool:
        """Only record symbols physically located in a file under the scan root
        AND not excluded by .graphifyignore / .gitignore. System headers and
        user-ignored generated files must NOT become nodes."""
        loc = cursor.location
        if loc is None or loc.file is None:
            return False
        fpath = Path(loc.file.name)
        try:
            fpath.resolve().relative_to(root)
        except Exception:
            return False
        if ignore_filter is not None and ignore_filter(fpath):
            return False
        return True

    # Track enclosing function so calls attribute to the right caller.
    _CURSORKIND = cindex.CursorKind

    # (file_basename, start_line, end_line, function_node_id) for correlating
    # TU-level MACRO_INSTANTIATION cursors back to the function they appear in.
    func_extents: list[tuple[str, int, int, str]] = []

    def _qualified_parents(cursor) -> list[str]:
        """Namespace/class chain above a cursor, outermost first (for type ids)."""
        parts: list[str] = []
        p = cursor.semantic_parent
        while p is not None and p.kind in (
            _CURSORKIND.NAMESPACE, _CURSORKIND.CLASS_DECL,
            _CURSORKIND.STRUCT_DECL, _CURSORKIND.CLASS_TEMPLATE,
        ):
            if p.spelling:
                parts.append(p.spelling)
            p = p.semantic_parent
        parts.reverse()
        return parts

    def _record_symbol(cursor, kind: str, node_id: str, parent_id: str, parent_rel: str):
        loc = cursor.location
        rec = SymbolRecord(
            usr=cursor.get_usr() or "",
            node_id=node_id,
            label=_symbol_label(cursor, kind),
            kind=kind,
            source_file=_rel(loc.file.name) if loc and loc.file else "",
            line=loc.line if loc else 0,
            module=unit.module,
            is_definition=cursor.is_definition(),
            parent_id=parent_id,
            parent_relation=parent_rel,
        )
        result.symbols.append(rec)
        if rec.usr:
            # Prefer a definition's id for the usr mapping; keep first decl otherwise.
            if rec.is_definition or rec.usr not in result.usr_to_id:
                result.usr_to_id[rec.usr] = node_id
        return rec

    def _symbol_label(cursor, kind: str) -> str:
        name = cursor.spelling or "?"
        if kind in ("function", "method"):
            return f"{name}()"
        return name

    def _walk(cursor, enclosing_id: str | None):
        for child in cursor.get_children():
            k = child.kind

            # Class / struct.
            if k in (_CURSORKIND.CLASS_DECL, _CURSORKIND.STRUCT_DECL,
                     _CURSORKIND.CLASS_TEMPLATE):
                if _in_corpus(child) and child.spelling:
                    src = child.location.file.name
                    parents = _qualified_parents(child)
                    nid = _type_id(src, parents + [child.spelling])
                    kind = "class" if k != _CURSORKIND.STRUCT_DECL else "struct"
                    file_id = _file_node_id(src)
                    _record_symbol(child, kind, nid, file_id, "contains")
                    _walk(child, nid)
                else:
                    _walk(child, enclosing_id)
                continue

            # Namespace: descend, no node (matches tree-sitter which makes no
            # namespace node for C++).
            if k == _CURSORKIND.NAMESPACE:
                _walk(child, enclosing_id)
                continue

            # Function / method.
            if k in (_CURSORKIND.FUNCTION_DECL, _CURSORKIND.CXX_METHOD,
                     _CURSORKIND.FUNCTION_TEMPLATE, _CURSORKIND.CONSTRUCTOR,
                     _CURSORKIND.DESTRUCTOR):
                if _in_corpus(child) and child.spelling:
                    src = child.location.file.name
                    sem_parent = child.semantic_parent
                    is_method = (
                        sem_parent is not None
                        and sem_parent.kind in (
                            _CURSORKIND.CLASS_DECL, _CURSORKIND.STRUCT_DECL,
                            _CURSORKIND.CLASS_TEMPLATE,
                        )
                    )
                    if is_method and sem_parent.spelling:
                        parents = _qualified_parents(sem_parent) + [sem_parent.spelling]
                        # The class may be declared in a header; key the method off
                        # the class's own declaration file for TU-independent ids.
                        cls_src = (sem_parent.location.file.name
                                   if sem_parent.location and sem_parent.location.file
                                   else src)
                        cls_id = _type_id(cls_src, parents)
                        nid = _member_symbol_id(cls_id, child.spelling)
                        rec = _record_symbol(child, "method", nid, cls_id, "method")
                    else:
                        nid = _file_symbol_id(src, child.spelling)
                        file_id = _file_node_id(src)
                        rec = _record_symbol(child, "function", nid, file_id, "contains")
                    # Walk the body for calls, attributing to this function.
                    _walk_calls(child, nid)
                    # Record extent so TU-level macro instantiations can be attributed
                    # back to this function (MACRO_INSTANTIATION cursors are NOT AST
                    # children of the function, so a body walk misses them).
                    ext = child.extent
                    if ext and ext.start.file and ext.end.file:
                        func_extents.append((
                            Path(ext.start.file.name).resolve().as_posix(),
                            ext.start.line, ext.end.line, nid,
                        ))
                continue

            # Macro definition.
            if k == _CURSORKIND.MACRO_DEFINITION:
                if _in_corpus(child) and child.spelling:
                    src = child.location.file.name
                    mid = _file_symbol_id(src, child.spelling)
                    is_fn_like = _macro_is_function_like(child)
                    result.macros.append(MacroRecord(
                        node_id=mid,
                        label=child.spelling,
                        source_file=_rel(src),
                        line=child.location.line,
                        is_function_like=is_fn_like,
                        module=unit.module,
                        file_id=_file_node_id(src),
                    ))
                continue

            # Anything else: descend.
            _walk(child, enclosing_id)

    def _walk_calls(func_cursor, caller_id: str):
        """Collect CALL_EXPR and macro-expansion sites inside a function body.

        Because clang parses the POST-expansion AST, a function-like macro that
        expands to a real call (``LOG(x)`` -> ``log_write(x)``) already surfaces the
        expanded CALL_EXPR here — that is the macro-expansion win the tree-sitter
        baseline can't produce. We ALSO record the MACRO_INSTANTIATION so the graph
        keeps the macro provenance (caller -> macro node), not just the expanded call.
        """
        for node in func_cursor.walk_preorder():
            if node.kind == _CURSORKIND.CALL_EXPR:
                callee = node.referenced
                if callee is not None:
                    result.calls.append(CallRecord(
                        caller_id=caller_id,
                        callee_usr=callee.get_usr() or "",
                        callee_name=callee.spelling or (node.spelling or ""),
                        source_file=_rel(node.location.file.name) if node.location and node.location.file else "",
                        line=node.location.line if node.location else 0,
                    ))
                elif node.spelling:
                    # Unresolved (e.g. through a function pointer) — keep the name.
                    result.calls.append(CallRecord(
                        caller_id=caller_id,
                        callee_name=node.spelling,
                        source_file=_rel(node.location.file.name) if node.location and node.location.file else "",
                        line=node.location.line if node.location else 0,
                    ))
            # MACRO_INSTANTIATION cursors are collected at TU level (see below),
            # not here — they are not AST children of the function body.

    def _macro_is_function_like(cursor) -> bool:
        # Newer bindings expose is_macro_function_like(); older ones don't, so fall
        # back to token inspection: a function-like macro has '(' immediately after
        # the name with NO whitespace (``FOO(x)`` vs object-like ``FOO (x)``).
        is_fn = getattr(cursor, "is_macro_function_like", None)
        if callable(is_fn):
            try:
                return bool(cursor.is_macro_function_like())
            except Exception:
                pass
        try:
            toks = list(cursor.get_tokens())
            if len(toks) >= 2 and toks[1].spelling == "(":
                name_tok, paren_tok = toks[0], toks[1]
                # Adjacent (no gap) => function-like.
                return (name_tok.extent.end.line == paren_tok.extent.start.line
                        and name_tok.extent.end.column == paren_tok.extent.start.column)
        except Exception:
            pass
        return False

    # ── walk + macro-use pass ────────────────────────────────────────────
    # Walk the main AST first, then do a single TU-level pass for macro
    # instantiations (MACRO_INSTANTIATION cursors are NOT children of
    # function bodies so the per-function _walk_calls misses them).
    try:
        _walk(tu.cursor, None)
    except Exception as exc:
        result.diagnostics.append(f"walk failed: {exc}")

    known_macros = {m.label for m in result.macros}
    extents_by_line = sorted(func_extents, key=lambda e: e[2] - e[1]) if func_extents else []

    if known_macros and extents_by_line:
        try:
            for node in tu.cursor.walk_preorder():
                if node.kind != _CURSORKIND.MACRO_INSTANTIATION:
                    continue
                loc = node.location
                if not (loc and loc.file):
                    continue
                if not node.spelling or node.spelling not in known_macros:
                    continue
                fname = Path(loc.file.name).resolve().as_posix()
                line = loc.line
                for ext_file, start, end, fid in extents_by_line:
                    if ext_file == fname and start <= line <= end:
                        result.macro_uses.append(MacroUse(
                            caller_id=fid,
                            macro_name=node.spelling,
                            source_file=_rel(loc.file.name),
                            line=line,
                        ))
                        break
        except Exception as exc:
            result.diagnostics.append(f"macro-use pass failed: {exc}")

    # ── dispose the native TranslationUnit (critical for memory) ─────────
    # libclang holds the entire preprocessed AST (millions of nodes for
    # header-heavy TUs) in native memory via a CXTranslationUnit handle.
    # Python's __del__ calls clang_disposeTranslationUnit() eventually, but
    # GC of __del__ objects is slow and unreliable under memory pressure.
    # Explicit dispose + dereference lets the OS reclaim pages synchronously
    # before we move to the next TU.
    try:
        tu.cursor._tu = None
    except Exception:
        pass
    try:
        del tu
    except Exception:
        pass

    return result

