# Graphify cpp_deep — 全提交代码审核清单(含代码+diff)

**审查范围**: `c67bf2f` → `ac54db6`(8 个提交，`graphify/cpp_deep/` 全部模块)  
**审查日期**: 2026-07-09  
**总计**: **6 HIGH + 18 MEDIUM + 12 LOW = 36 项**

---

## 一、HIGH Priority(6 项)

---

### H1. `merge.py:95` — Edge target uses `s.node_id` not `canonical_id`

**提交**: `8ff714e`(支持自动遍历工程文件)  
**严重度**: HIGH  
**影响**: 跨目录 USR 去重后，`contains`/`method` 边指向不存在的旧 node_id(dangling edge)。定义在 `src/foo.cpp`，USR 映射后节点 id 为 `foo_src_foo()`，但边 target 指向 `foo_include_foo()`(不存在)。

**当前代码**:

```python
# merge.py:92-103
if s.parent_id and s.parent_id in existing_ids:
    all_edges.append({
        "source": s.parent_id,
        "target": s.node_id,       # ← BUG: 应为 canonical_id
        "relation": s.parent_relation,
        "context": "cpp_deep",
        "confidence": "EXTRACTED",
        "confidence_score": 1.0,
        "source_file": s.source_file,
        "source_location": f"L{s.line}" if s.line else None,
        "weight": 1.0,
    })
```

**修改建议**:

```diff
     if s.parent_id and s.parent_id in existing_ids:
+        # When USR folds the symbol to a different canonical id, the edge
+        # target must match the node we actually created.
+        edge_target = canonical_id
         all_edges.append({
             "source": s.parent_id,
-            "target": s.node_id,
+            "target": edge_target,
             "relation": s.parent_relation,
```

---

### H2. `pipeline.py:130-133` — 缓存恢复无文件内容失效检查

**提交**: `cbd6471`(缓存崩溃恢复)  
**严重度**: HIGH  
**影响**: 解析中途崩溃 → 修改源码 → 重跑，已缓存的 TU 返回过时结果。

**当前代码**:

```python
# pipeline.py:128-133
def _parse_and_cache(unit):
    from graphify.cpp_deep.cache import exists as _cache_exists, write as _cache_write
    t0 = time.perf_counter()
    if _cache_exists(str(unit.path), unit.args):   # ← 只检查文件存在,不检查内容是否变化
        elapsed = 0.0
        diags: list[str] = []
        return unit, diags, elapsed, True
```

**修改建议**:

```diff
 # cache.py: cache_key() 中加入文件内容 hash
 def cache_key(tu_path: str, args: list[str]) -> str:
     h = hashlib.sha256()
     h.update(Path(tu_path).resolve().as_posix().encode())
     h.update(b"\x00")
     h.update(" ".join(sorted(args)).encode())
+    # Include source-file content hash so editing the file invalidates the cache.
+    try:
+        h.update(Path(tu_path).read_bytes())
+    except Exception:
+        pass  # if the file can't be read, the parse will fail anyway
     return h.hexdigest()[:16]
```

---

### H3. `extract.py:16827-16831` — Bare `except Exception: pass` 

**提交**: `c67bf2f`(初始脚手架)  
**严重度**: HIGH  
**影响**: 吞掉 `MemoryError`、`RecursionError` 及 `maybe_register()` 内部的任何 bug。

**当前代码**:

```python
# extract.py:16827-16831
try:
    from graphify.cpp_deep import maybe_register as _cpp_deep_maybe_register
    _cpp_deep_maybe_register()
except Exception:
    pass
```

**修改建议**:

```diff
 try:
     from graphify.cpp_deep import maybe_register as _cpp_deep_maybe_register
     _cpp_deep_maybe_register()
-except Exception:
+except ImportError:
     pass
+except Exception:
+    import logging
+    _log = logging.getLogger(__name__)
+    _log.warning("cpp_deep registration failed; falling back to tree-sitter", exc_info=True)
```

