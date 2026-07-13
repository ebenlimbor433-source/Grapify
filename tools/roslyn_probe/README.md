# RoslynProbe — C# 深度解析可行性原型

目的:用 Roslyn(C# 官方编译器 API)对 **同一个 C# 工程** 做语义级调用解析,和 graphify 现有的 tree-sitter 图谱对比,量化 Roslyn 能把两个失败指标改善多少:

| 指标 | tree-sitter 基线(实测) | Roslyn 目标 |
|---|---|---|
| 跨程序集调用占比 | **1.8%** | 应大幅提升 |
| 孤立方法占比 | **48%** | 应大幅下降 |
| 调用边悬空到桩占比 | **53%** | 应大幅下降 |

这是**原型**,不是最终集成 —— 用数据决定是否值得做完整的 `csharp_deep` 包。

## 前提:安装 .NET SDK

原型用 `dotnet` 跑,通过 MSBuildLocator 找 SDK 自带的 MSBuild,**不需要 Visual Studio**。

```bash
# 确认 SDK 已装(要 SDK,不是只有 runtime)
dotnet --list-sdks
```

- 若输出为空 → 装 .NET SDK(建议 8.0):https://dotnet.microsoft.com/download
  - 内网:让内部镜像/管理员提供 SDK 安装包,或用离线安装器。
- NuGet 包(Roslyn)从你的 NuGet 源拉。若在内网,确保 `Microsoft.CodeAnalysis.Workspaces.MSBuild`、`Microsoft.Build.Locator` 在内部 NuGet 镜像里可用(见下方"内网 NuGet")。

## 运行步骤

```bash
cd tools/roslyn_probe

# 1. 还原 + 编译原型(第一次会拉 NuGet 包)
dotnet build -c Release

# 2. 对目标工程的某个 .sln 跑分析。建议先用中等规模的 sln 验证:
#    Framework/RPFramework_CIBuild.sln = 35 个工程,能体现跨程序集又不太大。
dotnet run -c Release -- "E:/svn/3DSoftware/RobotPilot/trunk/Client/Framework/RPFramework_CIBuild.sln" ./out

#    验证通过后再上全量主解决方案(143 工程,较慢):
# dotnet run -c Release -- "E:/svn/3DSoftware/RobotPilot/trunk/Client/RobotPilot/RobotPilot_Dev.sln" ./out
```

输出到 `tools/roslyn_probe/out/`:
- `calls.json` — 去重后的调用边(caller/callee 全限定名、各自程序集、被调方是否有源码、是否扩展方法、是否跨程序集)
- `symbols.json` — 所有方法符号(是否有定义)
- `summary.json` — 汇总统计(直接可读)

## 对比分析

```bash
# 用现有的 graphify 图谱做基线对比
python compare_roslyn_vs_treesitter.py ./out "E:/svn/3DSoftware/RobotPilot/trunk/Client/graphify-out/graph.json"
```

会打印 tree-sitter vs Roslyn 的并排指标表。**注意**:graph.json 是全量工程(7634 文件)生成的;若原型只跑了 `RPFramework_CIBuild.sln`(部分工程),两边口径不同——`summary.json` 里 Roslyn 自身的绝对值更适合先看趋势(跨程序集边数、扩展方法解析数、外部 vs 源码占比)。要严格可比,就对**同一个 sln 覆盖的范围**跑 graphify,或直接看 Roslyn 侧的 `cross_assembly_pct` 是否远高于基线的 1.8%。

## 排障

- **`no MSBuild found`**:SDK 没装好,`dotnet --list-sdks` 要有输出。
- **`failed to open solution` / 大量 compile 失败**:packages.config 工程可能需要先 `nuget restore <sln>` 或 `msbuild -t:restore`。老式 .NET Framework 工程尤其如此。少量工程失败不影响趋势(summary 里有 `compileFailures` 计数)。
- **NuGet 包拉不到(内网)**:见下。

## 内网 NuGet

若 `dotnet build` 拉不到 Roslyn 包,配置内部源:

```bash
# 在 tools/roslyn_probe/ 下建 nuget.config 指向内部镜像
dotnet nuget add source http://<内部nuget镜像>/v3/index.json -n internal
# 或编辑 NuGet.Config 的 packageSources
```

`.csproj` 里的包版本(`4.9.2` / `1.7.8`)若内部镜像没有,改成镜像里有的相近版本即可(Roslyn 4.x 的 API 对本原型都兼容)。

## 这个原型证明什么

如果 Roslyn 的 `cross_assembly_pct` 远高于 1.8%、`isolated_method_pct` 远低于 48%、并解析出成百上千个 tree-sitter 完全丢失的扩展方法调用 —— 就用数据证明了完整 `csharp_deep`(Roslyn 深度解析)值得做,架构可完全复用 `graphify/cpp_deep/` 的模式。
