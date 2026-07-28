"""End-to-end integration test for the deep C/C++ pass over a multi-DLL project.

Builds a small two-module Visual Studio-style corpus (UtilLib + AppExe, headers
separated from sources, a function-like macro, and a cross-module call) and asserts
the four enhancement goals:

  a. full call-chain traversal incl. macro expansion + cross-DLL calls,
  b. no duplicate header nodes (one node per symbol despite header inclusion),
  c. precise EXTRACTED edges replacing baseline INFERRED guesses.

Skipped when libclang is unavailable (the enhancement is opt-in and degrades to
tree-sitter, which these assertions don't cover).
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from graphify.cpp_deep.clang_index import probe_libclang

_LIBCLANG_OK, _DETAIL = probe_libclang()
pytestmark = pytest.mark.skipif(
    not _LIBCLANG_OK, reason=f"libclang unavailable: {_DETAIL}"
)


@pytest.fixture(autouse=True)
def _restore_cpp_deep_env():
    """Save/restore GRAPHIFY_CPP_DEEP so a test enabling the pass can't leak the flag
    into unrelated tests (the resolver is process-global and re-checks the env at run
    time, so a stray '1' would make it fire on every later C/C++ corpus)."""
    prev = os.environ.get("GRAPHIFY_CPP_DEEP")
    prev_db = os.environ.get("GRAPHIFY_CPP_COMPILE_DB")
    try:
        yield
    finally:
        for k, v in (("GRAPHIFY_CPP_DEEP", prev), ("GRAPHIFY_CPP_COMPILE_DB", prev_db)):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _vcxproj(target: str, sources: list[str], includes: str = "") -> str:
    inc = (
        f"  <ItemDefinitionGroup><ClCompile>"
        f"<AdditionalIncludeDirectories>{includes}</AdditionalIncludeDirectories>"
        f"</ClCompile></ItemDefinitionGroup>"
        if includes else ""
    )
    src_items = "".join(f'    <ClCompile Include="{s}" />\n' for s in sources)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Project xmlns="http://schemas.microsoft.com/developer/msbuild/2003">\n'
        f"  <PropertyGroup><TargetName>{target}</TargetName></PropertyGroup>\n"
        f"{inc}\n"
        "  <ItemGroup>\n"
        f"{src_items}"
        "  </ItemGroup>\n"
        "</Project>\n"
    )


@pytest.fixture
def multi_dll_project(tmp_path: Path) -> Path:
    # Module UtilLib: header-declared, source-defined helper + a function-like macro.
    (tmp_path / "util").mkdir()
    (tmp_path / "util" / "util.h").write_text(
        "int helper(int x);\n"
        "#define DOUBLE(x) ((x) * 2)\n"
    )
    (tmp_path / "util" / "util.c").write_text(
        '#include "util.h"\n'
        "int helper(int x) { return x + 1; }\n"
    )
    (tmp_path / "util" / "UtilLib.vcxproj").write_text(
        _vcxproj("UtilLib", ["util.c"])
    )

    # Module AppExe: calls helper across the module boundary and expands DOUBLE.
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.c").write_text(
        '#include "../util/util.h"\n'
        "int compute(int n) {\n"
        "    int a = helper(n);\n"
        "    return DOUBLE(a) + helper(a);\n"
        "}\n"
        "int main(void) { return compute(5); }\n"
    )
    (tmp_path / "app" / "AppExe.vcxproj").write_text(
        _vcxproj("AppExe", ["main.c"], includes="../util")
    )
    return tmp_path


def _run_extract(project: Path, enabled: bool) -> dict:
    if enabled:
        os.environ["GRAPHIFY_CPP_DEEP"] = "1"
    else:
        os.environ.pop("GRAPHIFY_CPP_DEEP", None)
    # Fresh import path each time; extract() reads the env at call time.
    import graphify.extract as extract
    files = [
        project / "util" / "util.c",
        project / "util" / "util.h",
        project / "app" / "main.c",
    ]
    return extract.extract(files, cache_root=project)


def _node(nodes, nid):
    return next((n for n in nodes if n.get("id") == nid), None)


def _by_label(nodes, label):
    return next((n for n in nodes if n.get("label") == label), None)


def _macro_node(nodes):
    return next((n for n in nodes if n.get("type") == "macro"), None)


def test_macro_node_created(multi_dll_project):
    """(a) A function-like macro becomes a first-class node — baseline makes none."""
    res = _run_extract(multi_dll_project, enabled=True)
    macro = _macro_node(res["nodes"])
    assert macro is not None, "DOUBLE macro should be a node"
    assert macro.get("label") == "DOUBLE"
    assert (macro.get("metadata") or {}).get("function_like") is True


def test_macro_expansion_edge(multi_dll_project):
    """(a) The function expanding DOUBLE has a `uses` edge to the macro node."""
    res = _run_extract(multi_dll_project, enabled=True)
    macro = _macro_node(res["nodes"])
    assert macro is not None
    compute = _by_label(res["nodes"], "compute()")
    assert compute is not None
    uses = [
        e for e in res["edges"]
        if e.get("relation") == "uses" and e.get("target") == macro["id"]
    ]
    assert uses, "compute() should record a `uses` edge to DOUBLE"
    assert any(e.get("source") == compute["id"] for e in uses)


def test_no_duplicate_header_nodes(multi_dll_project):
    """(b) helper is ONE node despite being declared in util.h and defined in util.c."""
    res = _run_extract(multi_dll_project, enabled=True)
    helpers = [n for n in res["nodes"] if n.get("label") == "helper()"]
    assert len(helpers) == 1, f"expected 1 helper node, got {len(helpers)}: {helpers}"


def test_cross_module_call_chain(multi_dll_project):
    """(a) main -> compute -> helper spans AppExe -> UtilLib as EXTRACTED calls."""
    res = _run_extract(multi_dll_project, enabled=True)
    calls = {
        (e["source"], e["target"]): e
        for e in res["edges"] if e.get("relation") == "calls"
    }
    main_id = _by_label(res["nodes"], "main()")["id"]
    compute_id = _by_label(res["nodes"], "compute()")["id"]
    helper_id = _by_label(res["nodes"], "helper()")["id"]
    # Full chain present.
    assert (main_id, compute_id) in calls
    assert (compute_id, helper_id) in calls

    # The cross-module hop is tagged and EXTRACTED.
    cross = calls[(compute_id, helper_id)]
    assert cross["confidence"] == "EXTRACTED"
    assert cross.get("context") == "cross_module_call"
    meta = cross.get("metadata") or {}
    assert meta.get("caller_module") == "AppExe"
    assert meta.get("callee_module") == "UtilLib"


def test_helper_tagged_with_defining_module(multi_dll_project):
    """(b/a) helper is owned by UtilLib (its definition), not AppExe (a caller)."""
    res = _run_extract(multi_dll_project, enabled=True)
    helper = next(n for n in res["nodes"] if n.get("label") == "helper()")
    assert (helper.get("metadata") or {}).get("module") == "UtilLib"


def test_disabled_leaves_baseline_unchanged(multi_dll_project):
    """Gate off => no macro node, no cross-module metadata (tree-sitter baseline)."""
    res = _run_extract(multi_dll_project, enabled=False)
    assert _macro_node(res["nodes"]) is None
    assert not any(
        (e.get("metadata") or {}).get("cross_module")
        for e in res["edges"]
    )


def test_id_alignment_external_cache_root(multi_dll_project, tmp_path_factory):
    """Header dedup must hold even when the baseline runs with an EXTERNAL cache_root
    (the `--out DIR` case): baseline ids are then absolute-path-based, and cpp_deep
    must key off the SAME stem via the baseline's own symbol nodes, not a guessed
    root. Regression for the split-node bug where helper() appeared 2-3 times."""
    os.environ["GRAPHIFY_CPP_DEEP"] = "1"
    import graphify.extract as extract
    external = tmp_path_factory.mktemp("out_root")
    files = [
        multi_dll_project / "util" / "util.c",
        multi_dll_project / "util" / "util.h",
        multi_dll_project / "app" / "main.c",
    ]
    res = extract.extract(files, cache_root=external)
    helpers = [n for n in res["nodes"] if n.get("label") == "helper()"]
    assert len(helpers) == 1, f"expected 1 helper node under external root, got {len(helpers)}"
    assert (helpers[0].get("metadata") or {}).get("module") == "UtilLib"


def _vcx_inc(target: str, source: str, includes: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Project xmlns="http://schemas.microsoft.com/developer/msbuild/2003">\n'
        f"  <PropertyGroup><TargetName>{target}</TargetName></PropertyGroup>\n"
        "  <ItemDefinitionGroup><ClCompile>"
        f"<AdditionalIncludeDirectories>{includes}</AdditionalIncludeDirectories>"
        "</ClCompile></ItemDefinitionGroup>\n"
        f'  <ItemGroup><ClCompile Include="{source}" /></ItemGroup>\n'
        "</Project>\n"
    )


@pytest.fixture
def split_header_projects(tmp_path: Path) -> Path:
    """Three nested projects using the standard include/ + src/ split layout, where a
    header lives in a DIFFERENT directory than its source — the layout that breaks
    stem-only alignment and must be collapsed by USR instead."""
    # libmath: include/math.h declares add(); src/math.c defines it.
    (tmp_path / "libmath" / "include").mkdir(parents=True)
    (tmp_path / "libmath" / "src").mkdir()
    (tmp_path / "libmath" / "include" / "math.h").write_text(
        "int add(int a, int b);\n#define SQUARE(x) ((x)*(x))\n"
    )
    (tmp_path / "libmath" / "src" / "math.c").write_text(
        '#include "math.h"\nint add(int a, int b) { return a + b; }\n'
    )
    (tmp_path / "libmath" / "LibMath.vcxproj").write_text(
        _vcx_inc("LibMath", "src/math.c", "../include")
    )
    # libutil: calls add() across projects.
    (tmp_path / "libutil" / "include").mkdir(parents=True)
    (tmp_path / "libutil" / "src").mkdir()
    (tmp_path / "libutil" / "include" / "util.h").write_text("int compute(int n);\n")
    (tmp_path / "libutil" / "src" / "util.c").write_text(
        '#include "util.h"\n#include "../../libmath/include/math.h"\n'
        "int compute(int n) { return add(n, SQUARE(n)); }\n"
    )
    (tmp_path / "libutil" / "LibUtil.vcxproj").write_text(
        _vcx_inc("LibUtil", "src/util.c", "../include;../../libmath/include")
    )
    # app: calls compute().
    (tmp_path / "app" / "src").mkdir(parents=True)
    (tmp_path / "app" / "src" / "main.c").write_text(
        '#include "../../libutil/include/util.h"\nint main() { return compute(5); }\n'
    )
    (tmp_path / "app" / "App.vcxproj").write_text(
        _vcx_inc("App", "src/main.c", "../../libutil/include")
    )
    return tmp_path


def test_dot_path_multiproject_autodiscovery(split_header_projects):
    """`.`-style whole-tree scan across nested projects with include/+src/ split:
    (b) NO duplicate symbol nodes despite headers in a different dir than sources and
    included cross-project; (a) the full cross-project call chain is present. This is
    the real-world 'point at a folder of many C++ projects' scenario."""
    os.environ["GRAPHIFY_CPP_DEEP"] = "1"
    import graphify.extract as extract

    # Mirror a `graphify extract .` whole-tree scan.
    files = extract.collect_files(split_header_projects)
    res = extract.extract(files, cache_root=split_header_projects)
    nodes, edges = res["nodes"], res["edges"]

    # (b) One node per symbol — the include/+src/ split must not fork add()/compute().
    assert sum(1 for n in nodes if n.get("label") == "add()") == 1
    assert sum(1 for n in nodes if n.get("label") == "compute()") == 1

    # Each tagged with its defining project.
    add = next(n for n in nodes if n.get("label") == "add()")
    compute = next(n for n in nodes if n.get("label") == "compute()")
    assert (add.get("metadata") or {}).get("module") == "LibMath"
    assert (compute.get("metadata") or {}).get("module") == "LibUtil"

    # (a) The full cross-project chain App -> LibUtil -> LibMath exists as calls.
    cross = {
        ((e.get("metadata") or {}).get("caller_module"),
         (e.get("metadata") or {}).get("callee_module"))
        for e in edges
        if e.get("relation") == "calls" and (e.get("metadata") or {}).get("cross_module")
    }
    assert ("App", "LibUtil") in cross
    assert ("LibUtil", "LibMath") in cross
