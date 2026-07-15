# 从 CBM Hybrid LSP 源码中可以借鉴的精度改进

**日期**: 2026-07-13
**源码**: `E:\sunhaixiang\tool\AI-Plugin\codebase-memory-mcp\codebase-memory-mcp`
**阅读文件**: `internal/cbm/lsp/c_lsp.c`(5,609行), `pass_parallel.c`(3,097行), `pass_lsp_cross.c`(1,126行)

---

## 一、可以立即实施(低代价,高收益)

### 1.1 调用解析策略标记(Strategy Tags)

**CBM 做法**: 每条 `CBMResolvedCall` 包含 `strategy` 字段,记录"这个调用是怎么被解析的"。

```
lsp_type_dispatch    → 直接在声明类型上找到
lsp_virtual_dispatch → 通过基类找到(多态)
lsp_base_dispatch    → 在基类上找到但非虚
lsp_smart_ptr_dispatch→ 通过智能指针解引用找到
lsp_operator         → functor 调用(operator())
lsp_direct           → C 模式直接名称解析
lsp_name_lookup      → C++ 作用域链解析
lsp_adl              → ADL(参数依赖查找)成功
lsp_scoped           → 限定名(::)回退成功
lsp_template         → 模板函数调用
lsp_func_ptr         → 静态函数指针目标
lsp_dll_resolve      → GetProcAddress/dlsym 解析
lsp_unresolved       → 未解析(保留原因字符串)
```

**cpp_deep 可改进**: 在 `CallRecord` 中增加 `strategy` 字段,在 clang_index.py 遍历时根据 cursor kind 标记:

```python
# clang_index.py: _walk_calls
if node.kind == _CURSORKIND.CALL_EXPR:
    callee = node.referenced
    # ... 现有逻辑 ...
    result.calls.append(CallRecord(
        caller_id=caller_id,
        callee_usr=callee.get_usr() or "",
        callee_name=callee.spelling,
        strategy=_strategy_label(node, callee),  # 新增
    ))
```

**价值**: 图查询时可以根据策略类型做加权(如 `lsp_virtual_dispatch` 的边图遍历时不跨越虚函数)。

### 1.2 上下文 caller_qn(FQN 而非 node_id)

**CBM 做法**: 每条调用记录的 `caller_qn` 是**全限定名**(`Module.Class.method`),不是内部 ID。

```
rc.caller_qn = ctx->enclosing_func_qn;  // "proj.pkg.Logger.log"
rc.callee_qn = callee_qn;               // "proj.pkg.File.write"
```

**cpp_deep 现状**: `CallRecord.caller_id` 是内部 node_id(如 `src_util_helper`),不直观,且在不同运行间可能变化。

**改进**: 在 CallRecord 中增加 `caller_fqn`/`callee_fqn` 字段:

```python
# clang_index.py: 在 _walk_calls 中
caller_fqn = _qualified_name_of(enclosing_func_cursor)
callee_fqn = _qualified_name_of(callee)
result.calls.append(CallRecord(
    caller_id=caller_id,
    caller_fqn=caller_fqn,       # 新增
    callee_fqn=callee_fqn,       # 新增
    ...
))
```

**价值**: 图谱中的查询可以用人类可读的 FQN 而非内部 hash ID。

### 1.3 生成文件预跳过

**CBM 做法**: `pass_parallel.c:2719-2728` 在跨文件 LSP 前检查文件路径:

```c
is_generated = strstr(rel, ".pb.go") || strstr(rel, "zz_generated")
            || strstr(rel, ".pb.cc") || strstr(rel, ".pb.h");
```

**cpp_deep 改进**: 在 `pipeline.py:_collect_cpp_files` 中增加生成文件预过滤:

```python
_GENERATED_PATTERNS = [
    "*.pb.cc", "*.pb.h", "*.pb-c.c", "*.pb-c.h",
    "*_generated.*", "zz_generated_*", "*/generated/*",
]

def _is_generated_file(path: Path) -> bool:
    from fnmatch import fnmatch
    return any(fnmatch(path.name, p) for p in _GENERATED_PATTERNS)
```

**价值**: 减少无意义 TU 解析,去除了生成文件产生的"假"调用边。

### 1.4 否定记忆化(Neg Memo)

**CBM 做法**: `c_lsp.c:2531-2601`。当在共享只读注册表上查找成员失败时,hash `(type_qn, member_name)` → 存入开放地址哈希集合。下一次相同查找直接返回 NULL,跳过基类遍历、短名扫描等昂贵回退。

```c
// 命中 neg memo → 跳过整个查找链
if (depth == 0 && ctx->registry_shared) {
    neg_h = c_neg_memo_hash(type_qn, member_name);
    if (c_neg_memo_contains(ctx, neg_h))
        return NULL;  // 已知失败,直接返回
}
```

**cpp_deep 改进**: 在 `merge.py` 或 `crossmod.py` 中增加一个**调用解析失败的缓存集**:

```python
# 当某个 (caller_qn, callee_name) 匹配失败(未能找到函数/方法)后,记录
# 后续相同查找直接跳过,避免重复扫描 node_by_id
_neg_cache: set[tuple[str, str]] = set()
```

**价值**: 在可预见的场景(库函数、外部符号)中可以显著加速。

---

## 二、中期可实施(值得,但需要小幅重构)