---

### H4. `__init__.py` + `resolver.py` — Env var gate 进程内泄漏

**提交**: `c67bf2f`(初始脚手架)，已在 `b063306` 部分修复  
**严重度**: HIGH(已在最新代码中缓解)  
**状态**: ✅ 已有运行时 `is_enabled()` 重检，但 `GRAPHIFY_CPP_DEEP` env var 仍未在第二次调用前清除

**当前代码**(已修复后的 resolver.py):

```python
# resolver.py:38-42
def resolve_cpp_deep(per_file, all_nodes, all_edges):
    from graphify.cpp_deep import is_enabled
    if not is_enabled():      # ← 运行时重检(后续 commit 加入)
        return
```

**结论**: 当前代码已通过运行时重检缓解。建议额外在 `extract()` 结束时恢复 env var。

```diff
# extract.py:16822-16831 建议
 try:
     from graphify.cpp_deep import maybe_register as _cpp_deep_maybe_register
     _cpp_deep_maybe_register()
 except ImportError:
     pass
+finally:
+    # Restore the env var so a subsequent extract() without --cpp-deep
+    # does not leak the deep pass.
+    os.environ.pop("GRAPHIFY_CPP_DEEP", None)
```

---

### H5. `cache.py:72-73` — `write()` bare `except:pass`

**提交**: `a2539f6`(缓存架构)  
**严重度**: HIGH  
**影响**: 磁盘满/权限拒绝 → 缓存文件未写入 → merge 阶段静默丢失该 TU。

**当前代码**:

```python
# cache.py:67-74
try:
    payload = json.dumps(result.to_dict(), ensure_ascii=False, separators=(",", ":"))
    tmp = cp.with_suffix(".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(cp)
except Exception:
    pass
```

**修改建议**:

```diff
 try:
     payload = json.dumps(result.to_dict(), ensure_ascii=False, separators=(",", ":"))
     tmp = cp.with_suffix(".tmp")
     tmp.write_text(payload, encoding="utf-8")
     tmp.replace(cp)
 except Exception:
-    pass
+    _LOG.warning("cpp-deep cache: failed to write %s", Path(result.path).name)
```

---

### H6. `cache.py:95-108` — `load_all()` 死代码+文档误导

**提交**: `a2539f6`(缓存架构)  
**严重度**: HIGH(死代码+文档声称流式实为全量)  

**当前代码**:

```python
# cache.py:95-108
def load_all(unit_paths: list[str], args: list[str]) -> list[TUResult]:
    """Stream-load all cached TUResults in batch order.
    Each file is loaded and immediately yielded so memory holds at most one
    deserialised TUResult at a time.           # ← 文档: "at most one" (假的)
    """
    results: list[TUResult] = []               # ← 实现: 全量列表
    for path in unit_paths:
        r = load(path, args)
        if r is not None:
            results.append(r)
        else:
            _LOG.warning("cpp-deep cache: missing entry for %s", Path(path).name)
    return results                              # ← 一次返回全部
# 全局搜索: 无人调用此函数
```

**修改建议**:

```diff
-def load_all(unit_paths: list[str], args: list[str]) -> list[TUResult]:
-    """Stream-load all cached TUResults in batch order.
-
-    Each file is loaded and immediately yielded so memory holds at most one
-    deserialised TUResult at a time.
-    """
-    results: list[TUResult] = []
+def load_all(unit_paths: list[str], args: list[str]) -> Generator[TUResult, None, None]:
+    """Yield cached TUResults one at a time so memory holds at most one result."""
     for path in unit_paths:
         r = load(path, args)
         if r is not None:
-            results.append(r)
+            yield r
         else:
             _LOG.warning("cpp-deep cache: missing entry for %s", Path(path).name)
-    return results
```

如果保持死代码状态，则直接删除。

---

