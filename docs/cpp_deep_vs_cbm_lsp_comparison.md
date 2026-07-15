# cpp_deep (libclang) vs CBM Hybrid LSP — 对比分析

**日期**: 2026-07-13

---

## 一、架构对比

| 维度 | cpp_deep(Graphify) | CBM Hybrid LSP |
|---|---|---|
| **引擎** | libclang(真实编译器) | tree-sitter AST + 自建类型推导 |
| **语言** | Python | C |
| **集成方式** | opt-in plugin(`resolver_registry`) | 内置 pipeline 必选阶段 |
| **解析范围** | 仅 C/C++ | 10 语言(Go/C/C++/Python/TS/C#/Java/Kotlin/Rust/PHP/Perl) |
| **代码量** | ~2,200 行 Python | ~36,000 行 C(仅 LSP 层,不含 pipeline) |

---

## 二、C/C++ 解析能力对比

### 2.1 宏展开

| 特性 | cpp_deep | CBM Hybrid LSP |
|---|---|---|
| **机制** | libclang 全预处理(编译器级) | 自建 `cbm_preprocess()` + 展开源码二次 LSP |
| **宏定义节点** | ✅ 有(type=macro) | ❌ 无 |
| **宏展开 uses 边** | ✅ caller→macro 溯源 | ❌ 无 |
| **函数式宏** | ✅ 展开后调用自动捕获 | ✅ 二次 LSP 解析展开后调用 |
| **#ifdef/#if** | ✅ libclang 只取激活分支 | ✅ 从展开 AST 恢复被跳过的定义 |
| **宏内调用解析** | ✅ post-expansion AST | ✅ 展开后 LSP |
| **宏节点追溯** | ✅ macro→真实目标 | ❌ 无(不建宏节点) |

**结论**: cpp_deep 在宏的处理上**更完整**——不仅解析了宏展开后的调用,还把宏本身作为一等节点纳入图谱,形成 `caller→MACRO→real_target` 三级溯源链。

### 2.2 跨文件/跨模块调用

| 特性 | cpp_deep | CBM Hybrid LSP |
|---|---|---|
| **机制** | USR(Unified Symbol Resolution)全局匹配 | 共享只读注册表 + 模块→定义倒排索引 |
| **符号去重** | USR 映射定义优先 | `CBMLSPDef` 按模块匹配 |
| **跨 DLL 标注** | ✅ module 标签 + cross_module_call | ❌ 无(仅定义归属模块) |
| **标准库** | ❌ 无(依赖 libclang 跟随 #include) | ✅ 手写 C/C++ 标准库注册表 |
| **模板** | ✅ libclang 原生支持 | ⚠️ 多级回退 + pending template call |
| **函数指针** | ❌ libclang 编译时不可跟踪 | ⚠️ 赋值分析(`fp = &func`) |
| **智能指针** | ✅ libclang 自动解引用 | ✅ 显式黑名单(`unique_ptr/shared_ptr`) |
| **虚函数** | ❌ AST 级无法确定运行时类型 | ⚠️ 基类遍历+策略标记(`lsp_virtual_dispatch`) |

**结论**: cpp_deep 的核心优势是 **USR 精确性**(libclang 编译器级别的符号身份,不会因重名误匹配),但 CBM LSP 在某些 C++ 特有场景(函数指针追踪、虚函数分派标记)有自建能力。

### 2.3 类型推导

| 特性 | cpp_deep | CBM Hybrid LSP |
|---|---|---|
| **引擎** | libclang 编译器类型系统 | tree-sitter AST + 自建 50+ 节点类型求值器 |
| **精度** | 编译器级(100%标准兼容) | tree-sitter 语法级(比编译器差) |
| **模板实例化** | ✅ libclang 自动实例化 | ⚠️ 6 级回退 + pending template call |
| **ADL** | ✅ libclang 内置 | ✅ 自建 ADL(最多 8 个命名空间) |
| **命名空间** | ✅ libclang 处理 | ✅ 自建作用域栈+using 指令 |
| **运算符重载** | ✅ libclang 自动解析 | ⚠️ `operator()` 处理 |
| **隐式转换** | ✅ libclang 编译器处理 | ❌ 不处理 |

**结论**: 类型推导上 libclang 碾压——编译器 vs AST 级别是维度的差异。但 CBM LSP 在没有编译器的情况下实现了惊人的覆盖率。

---

## 三、架构设计对比

### 3.1 内存管理

| | cpp_deep | CBM Hybrid LSP |
|---|---|---|
| **模式** | Python GC + 手动 `del tu` + `gc.collect()` | Scratch arena(每文件独立,用完立即释放) |
| **峰值** | 并行 4 worker × TU 原生内存(~2GB) | O(1) 每个 worker(scratch arena 分时复用) |
| **可靠性** | 依赖 GC 时机(已加 periodic GC) | 硬保证:arena 销毁 = 内存释放 |

**结论**: CBM LSP 的 scratch arena 模式在内存管理上**更优秀**。

### 3.2 并行模型

| | cpp_deep | CBM Hybrid LSP |
|---|---|---|
| **模式** | `ThreadPoolExecutor`(Python 线程池) | 多 worker 进程/线程,共享只读注册表 |
| **并发安全** | GIL 释放(libclang C 调用) + 无共享状态 | `read_only` flag 防并发修改 + 否定记忆化 |
| **worker 数** | 可配(`--cpp-workers N`) | 自适应(基于 CPU 核心) |

**结论**: 两者都在并行方面做得不错,cpp_deep 的优势是无需多进程(序列化开销),CBM LSP 的优势是只读注册表天然并发安全。

### 3.3 缓存与增量

| | cpp_deep | CBM Hybrid LSP |
|---|---|---|
| **缓存机制** | `clang_cache/<hash>.json`(文件内容 hash) | ❌ 无内置缓存 |
| **增量更新** | `graphify update --cpp-deep`(manifest 检测变化) | ❌ 无内置增量 |
| **崩溃恢复** | ✅ 已完成 TU 缓存保留,重跑跳过 | ❌ 无 |

**结论**: 缓存和增量更新是 cpp_deep 独有。

---

## 四、标准库支持对比

| 特性 | cpp_deep | CBM Hybrid LSP |
|---|---|---|
| **C 标准库** | ❌ 依赖 libclang 跟随 `#include` 解析 | ✅ 手写 80 函数 + FILE |
| **C++ 标准库** | ❌ 同上 | ✅ 947 行手写数据(std::vector/map/smart_ptr/...) |
| **MSVC/Win32 API** | ❌ 无 | ❌ 两者都不支持 |

**结论**: CBM LSP 的手写标准库在有 `#include` 路径问题的场景下非常有用(libclang 缺少系统头路径时会失败)。

---

## 五、可维护性对比

| | cpp_deep | CBM Hybrid LSP |
|---|---|---|
| **依赖** | Python + libclang(26MB wheel) | C 编译器 + tree-sitter |
| **编译** | 无需编译(pure Python + C 扩展) | 需要 C 编译(CMake + 跨平台) |
| **调试** | Python traceback,简单 | GDB/lldb,复杂 |
| **新增语言** | 需写 Python 模块(libXXX 绑定) | 需写 C 模块(500-5600 行) |
| **错误处理** | Python 异常链 | C 返回值 + arena 管理 |

**结论**: cpp_deep 在可维护性上明显占优(Python + 现成的 libclang 绑定)。

---

## 六、核心差异总结

| 维度 | cpp_deep 优势 | CBM Hybrid LSP 优势 |
|---|---|---|
| **类型精度** | ⭐⭐⭐ libclang 编译器级 | ⭐⭐ AST 推导 |
| **多语言** | ❌ 仅 C/C++ | ⭐⭐⭐ 10 语言 |
| **宏处理** | ⭐⭐⭐ 宏节点+uses 边+展开 | ⭐⭐ 展开+二次 LSP |
| **标准库** | ❌ 依赖 include | ⭐⭐⭐ 手写注册表 |
| **内存管理** | ⭐⭐ GC | ⭐⭐⭐ Scratch Arena |
| **增量+缓存** | ⭐⭐⭐ 文件级缓存 | ❌ 无 |
| **可维护性** | ⭐⭐⭐ Python | ⭐⭐ C |
| **部署** | `pip install graphifyy[cpp]` | 需要 C 编译工具链 |
| **性能** | 线程池(受 GIL 影响小) | 原生 C(极快) |
| **知识图谱集成** | ⭐⭐⭐ 完整集成(macro nodes, uses edges, cross_module, EXTRACTED) | ❌ 无(仅调用解析) |

---

## 七、可互相借鉴的设计

### cpp_deep → CBM LSP

1. **缓存机制**: 按 TU 的(path+flags+content)hash 缓存解析结果,崩溃恢复和增量更新
2. **宏节点建模**: 把宏本身作为一等实体纳入类型系统
3. **USR 作为全局标识**: libclang 的 USR 比自建 QN 更稳定

### CBM LSP → cpp_deep

1. **Scratch Arena 内存模型**: 替代当前"全量 results 列表→合并"的内存峰值
2. **共享只读注册表**: 构建一次,多 worker 并发读,替代当前的 USR→id dict
3. **手写标准库**: 当 libclang 缺少 include 路径时,用预设类型/函数签名兜底
4. **否定记忆化**: 缓存失败的调用查找,避免重复遍历
5. **生成文件跳过**: `*.pb.cc` 等体量大语义低的文件直接跳过
6. **AST walk 深度限制**: 防止宏展开爆炸或深度嵌套文件导致 OOM
