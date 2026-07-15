# cpp_deep 待改进项

**来源**: 代码审查(36 项) + CBM LSP 对比分析
**日期**: 2026-07-13

---

## P0 — 防卡死

### 1. Walk 深度 + 步数限制

**问题**: 巨型头文件(如 `windows.h`, `stdafx.h`)或模板递归爆炸导致单 TU 永远卡在 libclang C 调用里,GIL 锁死整个进程。

**方案**: `clang_index.py` 的 `_walk` 加深度守卫,`_walk_calls` 加步数上限。

```python
_MAX_WALK_DEPTH = 512
_WALK_STEPS_BUDGET = 100_000

def _walk(cursor, enclosing_id, depth=0):
    if depth > _MAX_WALK_DEPTH:
        return
    for child in cursor.get_children():
        _walk(child, enclosing_id, depth + 1)
```

**代码量**: ~10 行
**影响文件**: `graphify/cpp_deep/clang_index.py`
**来源**: CBM LSP 分析 §2.1/2.2

---

## P1 — 图谱精度

### 2. 调用解析策略标记(Strategy Tags)

**问题**: cpp_deep 产生的每条 `calls` 边都是 EXTRACTED,但不区分"怎么解析的"。

**方案**: 在 `CallRecord` 增加 `strategy` 字段,在 clang cursor 遍历时标记:

```
direct          — 直接函数调用(当前默认)
virtual_method  — 通过基类找到的虚函数
smart_ptr       — 智能指针解引用
operator_call   — functor (operator())
template_inst   — 模板实例化
```

**代码量**: ~20 行(records.py + clang_index.py)
**影响文件**: `graphify/cpp_deep/records.py`, `graphify/cpp_deep/clang_index.py`
**来源**: CBM LSP 分析 §1.1

### 3. 调用上下文 FQN

**问题**: 调用边的 source/target 是内部 node_id(`src_util_helper`),不可读且跨运行不稳定。

**方案**: `CallRecord` 增加 `caller_fqn`/`callee_fqn` 字段,用 `命名空间::类::方法` 格式。

**代码量**: ~5 行
**影响文件**: `graphify/cpp_deep/records.py`, `graphify/cpp_deep/clang_index.py`
**来源**: CBM LSP 分析 §1.2

---

## P2 — 性能/兜底

### 4. 否定记忆化(Neg Memo)

**问题**: `merge.py` 中建立 USR→id 索引时,大量外部/系统库符号查找失败,但每次都遍历了完整的 node_by_id 表。

**方案**: 缓存失败查找的 `(type_qn, member_name)` 对,命中时直接返回 NULL,跳过昂贵回退。

**代码量**: ~30 行
**影响文件**: `graphify/cpp_deep/merge.py` 或新 `graphify/cpp_deep/neg_cache.py`
**来源**: CBM LSP 分析 §1.4

### 5. 标准库预设兜底

**问题**: libclang 缺少 `#include` 路径时系统库符号无法解析。

**方案**: 创建 `graphify/cpp_deep/stdlib.py`,含 C/C++ 常用标准库函数类型签名。当 libclang 无法跟随 `#include` 时用预设定义补充符号。

**代码量**: ~100 行
**影响文件**: 新 `graphify/cpp_deep/stdlib.py`, `graphify/cpp_deep/clang_index.py`
**来源**: CBM LSP 分析 §2.3

---

## P3 — 架构优化

### 6. 共享 usr_to_id 注册表

**问题**: 当前 `merge_into_graph` 在每个 batch 中重建 `usr_to_id` 索引(仅基于当前 batch 的 TUResults)。

**方案**: 将 `usr_to_id` 的构建提前到并行解析完成后,所有 worker 读同一个只读字典。

**代码量**: 需重构 merge.py(~50 行)
**影响文件**: `graphify/cpp_deep/merge.py`, `graphify/cpp_deep/pipeline.py`
**来源**: CBM LSP 分析 §3.1

---

## 代码审查遗留(未修复)

详见 `docs/cpp_deep_code_review_checklist.md`。

### 仍需关注的

| ID | 优先级 | 描述 |
|---|---|---|
| H1 | HIGH | `merge.py:95` canonical_id 边目标 |
| H2 | HIGH | 缓存恢复无内容失效检查 |
| H3 | HIGH | `extract.py` bare except 收窄(已修) |
| M1 | MEDIUM | merge.py:94 edge source 未 canonicalize |
| M2 | MEDIUM | 方法节点反向 stem 恢复错误(已修) |
| M3 | MEDIUM | extent 匹配只用 basename(已修) |
| M6 | MEDIUM | cache miss 仅 LOG.warning(已修) |
| M9-M15 | MEDIUM | 安全/健壮性问题(低影响环境) |

---

## 对照表

| 来源 | 编号 | 状态 |
|---|---|---|
| 代码审查 | H1-H6, M1-M18, L1-L12 | 14/36 已修复 |
| CBM LSP 分析 | 1-6 | 待评估 |
