"""TDD tests for sln_discovery module.
Run: python -m pytest tests/test_sln_discovery.py -v
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path


class TestSlnParsing:
    """Test .sln file parsing."""

    def test_parse_sln_finds_projects(self):
        """Parse Multiproj.sln and find 2 projects."""
        from graphify.csharp_deep.sln_discovery import parse_sln

        sln_path = Path("test_fixtures/csharp_multiproj/Multiproj.sln").resolve()
        proj_paths = parse_sln(sln_path)

        assert len(proj_paths) == 2, f"Expected 2 projects, got {len(proj_paths)}"
        names = [p.name for p in proj_paths]
        assert "Lib.csproj" in names
        assert "App.csproj" in names

    def test_parse_sln_relative_paths_resolved(self):
        """All returned csproj paths are absolute."""
        from graphify.csharp_deep.sln_discovery import parse_sln

        sln_path = Path("test_fixtures/csharp_multiproj/Multiproj.sln").resolve()
        proj_paths = parse_sln(sln_path)

        for p in proj_paths:
            assert p.is_absolute(), f"Expected absolute path, got {p}"


class TestCsprojParsing:
    """Test .csproj XML parsing."""

    def test_parse_csproj_sources(self):
        """Parse Lib.csproj and find Calculator.cs."""
        from graphify.csharp_deep.sln_discovery import parse_csproj

        proj_path = Path("test_fixtures/csharp_multiproj/Lib/Lib.csproj").resolve()
        info = parse_csproj(proj_path)

        assert info is not None
        assert info.assembly_name == "TestLib"
        assert len(info.sources) >= 1
        source_names = [s.name for s in info.sources]
        assert "Calculator.cs" in source_names

    def test_parse_csproj_project_refs(self):
        """Parse App.csproj and find reference to Lib."""
        from graphify.csharp_deep.sln_discovery import parse_csproj

        proj_path = Path("test_fixtures/csharp_multiproj/App/App.csproj").resolve()
        info = parse_csproj(proj_path)

        assert info is not None
        assert len(info.project_refs) >= 1
        ref_names = [r.name for r in info.project_refs]
        assert "Lib.csproj" in ref_names

    def test_parse_csproj_all_sources_absolute(self):
        """All source file paths are absolute."""
        from graphify.csharp_deep.sln_discovery import parse_csproj

        proj_path = Path("test_fixtures/csharp_multiproj/App/App.csproj").resolve()
        info = parse_csproj(proj_path)

        for s in info.sources:
            assert s.is_absolute(), f"Expected absolute: {s}"


class TestDiscovery:
    """Test full discovery pipeline."""

    def test_discover_projects(self):
        """Full discovery: find projects, sources, and orphan count."""
        from graphify.csharp_deep.sln_discovery import discover_projects

        sln_path = Path("test_fixtures/csharp_multiproj/Multiproj.sln").resolve()
        result = discover_projects(sln_path, [])

        assert len(result.projects) == 2
        assert result.orphan_files is not None
        # All source files should be covered by projects
        total_sources = sum(len(p.sources) for p in result.projects)
        assert total_sources >= 2  # Calculator.cs + Program.cs

    def test_orphan_files_detected(self):
        """Files not in any csproj are marked as orphans."""
        from graphify.csharp_deep.sln_discovery import discover_projects
        import tempfile

        # Create a temp .cs file not in any project
        tmpdir = Path(tempfile.mkdtemp())
        orphan = tmpdir / "Orphan.cs"
        orphan.write_text("class Orphan {}")

        sln_path = Path("test_fixtures/csharp_multiproj/Multiproj.sln").resolve()
        all_cs_files = [
            p for p in Path("test_fixtures/csharp_multiproj").rglob("*.cs")
        ] + [orphan]

        result = discover_projects(sln_path, all_cs_files)

        assert result.orphan_files is not None
        orphan_names = [o.name for o in result.orphan_files]
        assert "Orphan.cs" in orphan_names

    def test_discovery_stats(self):
        """Verify discovery produces stats dict."""
        from graphify.csharp_deep.sln_discovery import discover_projects

        sln_path = Path("test_fixtures/csharp_multiproj/Multiproj.sln").resolve()
        result = discover_projects(sln_path, [])

        stats = result.stats()
        assert "projects" in stats
        assert "proj_files" in stats or "covered_files" in stats
        assert "orphan_files" in stats
        assert stats["projects"] == 2


class TestDependencySort:
    """Test topological sort of projects by dependency."""

    def test_sort_puts_lib_before_app(self):
        """Lib has no deps, App depends on Lib → Lib first."""
        from graphify.csharp_deep.sln_discovery import discover_projects, sort_by_deps

        sln_path = Path("test_fixtures/csharp_multiproj/Multiproj.sln").resolve()
        result = discover_projects(sln_path, [])

        sorted_projects = sort_by_deps(result.projects)
        assert len(sorted_projects) == 2
        # Lib (no deps) should be first, App (depends on Lib) second
        assert "Lib" in str(sorted_projects[0].path)
        assert "App" in str(sorted_projects[1].path)
