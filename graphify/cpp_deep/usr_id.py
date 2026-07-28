"""Map Clang USRs and symbol locations to Graphify canonical node IDs.

The whole point of the deep pass is to collapse the *header duplication* problem:
one symbol declared in ``foo.h`` and included by dozens of ``.c`` files must become
ONE node, and it must share its ID with whatever the tree-sitter baseline produced
for the same symbol so the two passes reinforce instead of fragment.

Graphify's code-node dedup is ID-only (``dedup.py`` skips label-merge for
``file_type == "code"``), so ID agreement is the entire mechanism. The tree-sitter
extractor builds symbol IDs as ``make_id(file_stem, name)`` where ``file_stem`` is
the source file's repo-relative path with the extension dropped
(``graphify.extractors.base._file_stem``). We reproduce that exact recipe here, but
anchor it to the symbol's *canonical declaration location* rather than the
translation unit currently being compiled — that is what makes the ID
TU-independent: no matter which ``.c`` pulled in ``foo.h``, a function declared in
``foo.h`` keys to ``make_id("<...>/foo", name)``.

For C++ methods the tree-sitter side keys members as ``make_id(class_id, name)``
where ``class_id = make_id(stem, ...namespace..., class_name)``. We mirror that by
composing the semantic parent chain from Clang's semantic parents.
"""
from __future__ import annotations

from pathlib import Path

from graphify.ids import make_id

# Reuse the exact stem recipe the tree-sitter extractor uses for node IDs, so a
# clang-derived ID for the same symbol in the same file is byte-identical.
from graphify.extractors.base import _file_stem


def canonical_stem(source_file: str | Path, root: Path | None = None) -> str:
    """Repo-relative, extension-dropped stem for a file, matching the AST side.

    ``root`` relativizes an absolute path the same way ``extract()`` does before it
    persists IDs (the AST extractor's post-pass re-derives the repo-relative form
    from ``source_file``). When ``root`` is None or relativization fails, the path is
    used as-is (already relative), which still matches the AST side for in-repo files.
    """
    p = Path(source_file)
    if root is not None and p.is_absolute():
        try:
            p = p.relative_to(root)
        except ValueError:
            pass
    return _file_stem(p)


def file_symbol_id(source_file: str | Path, name: str, root: Path | None = None) -> str:
    """ID for a free function / file-level symbol: ``make_id(stem, name)``.

    Matches ``_extract_generic``'s free-function id (extract.py ~L4473).
    """
    return make_id(canonical_stem(source_file, root), name)


def member_symbol_id(class_id: str, name: str) -> str:
    """ID for a class/struct member, matching the AST side ``make_id(class_id, name)``."""
    return make_id(class_id, name)


def type_id(source_file: str | Path, qualified_parts: list[str], root: Path | None = None) -> str:
    """ID for a class/struct/namespaced type.

    Mirrors the AST side ``make_id(stem, *namespace, class_name)`` (extract.py ~L3646
    for C++ class/struct nodes) so a clang type node lands on the same id as its
    tree-sitter counterpart.
    """
    return make_id(canonical_stem(source_file, root), *qualified_parts)


def file_node_id(source_file: str | Path, root: Path | None = None) -> str:
    """ID for the file node itself. AST side is ``make_id(str(path))`` on the
    repo-relative path (the source_file it later relativizes to)."""
    return make_id(canonical_stem(source_file, root))