## 二、MEDIUM Priority(18 项)

---

### M1. `merge.py:94` — Edge source 未 canonicalize

**提交**: `8ff714e`  
**当前代码**: 同 H1 的 92-103 行  
**影响**: 方法所属类被 USR 折叠到另一文件时，`contain`/`method` 边静默丢弃

```diff
     if s.parent_id and s.parent_id in existing_ids:
+        # If the class was itself USR-remapped, use its canonical id as the source.
+        edge_source = usr_to_id.get(getattr(s, 'parent_usr', ''), s.parent_id)
         all_edges.append({
-            "source": s.parent_id,
+            "source": edge_source if edge_source in existing_ids else s.parent_id,
             "target": canonical_id,
```

---

### M2. `pipeline.py:275-288` — 方法节点反推 stem 错误

**提交**: `c67bf2f`  
**当前代码**:

```python
# pipeline.py: _baseline_file_ids
if not (isinstance(label, str) and label.endswith("()")):
    continue
name = label[:-2].lstrip(".")
# ... 剥离 suffix = "_" + normalize_id(name)
```

**影响**: `Foo::bar()` → id=`"src_main_foo_bar"`, 剥离 `_bar` → `"src_main_foo"`(应是 `"src_main"`)

```diff
     if not (isinstance(label, str) and label.endswith("()")):
         continue
     name = label[:-2].lstrip(".")
     if not name:
         continue
+    # Skip method nodes (label starts with ".") — they have an extra
+    # class-name segment in their id that we can't strip cleanly.
+    # File-level functions give us the correct stem directly.
+    if label.startswith("."):
+        continue
     suffix = "_" + normalize_id(name)
     sid = str(nid)
     if sid.endswith(suffix):
```

---

### M3. `clang_index.py:449` — extent 匹配只用 basename

**提交**: `c67bf2f`  
**当前代码**:

```python
# clang_index.py:449-450
fname = Path(loc.file.name).name
line = loc.line
for ext_file, start, end, fid in extents_by_line:
    if ext_file == fname and start <= line <= end:   # ← basename only
```

**修改建议**:

```diff
-fname = Path(loc.file.name).name
+fname = Path(loc.file.name).resolve().as_posix()  # full path for disambiguation
 line = loc.line
 for ext_file, start, end, fid in extents_by_line:
     if ext_file == fname and start <= line <= end:
```

相应的 `func_extents` 记录处也需改为完整路径:

```diff
# clang_index.py: func_extents 记录处
 func_extents.append((
-    Path(ext.start.file.name).name,
+    Path(ext.start.file.name).resolve().as_posix(),
     ext.start.line, ext.end.line, nid,
 ))
```

---

### M4. `pipeline.py:337-350` — `_common_root` 推断与 baseline 不一致

**提交**: `c67bf2f`  
**影响**: fallback ID 计算用错误的 root

```diff
# pipeline.py: _collect_cpp_files
     root = _common_root(files)
+    _LOG.debug("cpp-deep: inferred scan root: %s", root)
     return sorted(files), root
```

此问题的主要缓解已在后续 commit(`b063306`)通过 `_baseline_file_ids` + `stem_of` 回调实现——大部分符号 ID 不再依赖 `_common_root`。遗留风险仅限于无基线符号的文件(如独立头文件)。

---

### M5. `cache.py:50` — `sorted(args)` 破坏有序 flag

**提交**: `a2539f6`  
**当前代码**:

```python
# cache.py:48-51
h.update(Path(tu_path).resolve().as_posix().encode())
h.update(b"\x00")
h.update(" ".join(sorted(args)).encode())   # ← sorted() 破坏 -include / -I 顺序
```

**修改建议**:

```diff
 h.update(Path(tu_path).resolve().as_posix().encode())
 h.update(b"\x00")
-h.update(" ".join(sorted(args)).encode())
+h.update(" ".join(args).encode())  # preserve flag order
```

