"""Discover .sln and .csproj structure for project-level Roslyn compilation.

Parses Visual Studio solution files to find projects, then parses each
.csproj XML to discover source files, project references, and NuGet
packages. Files not covered by any project are reported as orphans
for single-file fallback compilation.

Mirrors cpp_deep's compile_db.py: the .sln/.csproj pair is C#'s
natural "compilation database".
"""
from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

_LOG = logging.getLogger(__name__)

# Regex for .sln project lines:
# Project("{GUID}") = "Name", "path.csproj", "{GUID}"
_SLN_PROJECT_RE = re.compile(
    r'Project\("\{[^}]+\}"\)\s*=\s*"([^"]+)",\s*"([^"]+)",\s*"\{[^}]+\}"'
)


@dataclass
class ProjectInfo:
    """Parsed information for a single .csproj project."""
    path: Path
    assembly_name: str
    sources: list[Path] = field(default_factory=list)
    project_refs: list[Path] = field(default_factory=list)
    package_refs: list[str] = field(default_factory=list)
    dll_refs: list[str] = field(default_factory=list)


@dataclass
class DiscoveryResult:
    """Complete project discovery output."""
    projects: list[ProjectInfo]
    proj_files: set[Path]
    orphan_files: list[Path]

    def stats(self) -> dict:
        return {
            "projects": len(self.projects),
            "proj_files": len(self.proj_files),
            "orphan_files": len(self.orphan_files),
        }


def parse_sln(sln_path: Path) -> list[Path]:
    """Parse a .sln file and return absolute paths to all .csproj references."""
    sln_dir = sln_path.parent.resolve()
    proj_paths: list[Path] = []

    try:
        text = sln_path.read_text(encoding="utf-8-sig")
    except Exception as e:
        _LOG.warning("csharp-deep: cannot read .sln %s: %s", sln_path, e)
        return []

    for match in _SLN_PROJECT_RE.finditer(text):
        rel_path = match.group(2).replace("\\", "/")
        abs_path = (sln_dir / rel_path).resolve()
        if abs_path.suffix.lower() == ".csproj":
            proj_paths.append(abs_path)

    return proj_paths


def parse_csproj(proj_path: Path) -> ProjectInfo | None:
    """Parse a .csproj XML file and return ProjectInfo."""
    try:
        tree = ET.parse(str(proj_path))
        root = tree.getroot()
    except Exception as e:
        _LOG.warning("csharp-deep: cannot parse .csproj %s: %s", proj_path, e)
        return None

    proj_dir = proj_path.parent.resolve()
    ns = _get_namespace(root)

    # Assembly name
    assembly = _find_tag(root, ns, "AssemblyName")
    if not assembly:
        assembly = proj_path.stem

    info = ProjectInfo(path=proj_path, assembly_name=assembly)

    # Source files: <Compile Include="..."/>
    for item in _iter_compiles(root, ns, "Compile"):
        include = item.get("Include", "")
        if include:
            abs_path = (proj_dir / include.replace("\\", "/")).resolve()
            if abs_path.is_file():
                info.sources.append(abs_path)

    # Project references
    for item in _iter_compiles(root, ns, "ProjectReference"):
        include = item.get("Include", "")
        if include:
            abs_path = (proj_dir / include.replace("\\", "/")).resolve()
            info.project_refs.append(abs_path)

    # Package references
    for item in _iter_compiles(root, ns, "PackageReference"):
        pkg = item.get("Include", "")
        if pkg:
            info.package_refs.append(pkg)

    # DLL references: <Reference Include="RobotPilot.Core"> — match via assembly name
    for item in _iter_compiles(root, ns, "Reference"):
        ref_name = item.get("Include", "")
        if ref_name:
            # Strip version/culture/PublicKeyToken if present (e.g. "System, Version=4.0.0.0")
            ref_name = ref_name.split(",")[0].strip()
            info.dll_refs.append(ref_name)

    return info


def discover_projects(sln_path: Path | None, all_cs_files: list[Path]) -> DiscoveryResult:
    """Discover all projects from .sln and identify orphan .cs files.

    Args:
        sln_path: Path to .sln file, or None to skip project discovery.
        all_cs_files: All C# source files found in the baseline graph.

    Returns:
        DiscoveryResult with projects, covered files, and orphan files.
    """
    projects: list[ProjectInfo] = []
    proj_files: set[Path] = set()

    if sln_path and sln_path.exists():
        proj_paths = parse_sln(sln_path)
        for pp in proj_paths:
            info = parse_csproj(pp)
            if info and info.sources:
                projects.append(info)
                for s in info.sources:
                    proj_files.add(s)

    # Identify orphans: files not covered by any project
    orphan_files: list[Path] = []
    for f in all_cs_files:
        resolved = f.resolve() if hasattr(f, "resolve") else Path(f).resolve()
        if resolved not in proj_files:
            orphan_files.append(resolved)

    return DiscoveryResult(
        projects=projects,
        proj_files=proj_files,
        orphan_files=orphan_files,
    )


def sort_by_deps(projects: list[ProjectInfo]) -> list[ProjectInfo]:
    """Topological sort: projects with no dependencies come first."""
    proj_paths = {p.path.resolve() for p in projects}
    result: list[ProjectInfo] = []
    remaining = list(projects)

    # Simple iterative topological sort (sufficient for <500 projects)
    while remaining:
        placed = False
        for p in list(remaining):
            deps = {r.resolve() for r in p.project_refs} & proj_paths
            if deps <= {r.path.resolve() for r in result}:
                result.append(p)
                remaining.remove(p)
                placed = True
                break
        if not placed:
            # Circular dependency or missing ref: just append rest
            result.extend(remaining)
            break

    return result


def _iter_compiles(element: ET.Element, ns: str, tag: str):
    """Iterate over <ItemGroup><Tag Include="..."/> elements.

    Works with or without XML namespace on the root element.
    """
    for ig in element.iter():
        ig_tag = ig.tag.split("}")[-1] if "}" in ig.tag else ig.tag
        if ig_tag != "ItemGroup":
            continue
        for child in ig:
            child_tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
            if child_tag == tag:
                yield child


def _get_namespace(element: ET.Element) -> str:
    """Extract the default XML namespace from .csproj root element."""
    tag = element.tag
    if "}" in tag:
        return tag.split("}")[0].lstrip("{")
    return ""


def _find_tag(element: ET.Element, ns: str, tag_name: str) -> str:
    """Find a single tag value within the element tree."""
    for el in element.iter():
        local = el.tag.split("}")[-1] if "}" in el.tag else el.tag
        if local == tag_name:
            return (el.text or "").strip()
    return ""
