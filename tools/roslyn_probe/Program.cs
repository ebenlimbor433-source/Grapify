using System.Text.Json;
using Microsoft.Build.Locator;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;
using Microsoft.CodeAnalysis.MSBuild;

namespace RoslynProbe;

// Feasibility probe: how much would Roslyn's semantic model improve graphify's C#
// call graph over the tree-sitter baseline? Emits calls.json + symbols.json for the
// Python comparison script to score against graphify-out/graph.json.
internal static class Program
{
    private static async Task<int> Main(string[] args)
    {
        if (args.Length < 1)
        {
            Console.Error.WriteLine(
                "Usage: RoslynProbe <path-to-.sln> [outDir]\n" +
                "  Loads the solution, resolves every call with the semantic model,\n" +
                "  and writes calls.json + symbols.json + summary.json to outDir (default: cwd).");
            return 2;
        }

        var slnPath = Path.GetFullPath(args[0]);
        var outDir = args.Length >= 2 ? Path.GetFullPath(args[1]) : Directory.GetCurrentDirectory();
        Directory.CreateDirectory(outDir);

        if (!File.Exists(slnPath))
        {
            Console.Error.WriteLine($"error: solution not found: {slnPath}");
            return 1;
        }

        // Must run before any Microsoft.CodeAnalysis.Workspaces.MSBuild type loads.
        RegisterMsBuild();

        using var workspace = MSBuildWorkspace.Create();
        workspace.WorkspaceFailed += (_, e) =>
        {
            // Legacy projects often emit benign warnings; only surface errors.
            if (e.Diagnostic.Kind == WorkspaceDiagnosticKind.Failure)
                Console.Error.WriteLine($"[workspace] {e.Diagnostic.Message}");
        };

        Console.Error.WriteLine($"Loading solution: {slnPath}");
        var sw = System.Diagnostics.Stopwatch.StartNew();
        Solution solution;
        try
        {
            solution = await workspace.OpenSolutionAsync(slnPath);
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"error: failed to open solution: {ex.Message}");
            Console.Error.WriteLine("Hint: ensure the .NET SDK is installed and the solution restores " +
                                    "(nuget packages available). For packages.config projects a NuGet restore " +
                                    "may be required first.");
            return 1;
        }

        var projects = solution.Projects.ToList();
        Console.Error.WriteLine($"Loaded {projects.Count} projects in {sw.ElapsedMilliseconds} ms");

        var calls = new List<CallRecord>();
        var symbols = new Dictionary<string, SymbolRecord>();
        int docCount = 0, compileFail = 0;

        foreach (var project in projects)
        {
            var assembly = project.AssemblyName ?? project.Name;
            Compilation? compilation;
            try
            {
                compilation = await project.GetCompilationAsync();
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine($"[compile] {project.Name}: {ex.Message}");
                compileFail++;
                continue;
            }
            if (compilation is null) { compileFail++; continue; }

            foreach (var tree in compilation.SyntaxTrees)
            {
                docCount++;
                var model = compilation.GetSemanticModel(tree);
                var root = await tree.GetRootAsync();

                // Record method definitions in this tree (for the isolated-method metric).
                foreach (var mdecl in root.DescendantNodes().OfType<MethodDeclarationSyntax>())
                {
                    if (model.GetDeclaredSymbol(mdecl) is IMethodSymbol ms)
                        RecordSymbol(symbols, ms, assembly, defined: true);
                }

                // Walk every invocation and resolve the callee precisely.
                foreach (var inv in root.DescendantNodes().OfType<InvocationExpressionSyntax>())
                {
                    var info = model.GetSymbolInfo(inv);
                    var callee = info.Symbol as IMethodSymbol
                                 ?? info.CandidateSymbols.OfType<IMethodSymbol>().FirstOrDefault();
                    if (callee is null)
                        continue;

                    var caller = EnclosingMethod(model, inv);
                    if (caller is null)
                        continue;

                    var calleeAsm = callee.ContainingAssembly?.Name ?? "";
                    var calleeInSource = callee.Locations.Any(l => l.IsInSource);

                    RecordSymbol(symbols, caller, assembly, defined: true);
                    RecordSymbol(symbols, callee, calleeAsm, defined: calleeInSource);

                    calls.Add(new CallRecord(
                        Caller: FqKey(caller),
                        Callee: FqKey(callee.OriginalDefinition),
                        CallerAssembly: assembly,
                        CalleeAssembly: calleeAsm,
                        CalleeInSource: calleeInSource,
                        IsExtension: callee.IsExtensionMethod,
                        IsCrossAssembly: !string.IsNullOrEmpty(calleeAsm) && calleeAsm != assembly
                    ));
                }
            }
        }