---

### M6. `pipeline.py:222-227` — Cache miss 只有 LOG.warning

**提交**: `a2539f6`  
**当前代码**:

```python
# pipeline.py: merge 阶段
else:
    _LOG.warning("cpp-deep: cache miss for %s", unit.path.name)
```

**修改建议**:

```diff
 else:
-    _LOG.warning("cpp-deep: cache miss for %s", unit.path.name)
+    _LOG.error("cpp-deep: cache miss for %s — TU will be absent from the graph", unit.path.name)
+    cache_misses.append(unit.path.name)
+# After the merge loop:
+if cache_misses:
+    _LOG.error("cpp-deep: %d TUs had cache misses and are MISSING from the graph", len(cache_misses))
```

---

### M7. `pipeline.py` — 串行路径缺少 SLOW 标签

**提交**: `f4e73cc`  
**当前代码**:

```python
# pipeline.py: 串行路径
_log_progress(i + 1, unit.path.name, elapsed, cached=cached)
```

并行路径的 `_log_progress` 已有 `elapsed > 30` 检查(第145行)，串行路径的日志也走同一个 `_log_progress`。✅ **此问题已不存在**。

---

### M8. `pipeline.py` — `_maybe_gc(force)` 无效 + 线程时机错误

**提交**: `b063306`  
**当前代码**:

```python
# pipeline.py:151-155
def _maybe_gc(force: bool = False) -> None:
    if force:
        gc.collect()
```

**修改建议**:

```diff
-def _maybe_gc(force: bool = False) -> None:
-    """..."""
-    if force:
-        gc.collect()
+def _maybe_gc() -> None:
+    """Force a GC cycle. Called from the main thread after Futures are consumed."""
+    gc.collect()
```

调用处同步简化:

```diff
 if done_count % _GC_INTERVAL == 0:
-    _maybe_gc(force=True)
+    _maybe_gc()
```

---

### M9. `compile_db.py:131` — compile_commands.json 路径无根范围检查

**提交**: `c67bf2f`  
**当前代码**:

```python
# compile_db.py:131
src = (directory / file_field).resolve() if not Path(file_field).is_absolute() \
      else Path(file_field).resolve()
```

**修改建议**:

```diff
 src = (directory / file_field).resolve() if not Path(file_field).is_absolute() \
       else Path(file_field).resolve()
+# Validate that the resolved path is within the expected root
+try:
+    src.relative_to(root)  # raises ValueError if outside root
+except ValueError:
+    _LOG.warning("cpp-deep: compile_db entry %s is outside scan root, skipping", src)
+    continue
```

---

### M10. `compile_db.py:201-204` — `_abspath` 无路径验证

**提交**: `c67bf2f`  

```diff
 def _abspath(p: str, directory: Path) -> str:
     p = p.strip('"')
     pp = Path(p)
-    return str(pp if pp.is_absolute() else (directory / pp).resolve())
+    resolved = pp if pp.is_absolute() else (directory / pp).resolve()
+    # Log a warning for include dirs outside the project boundary
+    if not str(resolved).startswith(str(directory.resolve())):
+        _LOG.debug("cpp-deep: external include dir %s", resolved)
+    return str(resolved)
```

---

### M11. `clang_index.py:42-52` — `GRAPHIFY_LIBCLANG` 不加验证的 DLL 加载

**提交**: `c67bf2f`  

```diff
 env = os.environ.get(_LIB_ENV, "").strip()
 if env:
+    if not Path(env).is_file():
+        _LOG.warning("GRAPHIFY_LIBCLANG=%s is not a file, ignoring", env)
+    else:
         cands.append(env)
```

---

### M12. `cache.py:89` — `exists()` 让异常传播

**提交**: `a2539f6`  

