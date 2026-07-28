"""Tests for csharp_deep module.

Run with: python -m pytest tests/test_csharp_deep.py -v

Note: These tests can run without Roslyn DLLs. For integration tests,
build the CSharpDeepAnalyzer first: cd tools/roslyn_analyzer && dotnet publish -c Release
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from unittest import mock

import pytest


class TestRecords:
    """Test data structures."""

    def test_symbol_record_to_dict(self):
        """Test SymbolRecord serialization."""
        from graphify.csharp_deep.records import SymbolRecord
        s = SymbolRecord(
            nid="test_worker_dowork_10",
            label="DoWork",
            kind="method",
            fqn="MyApp.Worker.DoWork",
            source_file="/app/Worker.cs",
            line=10,
            accessibility="public",
            is_static=False,
            is_partial=False,
        )
        d = s.to_dict()
        assert d["nid"] == "test_worker_dowork_10"
        assert d["kind"] == "method"
        assert d["fqn"] == "MyApp.Worker.DoWork"

    def test_symbol_record_from_dict(self):
        """Test SymbolRecord deserialization."""
        from graphify.csharp_deep.records import SymbolRecord
        d = {
            "nid": "test",
            "label": "Test",
            "kind": "class",
            "fqn": "Test",
            "source_file": "Test.cs",
            "line": 1,
            "accessibility": "public",
            "is_static": False,
            "is_partial": False,
        }
        s = SymbolRecord.from_dict(d)
        assert s.nid == "test"
        assert s.kind == "class"

    def test_edge_record_to_dict(self):
        """Test EdgeRecord serialization."""
        from graphify.csharp_deep.records import EdgeRecord
        e = EdgeRecord(
            source_nid="caller",
            target_nid="callee",
            relation="calls",
            source_file="Caller.cs",
            line=20,
        )
        d = e.to_dict()
        assert d["source_nid"] == "caller"
        assert d["relation"] == "calls"

    def test_file_result_roundtrip(self):
        """Test FileResult serialization roundtrip."""
        from graphify.csharp_deep.records import FileResult, SymbolRecord, EdgeRecord
        fr = FileResult(
            path="/app/Test.cs",
            symbols=[
                SymbolRecord("s1", "Test", "class", "Test", "/app/Test.cs", 1, "public", False, False)
            ],
            edges=[
                EdgeRecord("s1", "s2", "calls", "/app/Test.cs", 10)
            ],
            diagnostics=[],
            elapsed_s=0.5,
        )
        d = fr.to_dict()
        fr2 = FileResult.from_dict(d)
        assert fr2.path == fr.path
        assert len(fr2.symbols) == 1
        assert len(fr2.edges) == 1


class TestCache:
    """Test caching mechanism."""

    def test_cache_key_stability(self):
        """Test that same file produces same cache key."""
        from graphify.csharp_deep.cache import cache_key
        import uuid
        path = Path(tempfile.gettempdir()) / f"test_{uuid.uuid4().hex}.cs"
        try:
            path.write_bytes(b"public class Test {}")
            key1 = cache_key(str(path))
            key2 = cache_key(str(path))
            assert key1 == key2
        finally:
            path.unlink(missing_ok=True)

    def test_cache_key_content_dependent(self):
        """Test that different content produces different cache key."""
        from graphify.csharp_deep.cache import cache_key
        import uuid
        path = Path(tempfile.gettempdir()) / f"test_{uuid.uuid4().hex}.cs"
        try:
            path.write_text("public class A {}")
            key1 = cache_key(str(path))
            path.write_text("public class B {}")
            key2 = cache_key(str(path))
            assert key1 != key2
        finally:
            path.unlink(missing_ok=True)

    def test_cache_write_load(self):
        """Test cache write and load roundtrip."""
        from graphify.csharp_deep.cache import write, load, clear
        from graphify.csharp_deep.records import FileResult
        import uuid
        path = Path(tempfile.gettempdir()) / f"test_{uuid.uuid4().hex}.cs"
        try:
            path.write_bytes(b"public class Test {}")
            fr = FileResult(path=str(path), symbols=[], edges=[], diagnostics=[], elapsed_s=0.1)
            write(fr)
            loaded = load(str(path))
            assert loaded is not None
            assert loaded.path == str(path)
        finally:
            path.unlink(missing_ok=True)
        clear()


class TestResolver:
    """Test resolver registration and gating."""

    def test_is_enabled_default(self):
        """Test that csharp-deep is disabled by default."""
        from graphify.csharp_deep import is_enabled
        # Should be False without env
        assert not is_enabled()

    def test_is_enabled_with_env(self):
        """Test that csharp-deep can be enabled via env var."""
        from graphify.csharp_deep import is_enabled
        with mock.patch.dict(os.environ, {"GRAPHIFY_CSHARP_DEEP": "1"}):
            assert is_enabled()

    def test_resolve_csharp_deep_disabled(self):
        """Test that resolver does nothing when disabled."""
        from graphify.csharp_deep.resolver import resolve_csharp_deep
        # Should return early without env
        resolve_csharp_deep([], [], [])


class TestPipeline:
    """Test pipeline orchestration."""

    def test_collect_csharp_files(self):
        """Test collecting C# files from baseline nodes."""
        import tempfile
        from graphify.csharp_deep.pipeline import _collect_csharp_files

        # Create real temporary .cs files for the test
        tmpdir = tempfile.mkdtemp()
        f1 = Path(tmpdir) / "Program.cs"
        f2 = Path(tmpdir) / "Helper.cs"
        f1.write_text("class Program {}")
        f2.write_text("class Helper {}")

        nodes = [
            {"id": "f1", "source_file": str(f1.resolve())},
            {"id": "f2", "source_file": str(f2.resolve())},
            {"id": "f3", "source_file": "/app/readme.md"},  # Not C#
        ]
        try:
            files, root = _collect_csharp_files(nodes)
            assert len(files) >= 2
        finally:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_baseline_file_ids(self):
        """Test baseline file ID mapping."""
        from graphify.csharp_deep.pipeline import _baseline_file_ids
        nodes = [
            {"id": "program", "source_file": "/app/Program.cs"},
            {"id": "helper", "source_file": "/app/Helper.cs"},
        ]
        mapping = _baseline_file_ids(nodes)
        assert len(mapping) == 2

    def test_baseline_file_stems(self):
        """Test baseline file stem extraction."""
        from graphify.csharp_deep.pipeline import _baseline_file_stems
        nodes = [
            {"id": "app_program", "source_file": "/app/Program.cs"},
            {"id": "app_helper", "source_file": "/app/Helper.cs"},
        ]
        mapping = _baseline_file_stems(nodes)
        assert len(mapping) == 2

    def test_ignore_patterns(self):
        """Test .graphifyignore file support."""
        from graphify.csharp_deep.pipeline import _load_ignore_patterns, _is_ignored_path

        # Load patterns from test fixture
        root = Path('test_fixtures/csharp_ignore').resolve()
        patterns = _load_ignore_patterns(root)
        assert len(patterns) > 0

        # Test ignored file
        generated = root / 'Generated' / 'AutoGenerated.cs'
        assert _is_ignored_path(generated, root, patterns)

        # Test non-ignored file
        real_file = root / 'RealFile.cs'
        assert not _is_ignored_path(real_file, root, patterns)