### 2.1 Walk 深度限制 + 步数预算

**CBM 做法**: 三个维度限制 AST 遍历:

```c
ctx->walk_depth        > C_LSP_MAX_WALK_DEPTH(512)  → 退出
ctx->eval_depth        > C_EVAL_DEPTH_LIMIT          → 返回 unknown
ctx->eval_steps++      > C_EVAL_MAX_STEPS_PER_FILE   → 返回 unknown
```

**cpp_deep 改进**: 在 `clang_index.py` 的 `_walk` 函数中增加深度守卫:

```python
_MAX_WALK_DEPTH = 512

def _walk(cursor, enclosing_id, depth=0):
    if depth > _MAX_WALK_DEPTH:
        return
    for child in cursor.get_children():
        _walk(child, enclosing_id, depth + 1)
```

**价值**: 防止某个文件中的模板递归爆炸或宏展开爆炸导致单 TU 卡死(你已遭遇过)。

### 2.2 迭代器预算(Eval Steps Budget)

**CBM 做法**: 在表达式类型求值循环中设置全局步数上限,超限后返回 `type_unknown` 而非继续。

**cpp_deep 改进**: 在 `_walk_calls` 中增加步数计数器:

```python
_WALK_STEPS_BUDGET = 100_000  # 每个 TU 最多处理的游标数

def _walk_calls(func_cursor, caller_id, _steps=[0]):
    for node in func_cursor.walk_preorder():
        _steps[0] += 1
        if _steps[0] > _WALK_STEPS_BUDGET:
            return  # 放弃继续,保护性退出
```

### 2.3 标准库预设

**CBM 做法**: `generated/c_stdlib_data.c`(132行) 和 `generated/cpp_stdlib_data.c`(947行)手写了 C/C++ 标准库的类型和函数。

```c
// 模板类注册示例
CBMRegisteredType { "std.vector", "Template", "std", "vector", ... }
CBMRegisteredFunc { "std.vector.push_back", "push_back", "Method", "void", ... }
```

**cpp_deep 改进**: 创建一个 `graphify/cpp_deep/stdlib.py`,在 libclang 缺少 include 路径时兜底:

```python
# 当 libclang 无法解析某个 #include 的目标时,
# 用预设的标准库定义补充符号(避免调用悬空)
_STDLIB_FUNCS = {
    "printf":  {"returns": "int",    "header": "stdio.h"},
    "malloc":  {"returns": "void*",  "header": "stdlib.h"},
    ...
}
```

---

## 三、长期可以考虑(代价较高,收益有限)

### 3.1 共享只读注册表

**CBM 做法**: 构建一次全项目定义的注册表 → finalize 哈希索引 → 设为只读 → 所有 worker 并发读。

```c
cbm_registry_finalize(reg);
reg->read_only = true;
// 之后 cbm_registry_add_* 调用全部 no-op
```

**cpp_deep 等效**: 当前的 `merge_into_graph` 已经做了类似的事情(build_symbol_index 构建 usr_to_id → merge 时查询)。但可以把 usr_to_id 的构建提前到并行解析阶段,所有 worker 读同一个 usr_to_id 字典(H2 的 usr→id 是定义优先,跨 worker 共享)。

### 3.2 Per-File Scratch Arena

**CBM 做法**: 每个文件在独立的 scratch arena 中解析,解析完成后只复制结果字符串,arena 销毁释放所有临时内存。

```c
CBMArena scratch;
cbm_arena_init(&scratch);
// 解析...
pxc_append_results(&r->arena, &r->resolved_calls, &out);
cbm_arena_destroy(&scratch);  // 一次性释放
```

**cpp_deep 等效**: 当前的"解析→写缓存→dispose TU"流程已经做到了类似效果。但 merge 阶段的 results 列表仍然是全量加载。可以考虑在 merge 时流式处理(逐个加载→合并→释放)而非全量加载。

---

## 四、不建议借鉴的

| CBM 特性 | 原因 |
|---|---|
| 自建类型推导引擎(50+节点,1126行) | libclang 是编译器级的,不需要降级到 AST 级 |
| 自建命名空间/ADL/作用域 | libclang 原生处理,不需要重复实现 |
| C 标准库手写数据 | cpp_deep 直接靠 libclang 跟随 #include,更精确 |
| 生成文件"早退退出" | cpp_deep 已经有 `_in_corpus` 过滤和 `.graphifyignore` |

---

## 五、建议实施的优先级

| 优先级 | 改进项 | 代码量 | 效果 |
|---|---|---|---|
| P0 | 生成文件预过滤(1.3) | ~15 行 | 减少无效 TU 解析,消除 pb 污染 |
| P0 | 调用策略标记(1.1) | ~20 行 | 图遍历时可按策略加权/跳过 |
| P0 | Walk 深度+步数限制(2.1/2.2) | ~10 行 | 防卡死,你的已知问题 |
| P1 | 否定记忆化(1.4) | ~30 行 | 加速重复失败的查找 |
| P1 | Caller FQN(1.2) | ~20 行 | 图谱可读性 |
| P2 | 标准库预设(2.3) | ~100 行 | 补 libclang 缺少 include 的兜底 |
| P3 | 共享 usr_to_id(3.1) | 需重构 merge | 跨 worker 去重加速 |