        // De-dup call edges (many call sites -> same caller/callee pair).
        var uniqueCalls = calls
            .GroupBy(c => (c.Caller, c.Callee))
            .Select(g => g.First())
            .ToList();

        var summary = new
        {
            solution = slnPath,
            projects = projects.Count,
            documents = docCount,
            compileFailures = compileFail,
            totalCallSites = calls.Count,
            uniqueCallEdges = uniqueCalls.Count,
            crossAssemblyEdges = uniqueCalls.Count(c => c.IsCrossAssembly),
            calleeInSourceEdges = uniqueCalls.Count(c => c.CalleeInSource),
            calleeExternalEdges = uniqueCalls.Count(c => !c.CalleeInSource),
            extensionMethodCalls = uniqueCalls.Count(c => c.IsExtension),
            definedMethods = symbols.Values.Count(s => s.Defined),
        };

        var opts = new JsonSerializerOptions { WriteIndented = false };
        await File.WriteAllTextAsync(Path.Combine(outDir, "calls.json"),
            JsonSerializer.Serialize(uniqueCalls, opts));
        await File.WriteAllTextAsync(Path.Combine(outDir, "symbols.json"),
            JsonSerializer.Serialize(symbols.Values, opts));
        await File.WriteAllTextAsync(Path.Combine(outDir, "summary.json"),
            JsonSerializer.Serialize(summary, new JsonSerializerOptions { WriteIndented = true }));

        Console.Error.WriteLine("=== SUMMARY ===");
        Console.Error.WriteLine(JsonSerializer.Serialize(summary, new JsonSerializerOptions { WriteIndented = true }));
        Console.Error.WriteLine($"Wrote calls.json / symbols.json / summary.json to {outDir}");
        return 0;
    }

    private static IMethodSymbol? EnclosingMethod(SemanticModel model, SyntaxNode node)
    {
        for (var n = node.Parent; n is not null; n = n.Parent)
        {
            if (n is MethodDeclarationSyntax or ConstructorDeclarationSyntax or
                LocalFunctionStatementSyntax or AccessorDeclarationSyntax or
                OperatorDeclarationSyntax)
            {
                return model.GetDeclaredSymbol(n) as IMethodSymbol;
            }
        }
        return null;
    }

    // Fully-qualified, overload-aware key: Namespace.Type.Method(paramTypes).
    private static string FqKey(IMethodSymbol m)
    {
        var container = m.ContainingType?.ToDisplayString() ?? "";
        var ps = string.Join(",", m.Parameters.Select(p => p.Type.ToDisplayString()));
        return $"{container}.{m.Name}({ps})";
    }

    private static void RecordSymbol(Dictionary<string, SymbolRecord> symbols,
        IMethodSymbol m, string assembly, bool defined)
    {
        var key = FqKey(m.OriginalDefinition);
        if (symbols.TryGetValue(key, out var existing))
        {
            if (defined && !existing.Defined)
                symbols[key] = existing with { Defined = true, Assembly = assembly };
            return;
        }
        symbols[key] = new SymbolRecord(key, assembly, defined);
    }

    private static void RegisterMsBuild()
    {
        if (MSBuildLocator.IsRegistered)
            return;
        var instances = MSBuildLocator.QueryVisualStudioInstances().ToList();
        if (instances.Count == 0)
        {
            Console.Error.WriteLine(
                "error: no MSBuild found. Install the .NET SDK (`dotnet --version` should work) " +
                "or Visual Studio Build Tools, then re-run.");
            Environment.Exit(1);
        }
        // Prefer the newest SDK instance.
        var chosen = instances.OrderByDescending(i => i.Version).First();
        Console.Error.WriteLine($"Using MSBuild: {chosen.Name} {chosen.Version} at {chosen.MSBuildPath}");
        MSBuildLocator.RegisterInstance(chosen);
    }
}

internal record CallRecord(
    string Caller,
    string Callee,
    string CallerAssembly,
    string CalleeAssembly,
    bool CalleeInSource,
    bool IsExtension,
    bool IsCrossAssembly);

internal record SymbolRecord(string Key, string Assembly, bool Defined);