class TestMerge:
    """Test graph merge logic."""

    def test_merge_empty_results(self):
        """Test merging empty results."""
        from graphify.csharp_deep.merge import merge_into_graph
        all_nodes = [{"id": "existing", "label": "Existing"}]
        all_edges = []
        merge_into_graph([], all_nodes, all_edges)
        assert len(all_nodes) == 1

    def test_merge_adds_nodes(self):
        """Test that merge adds new nodes."""
        from graphify.csharp_deep.merge import merge_into_graph
        from graphify.csharp_deep.records import FileResult, SymbolRecord
        fr = FileResult(
            path="/app/Test.cs",
            symbols=[
                SymbolRecord("new_node", "NewClass", "class", "NewClass", "/app/Test.cs", 1, "public", False, False)
            ],
            edges=[],
            diagnostics=[],
        )
        all_nodes = []
        all_edges = []
        merge_into_graph([fr], all_nodes, all_edges)
        assert len(all_nodes) == 1
        assert all_nodes[0]["label"] == "NewClass"

    def test_merge_adds_edges(self):
        """Test that merge adds new edges."""
        from graphify.csharp_deep.merge import merge_into_graph
        from graphify.csharp_deep.records import FileResult, SymbolRecord, EdgeRecord
        fr = FileResult(
            path="/app/Test.cs",
            symbols=[
                SymbolRecord("caller", "Caller", "class", "Caller", "/app/Test.cs", 1, "public", False, False),
                SymbolRecord("callee", "Callee", "class", "Callee", "/app/Test.cs", 5, "public", False, False),
            ],
            edges=[
                EdgeRecord("caller", "callee", "calls", "/app/Test.cs", 10)
            ],
            diagnostics=[],
        )
        all_nodes = []
        all_edges = []
        merge_into_graph([fr], all_nodes, all_edges)
        assert len(all_edges) == 1
        assert all_edges[0]["relation"] == "calls"

    def test_merge_updates_existing_nodes(self):
        """Test that merge updates existing nodes with metadata."""
        from graphify.csharp_deep.merge import merge_into_graph
        from graphify.csharp_deep.records import FileResult, SymbolRecord
        all_nodes = [{"id": "existing", "label": "Existing", "source_file": "/app/Test.cs"}]
        fr = FileResult(
            path="/app/Test.cs",
            symbols=[
                SymbolRecord("existing", "Existing", "class", "MyNamespace.Existing", "/app/Test.cs", 1, "public", False, False)
            ],
            edges=[],
            diagnostics=[],
        )
        merge_into_graph([fr], all_nodes, [])
        assert all_nodes[0].get("metadata", {}).get("roslyn", {}).get("fqn") == "MyNamespace.Existing"

    def test_merge_creates_stubs_for_missing_targets(self):
        """Test that merge creates stub nodes for unresolved targets."""
        from graphify.csharp_deep.merge import merge_into_graph
        from graphify.csharp_deep.records import FileResult, SymbolRecord, EdgeRecord
        fr = FileResult(
            path="/app/Test.cs",
            symbols=[
                SymbolRecord("caller", "Caller", "class", "Caller", "/app/Test.cs", 1, "public", False, False),
            ],
            edges=[
                EdgeRecord("caller", "external_callee", "calls", "/app/Test.cs", 10)
            ],
            diagnostics=[],
        )
        all_nodes = []
        all_edges = []
        merge_into_graph([fr], all_nodes, all_edges)
        # Should have created stub for external_callee
        assert any(n["id"] == "external_callee" for n in all_nodes)


