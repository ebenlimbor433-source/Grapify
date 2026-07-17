"""Obtain compile commands for C/C++ translation units.

libclang parses a translation unit accurately only when it knows the include search
paths and preprocessor definitions that the real build uses — otherwise macros are
undefined and ``#include`` resolution fails, degrading the deep pass back toward what
tree-sitter already produces. This module produces, per TU, a
``TranslationUnit(path, args, module)`` record where ``args`` are clang command-line
flags and ``module`` is the output binary (DLL/exe/lib) the TU compiles into — the
latter drives cross-DLL call-chain grouping downstream.

Resolution order (first that yields commands wins):

  1. An explicit ``compile_commands.json`` (``--compile-db`` / ``GRAPHIFY_CPP_COMPILE_DB``)
     or one discovered at the scan root / a ``build/`` subdir. This is the gold path:
     it carries the exact flags the real build used.
  2. Visual Studio ``.sln`` / ``.vcxproj`` files: parse ``AdditionalIncludeDirectories``,
     ``PreprocessorDefinitions``, language standard and the output target name.
     Windows/MSVC projects rarely ship compile_commands.json, so this is the common
     path for the user's corpus.
  3. Heuristic fallback: treat every directory containing a header as an include
     root and parse with permissive defaults. Lower fidelity but never nothing.

Everything is best-effort and pure-Python (no toolchain invocation): a project that
can't be understood yields an empty list and the caller falls back to tree-sitter.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shlex
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

_LOG = logging.getLogger(__name__)

_C_SUFFIXES = {".c"}
_CPP_SUFFIXES = {".cpp", ".cc", ".cxx", ".cu"}
_HEADER_SUFFIXES = {".h", ".hpp", ".hh", ".hxx", ".cuh"}
_ALL_TU_SUFFIXES = _C_SUFFIXES | _CPP_SUFFIXES

# vcxproj/MSBuild XML namespace (present on most .vcxproj files).
_MSB_NS = "{http://schemas.microsoft.com/developer/msbuild/2003}"


@dataclass
class TranslationUnit:
    """One compilable unit and the clang flags + owning module to parse it with."""

    path: Path
    args: list[str] = field(default_factory=list)
    module: str = ""          # output target name (DLL/exe/lib) for cross-DLL grouping
    language: str = "c++"     # "c" or "c++"


# ── Public entry ─────────────────────────────────────────────────────────────


def obtain_compile_units(
    paths: list[Path],
    root: Path,
    *,
    compile_db: str | None = None,
) -> list[TranslationUnit]:
    """Return TranslationUnit records for the C/C++ files in ``paths``.

    ``root`` is the scan root (used for discovery and to relativize). ``compile_db``
    overrides discovery with an explicit compile_commands.json path. Never raises.
    """
    tu_paths = {p.resolve() for p in paths if p.suffix.lower() in _ALL_TU_SUFFIXES}

    try:
        ccj_units: list[TranslationUnit] = []
        ccj_covered: set[Path] = set()

        # 1. compile_commands.json provides the best flags (includes, defines).
        db_path = _find_compile_db(compile_db, root)
        if db_path is not None:
            ccj_units = _from_compile_commands(db_path, tu_paths)
            ccj_covered = {u.path.resolve() for u in ccj_units}
            if ccj_units:
                _LOG.info("cpp-deep: %d units from %s", len(ccj_units), db_path.name)

        # 2. Visual Studio: fill any files NOT covered by compile_commands.json.
        remaining = {p for p in tu_paths if p not in ccj_covered} if ccj_covered else tu_paths
        vs_units: list[TranslationUnit] = []
        if remaining:
            vs_units = _from_visual_studio(root, remaining)
            ccj_covered.update(u.path.resolve() for u in vs_units)
            if vs_units:
                _LOG.info("cpp-deep: %d units from Visual Studio (fallback)", len(vs_units))

        # 3. Heuristic: fill any files still not covered.
        remaining2 = {p for p in tu_paths if p not in ccj_covered}
        heuristic_units: list[TranslationUnit] = []
        if remaining2:
            heuristic_units = _heuristic_units(remaining2, root)
            if heuristic_units:
                _LOG.info("cpp-deep: %d units from heuristic (fallback)", len(heuristic_units))

        all_units = ccj_units + vs_units + heuristic_units
        if not all_units:
            return []
        _LOG.info("cpp-deep: %d total units (%d ccj + %d vs + %d heuristic)",
                  len(all_units), len(ccj_units), len(vs_units), len(heuristic_units))
        return all_units
    except Exception as exc:  # pragma: no cover - defensive
        _LOG.warning("cpp-deep: compile-unit discovery failed: %s", exc)
        return _heuristic_units(tu_paths, root)


# ── 1. compile_commands.json ─────────────────────────────────────────────────


def _find_compile_db(explicit: str | None, root: Path) -> Path | None:
    if explicit:
        p = Path(explicit)
        if p.is_dir():
            p = p / "compile_commands.json"
        return p if p.is_file() else None
    env = os.environ.get("GRAPHIFY_CPP_COMPILE_DB", "").strip()
    if env:
        p = Path(env)
        if p.is_dir():
            p = p / "compile_commands.json"
        if p.is_file():
            return p
    for cand in (root / "compile_commands.json", root / "build" / "compile_commands.json"):
        if cand.is_file():
            return cand
    return None


def _from_compile_commands(db_path: Path, tu_paths: set[Path]) -> list[TranslationUnit]:
    try:
        entries = json.loads(db_path.read_text(encoding="utf-8"))
    except Exception as exc:
        _LOG.warning("cpp-deep: cannot read %s: %s", db_path, exc)
        return []

    units: list[TranslationUnit] = []
    seen: set[Path] = set()
    for entry in entries:
        try:
            file_field = entry.get("file", "")
            directory = Path(entry.get("directory", str(db_path.parent)))
            src = (directory / file_field).resolve() if not Path(file_field).is_absolute() else Path(file_field).resolve()
            # If we have a specific set of TUs, honor it; else take all.
            if tu_paths and src not in tu_paths:
                continue
            if src in seen:
                continue  # skip duplicate entries (e.g. Debug + Release configs)
            seen.add(src)
            args = _args_from_entry(entry, directory)
            lang = "c" if src.suffix.lower() in _C_SUFFIXES else "c++"
            units.append(TranslationUnit(path=src, args=args, module="", language=lang))
        except Exception:
            continue
    return units


def _args_from_entry(entry: dict, directory: Path) -> list[str]:
    """Extract clang-usable flags (includes, defines, std) from a compile-db entry.

    We keep only flags libclang needs for parsing and drop the compiler executable,
    the input/output file, and codegen-only flags that can confuse the parser.
    """
    if "arguments" in entry and isinstance(entry["arguments"], list):
        raw = [str(a) for a in entry["arguments"][1:]]  # drop argv[0] (compiler)
    else:
        raw = _split_command(str(entry.get("command", "")))[1:]
    return _filter_clang_args(raw, directory)


def _split_command(command: str) -> list[str]:
    # shlex handles POSIX quoting perfectly but Windows command-line quoting
    # follows different rules (MSVC runtime parsing). Use shlex on POSIX,
    # fall back to the simple regex split on Windows or for malformed input.
    import sys
    if sys.platform != "win32":
        try:
            return shlex.split(command.strip())
        except ValueError:
            pass
    return [tok for tok in re.split(r"\s+", command.strip()) if tok]


def _filter_clang_args(raw: list[str], directory: Path) -> list[str]:
    out: list[str] = []
    skip_next = False
    for i, a in enumerate(raw):
        if skip_next:
            skip_next = False
            continue
        # Include dirs: -I<path>, -I <path>, /I<path>, -isystem <path>.
        if a in ("-I", "/I", "-isystem", "-iquote"):
            if i + 1 < len(raw):
                out.extend(["-I", _abspath(raw[i + 1], directory)])
                skip_next = True
            continue
        if a.startswith("-I") or a.startswith("/I"):
            out.append("-I" + _abspath(a[2:], directory))
            continue
        if a.startswith("-isystem"):
            out.append("-isystem" + _abspath(a[len("-isystem"):], directory))
            continue
        # Defines: -D..., /D...
        if a.startswith("-D") or a.startswith("/D"):
            out.append("-D" + a[2:])
            continue
        if a in ("-D", "/D") and i + 1 < len(raw):
            out.append("-D" + raw[i + 1])
            skip_next = True
            continue
        # Language standard.
        if a.startswith("-std=") or a.startswith("/std:"):
            std = a.split("=", 1)[-1] if "=" in a else a.split(":", 1)[-1]
            out.append("-std=" + std.replace("c++", "c++").lower())
            continue
        # Force-include (relevant to macro-heavy code).
        if a in ("-include", "/FI") and i + 1 < len(raw):
            out.extend(["-include", _abspath(raw[i + 1], directory)])
            skip_next = True
            continue
    return out


def _abspath(p: str, directory: Path) -> str:
    p = p.strip('"')
    pp = Path(p)
    return str(pp if pp.is_absolute() else (directory / pp).resolve())


# ── 2. Visual Studio .sln / .vcxproj ─────────────────────────────────────────


def _from_visual_studio(root: Path, tu_paths: set[Path]) -> list[TranslationUnit]:
    vcxprojs = list(root.rglob("*.vcxproj"))
    if not vcxprojs:
        return []
    units: list[TranslationUnit] = []
    seen: set[Path] = set()
    for proj in vcxprojs:
        try:
            for u in _units_from_vcxproj(proj, tu_paths):
                rp = u.path.resolve()
                if rp in seen:
                    continue
                seen.add(rp)
                units.append(u)
        except Exception as exc:
            _LOG.debug("cpp-deep: vcxproj parse failed for %s: %s", proj, exc)
            continue
    return units


def _vcx_text(el) -> str:
    return (el.text or "").strip() if el is not None else ""


def _units_from_vcxproj(proj: Path, tu_paths: set[Path]) -> list[TranslationUnit]:
    tree = ET.parse(proj)
    r = tree.getroot()
    proj_dir = proj.parent

    # Output target name: <TargetName> or <RootNamespace> or the project stem.
    target = ""
    for tag in ("TargetName", "RootNamespace", "ProjectName"):
        el = r.find(f".//{_MSB_NS}{tag}")
        if _vcx_text(el):
            target = _vcx_text(el)
            break
    if not target:
        target = proj.stem
    # Substitute the common $(ProjectName)/$(MSBuildProjectName) macro.
    target = target.replace("$(ProjectName)", proj.stem).replace(
        "$(MSBuildProjectName)", proj.stem
    )

    # Aggregate include dirs + defines across ItemDefinitionGroup/ClCompile blocks.
    include_dirs: list[str] = []
    defines: list[str] = []
    std_flag = ""
    for cl in r.findall(f".//{_MSB_NS}ClCompile"):
        inc = _vcx_text(cl.find(f"{_MSB_NS}AdditionalIncludeDirectories"))
        if inc:
            include_dirs.extend(_split_msbuild_list(inc, proj_dir))
        dfn = _vcx_text(cl.find(f"{_MSB_NS}PreprocessorDefinitions"))
        if dfn:
            defines.extend(_split_defines(dfn))
        std = _vcx_text(cl.find(f"{_MSB_NS}LanguageStandard"))
        if std:
            std_flag = _msvc_std_to_clang(std)

    base_args = ["--driver-mode=cl"]  # parse MSVC-style semantics
    for d in _dedup(include_dirs):
        base_args.append("-I" + d)
    for d in _dedup(defines):
        base_args.append("-D" + d)

    # Which source files this project compiles (<ClCompile Include="...">).
    proj_sources: list[Path] = []
    for cl in r.findall(f".//{_MSB_NS}ClCompile"):
        inc_attr = cl.get("Include")
        if not inc_attr:
            continue
        src = (proj_dir / inc_attr.replace("\\", "/")).resolve()
        if src.suffix.lower() in _ALL_TU_SUFFIXES:
            proj_sources.append(src)

    units: list[TranslationUnit] = []
    for src in proj_sources:
        if tu_paths and src not in tu_paths:
            continue
        if not src.is_file():
            continue
        lang = "c" if src.suffix.lower() in _C_SUFFIXES else "c++"
        # The project's LanguageStandard applies to its language; a C source in a
        # C++ project must not inherit a -std=c++NN (clang rejects it). Give C files
        # a C default when the project std is C++ (or absent).
        args = list(base_args)
        if std_flag and (std_flag.startswith("-std=c++") == (lang == "c++")):
            args.append(std_flag)
        elif lang == "c":
            args.append("-std=c11")
        units.append(
            TranslationUnit(path=src, args=args, module=target, language=lang)
        )
    return units


def _split_msbuild_list(value: str, proj_dir: Path) -> list[str]:
    out: list[str] = []
    for item in value.split(";"):
        item = item.strip()
        if not item or item.startswith("%(") or "$(" in item:
            # Skip MSBuild macros we can't resolve ($(SolutionDir) etc.) and the
            # %(...) self-reference — heuristic include roots backstop these.
            continue
        p = Path(item.replace("\\", "/"))
        out.append(str(p if p.is_absolute() else (proj_dir / p).resolve()))
    return out


def _split_defines(value: str) -> list[str]:
    out: list[str] = []
    for item in value.split(";"):
        item = item.strip()
        if not item or item.startswith("%("):
            continue
        out.append(item)
    return out


def _msvc_std_to_clang(std: str) -> str:
    m = {
        "stdcpp14": "-std=c++14", "stdcpp17": "-std=c++17",
        "stdcpp20": "-std=c++20", "stdcpplatest": "-std=c++23",
        "stdc11": "-std=c11", "stdc17": "-std=c17",
    }
    return m.get(std.lower(), "")


# ── 3. Heuristic fallback ────────────────────────────────────────────────────


def _heuristic_units(tu_paths: set[Path], root: Path) -> list[TranslationUnit]:
    """Parse with every header-bearing directory as an include root.

    No build metadata, so macros defined by the build are unknown; still parses
    plain code, resolves in-tree includes, and — crucially — lets libclang expand
    macros that ARE defined in the sources themselves (the common #define case).
    """
    include_roots = _dedup(
        str(p.parent.resolve())
        for p in root.rglob("*")
        if p.suffix.lower() in _HEADER_SUFFIXES
    )
    base_args: list[str] = []
    for d in include_roots:
        base_args.append("-I" + d)

    units: list[TranslationUnit] = []
    for src in sorted(tu_paths):
        if not src.is_file():
            continue
        lang = "c" if src.suffix.lower() in _C_SUFFIXES else "c++"
        std = "-std=c11" if lang == "c" else "-std=c++17"
        # Module unknown in heuristic mode: fall back to the immediate parent dir
        # name so cross-"module" grouping still has a coarse signal.
        module = src.parent.name
        units.append(
            TranslationUnit(path=src, args=[std, *base_args], module=module, language=lang)
        )
    return units


def _dedup(items) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for x in items:
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out