```diff
 def exists(tu_path: str, args: list[str]) -> bool:
     """True if this TU has a valid cache file."""
-    cp = cache_path(tu_path, args)
-    return cp is not None and cp.is_file()
+    try:
+        cp = cache_path(tu_path, args)
+        return cp is not None and cp.is_file()
+    except Exception:
+        return False
```

---

### M13. `__main__.py:4668-4678` — FileHandler 创建失败静默吞

**提交**: `ac54db6`  

```diff
 try:
     _fh = logging.FileHandler(...)
     ...
     print(f"[graphify extract] Progress log: {graphify_out / 'cpp_deep.log'}")
 except Exception:
-    pass
+    import traceback
+    _LOG = logging.getLogger(__name__)
+    _LOG.warning("Failed to create progress log file: %s", traceback.format_exc())
```

---

### M14. `cache.py:72` — `tmp.replace(cp)` Windows 上不原子

**提交**: `a2539f6`  
**说明**: Windows 上 `Path.replace()` 在目标已存在时非原子。可用重试+回退策略:

```diff
 tmp.write_text(payload, encoding="utf-8")
-tmp.replace(cp)
+try:
+    tmp.replace(cp)
+except OSError:
+    # Windows: target may be locked by AV/another process
+    cp.unlink(missing_ok=True)
+    tmp.rename(cp)
```

---

### M15. `records.py:38-124` — `from_dict(**d)` 无输入验证

**提交**: `a2539f6`  

```diff
 @classmethod
 def from_dict(cls, d: dict[str, Any]) -> SymbolRecord:
+    # Keep only known fields to reject extra/crafted keys
+    known = {"usr", "node_id", "label", "kind", "source_file", "line",
+             "module", "is_definition", "parent_id", "parent_relation"}
+    filtered = {k: v for k, v in d.items() if k in known}
-    return cls(**d)
+    return cls(**filtered)
```

(同样适用于 `CallRecord`、`MacroRecord`、`MacroUse`)

---

### M16. `b063306` — Commit message 误导("修bug"实为性能优化)

**当前 message**: `[Update]增强cpp-deep内存优化、并行解析、进度日志、Python工具链和Roslyn原型` 中 claiming "修复known_macros空集合导致宏use边全丢的bug"

**建议**: 无需修改代码。纯文档/commit message 问题，已记录。后续 commit message 建议更精确地区分 "fix" 和 "perf"。

---

### M17. `pipeline.py:34-44` — `_status_file().mkdir()` 副作用

**提交**: `799fe60`  

```diff
 def _status_file() -> Path | None:
     env = os.environ.get("GRAPHIFY_OUT", "").strip()
     base = Path(env) if env else Path("graphify-out")
+    # Don't create the directory tree if it doesn't exist yet —
+    # the output directory is created by the main extract flow.
+    if not base.exists():
+        return None
-    base.mkdir(parents=True, exist_ok=True)
+    if not base.is_dir():
+        return None
     return base / ".cpp_deep_status.json"
```

---

### M18. `compile_db.py:156-158` — `_split_command` 不处理引号

**提交**: `c67bf2f`  

```diff
+import shlex
+
 def _split_command(command: str) -> list[str]:
     """Split a shell-like compiler command line into arguments."""
-    return [tok for tok in re.split(r"\s+", command.strip()) if tok]
+    try:
+        return shlex.split(command.strip(), posix=False)
+    except ValueError:
+        # Fall back to the simple split for malformed commands
+        return [tok for tok in re.split(r"\s+", command.strip()) if tok]
```

---

## 三、LOW Priority(12 项)

---

### L1. `compile_db.py:138-139` — bare `except: continue`

```diff
         except Exception:
+            _LOG.debug("cpp-deep: skipping malformed compile_db entry: %s", exc_info=True)
             continue
```

### L2. `clang_index.py:200,210` — Index/TU 未显式释放

**状态**: ✅ 已在 `b063306` 修复(`del tu`)

### L3. `compile_db.py:222-228` — 未映射 MSVC 标准值静默