class TestRoslynIndex:
    """Test Roslyn parsing (mocked)."""

    def test_parse_file_no_analyzer(self):
        """Test graceful handling when analyzer is unavailable."""
        from graphify.csharp_deep.roslyn_index import parse_file
        # When analyzer is not built, it should return empty result with diagnostics
        fr = parse_file("/app/Test.cs", lambda p: "test", lambda p: "test_id")
        assert fr.path == "/app/Test.cs"
        # Should have diagnostics about analyzer not found
        assert len(fr.diagnostics) > 0 or len(fr.symbols) == 0


class TestIntegration:
    """Integration tests requiring Roslyn."""

    @pytest.mark.skipif(
        not Path("tools/roslyn_analyzer/bin/Release/net7.0/win-x64/CSharpDeepAnalyzer.exe").exists(),
        reason="CSharpDeepAnalyzer not built. Run: cd tools/roslyn_analyzer && dotnet publish -c Release"
    )
    def test_parse_real_file(self):
        """Test parsing a real C# file with Roslyn."""
        from graphify.csharp_deep.roslyn_index import parse_file

        # Create a temporary C# file (close before parsing to avoid Windows lock)
        cs_code = """
using System;

namespace MyApp
{
    public class Calculator
    {
        public int Add(int a, int b)
        {
            return a + b;
        }

        public int Subtract(int a, int b)
        {
            return Add(a, -b);
        }
    }
}
"""
        tmp_path = tempfile.mktemp(suffix='.cs')
        try:
            Path(tmp_path).write_text(cs_code)

            fr = parse_file(tmp_path, lambda p: "test", lambda p: "test_id")

            # Should have extracted symbols
            assert len(fr.symbols) > 0

            # Should have class and method
            kinds = {s.kind for s in fr.symbols}
            assert "class" in kinds
            assert "method" in kinds

            # Should have call edge from Subtract to Add
            call_edges = [e for e in fr.edges if e.relation == "calls"]
            assert len(call_edges) > 0

        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def run_tests():
    """Run all tests."""
    pytest.main([__file__, "-v"])


if __name__ == "__main__":
    run_tests()