```diff
-return m.get(std.lower(), "")
+result = m.get(std.lower(), "")
+if not result and std:
+    _LOG.debug("cpp-deep: unmapped MSVC std '%s', falling back to clang default", std)
+return result
```

### L4. `clang_index.py:384` — 不捕获 `CXX_OPERATOR_CALL_EXPR`

```diff
# _walk_calls 函数中, CALL_EXPR 检查后增加
 if node.kind == _CURSORKIND.CALL_EXPR:
     ...
+elif node.kind == _CURSORKIND.CXX_OPERATOR_CALL_EXPR:
+    callee = node.referenced
+    if callee is not None:
+        result.calls.append(CallRecord(
+            caller_id=caller_id,
+            callee_usr=callee.get_usr() or "",
+            callee_name=callee.spelling or node.spelling or "",
+            source_file=_rel(node.location.file.name) if node.location and node.location.file else "",
+            line=node.location.line if node.location else 0,
+        ))
```

### L5. `clang_index.py:432` — 全 TU walk 的单异常中止

```diff
# _walk 中的 get_children() 循环改为逐子防御:
 for child in cursor.get_children():
-    k = child.kind
-    # class/struct ...
+    try:
+        k = child.kind
+        # class/struct ...
+    except Exception as child_exc:
+        result.diagnostics.append(f"child walk failed: {child_exc}")
+        continue
```

### L6. `clang_index.py:222-226` — `_rel` fallback 返回绝对路径

```diff
 def _rel(path: str) -> str:
     try:
         return Path(path).resolve().relative_to(root).as_posix()
     except Exception:
+        _LOG.debug("cpp-deep: path %s outside root %s, using absolute", path, root)
         return Path(path).as_posix()
```

### L7. `usr_id.py:73-76` — file_node_id fallback 与基线不一致

**状态**: ✅ 已通过 `file_id_of` 回调缓解(当基线文件节点存在时不走 fallback)。仅影响无基线文件节点的文件(罕见)。

### L8. `macro.py:69` — fallback file_node_id 边悬空

```diff
-file_id = m.file_id or file_node_id(m.source_file)
-_add_edge(file_id, m.node_id, "contains", m.source_file, m.line, "macro_def")
+file_id = m.file_id or file_node_id(m.source_file)
+if file_id in valid_file_ids:  # 只对实际存在的文件节点添加边
+    _add_edge(file_id, m.node_id, "contains", m.source_file, m.line, "macro_def")
```

### L9. `clang_index.py:470-477` — `del tu` 不保证同步释放

**状态**: 已部分缓解。完整修复需要直接调用 ctypes 的 dispose 函数。

```python
# 更可靠的方式(如果 binding 支持):
from clang.cindex import TranslationUnit_dispose
TranslationUnit_dispose(tu)
```

### L10. `cache.py:70-72` — .tmp 孤儿文件

```diff
# 在 write() 中, replace 前加入清理逻辑
+tmp_orphan = cp.with_suffix(".tmp")
+if tmp_orphan.exists():
+    tmp_orphan.unlink(missing_ok=True)
```

或在 `clear()` 中一并清理。

### L11. `pipeline.py:67-69` — `_write_status` .tmp 残留

**同 L10**，状态文件的原子写入也有同样问题。

### L12. `__main__.py:4636,4670` — 重复 main() 堆积 handler

```diff
 # __main__.py:4636 — 加 guard
 _log = logging.getLogger("graphify.cpp_deep")
 _log.setLevel(logging.INFO)
 _log.propagate = False
+if not _log.handlers:  # prevent duplicates on repeated main() calls
     _sh = logging.StreamHandler(sys.stderr)
     _sh.setFormatter(_fmt)
     _log.addHandler(_sh)
```

---

*审查由 open-code-review 插件 + 两个 Explore 代理并行执行。代码行与 diff 均基于当前 working tree 验证。*
