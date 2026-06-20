# Phase 1 — Gleam Compiler Exploration

## Session goal
Understand the Gleam compiler internals — specifically the compilation pipeline from source file to typed AST — using a combination of graphify (static analysis) and runtime profiling (flamegraph / samply).

---

## Environment setup

### Dependencies needed to run the compiler
```bash
brew install erlang elixir node deno bun
```
Gleam's test suite requires all five runtimes. Rust/Cargo is assumed already present.

### Building the compiler
```bash
cargo build --release
```
Binary at `target/release/gleam`.

A `[profile.release] debug = true` section was added to the root `Cargo.toml` so profilers can resolve function names from the binary.

---

## Graphify

### Status
Graph was built before this session. Lives at `graphify-out/graph.json` (13,143 nodes).

### Known gap
**`compiler-core/src/build/` submodules are not indexed.** Specifically missing:
- `compiler-core/src/build/package_compiler.rs` ← the most important file
- `compiler-core/src/build/project_compiler.rs`
- `compiler-core/src/build/package_loader.rs`

### .graphifyignore (added at session start)
Key exclusions:
- `**/*.snap` / `**/snapshots/` — 4,030 Rust insta snapshot files (10MB+ of test output)
- `Cargo.lock`, `**/docs-fonts/`, `**/*.min.js`, `**/*.min.css` — binary/minified assets
- `hexpm/test/*.tar` — binary archives
- `licences/`, `changelog/` — non-code

### What graphify CAN answer
Works well for:
- `compiler-core/src/analyse.rs` — `ModuleAnalyzer`, `ModuleAnalyzerConstructor`, `infer_module`, all the analyse sub-functions
- `compiler-core/src/type_/` — full type checker, environment, expression inference, hydrator
- `compiler-core/src/ast.rs` — `UntypedModule`, `TypedModule`, `UntypedDefinition`
- `compiler-core/src/parse.rs` — `parse_module`, `Parsed`, `ModuleExtra`

### Useful graphify commands used
```bash
graphify explain "src_analyse_moduleanalyzer"
graphify query "UntypedModule TypedModule parse infer AST untyped typed"
graphify path "src_analyse" "src_ast"
```

---

## The compilation pipeline (from source)

All sourced from `compiler-core/src/build/package_compiler.rs` (read directly since not in graph).

### Entry point: `PackageCompiler::compile` (line 120)

Three sequential phases:

#### Phase 1 — `PackageLoader::run()` (line 157)
Walks the filesystem, checks mtimes, decides per-module whether to use cache or recompile.

Returns `Loaded`:
```rust
pub(crate) struct Loaded {
    pub to_compile: Vec<UncompiledModule>,  // needs type-checking
    pub cached:     Vec<type_::ModuleInterface>, // load from disk as-is
}
```

`cached` modules go straight into `existing_modules` (the `im::HashMap` of known types). No further work.

#### Phase 2 — `analyse()` (line 198)
The free function `analyse()` at line 554 of `package_compiler.rs`.

Iterates `loaded.to_compile` in dependency order. For each `UncompiledModule`:
1. Checks if any dependency failed → skip to avoid cascading errors
2. Inserts the prelude into `module_types` (`im::HashMap<EcoString, ModuleInterface>`)
3. Constructs `ModuleAnalyzerConstructor` and calls `.infer_module(ast, line_numbers, path)`
4. On success, inserts the new `ModuleInterface` into `module_types` for downstream modules

#### Phase 3 — `perform_codegen()` (line ~240)
Takes typed AST output → generates Erlang (`.erl`) or JavaScript (`.mjs`).

### `UncompiledModule` (line 847)
```rust
pub(crate) struct UncompiledModule {
    pub ast:          UntypedModule,   // parsed, types are () placeholders
    pub code:         EcoString,       // original source (for error messages)
    pub path:         Utf8PathBuf,
    pub name:         EcoString,       // e.g. "language/prelude_test"
    pub dependencies: Vec<(EcoString, SrcSpan)>,
    pub origin:       Origin,          // Src vs Test
    pub mtime:        SystemTime,
    pub extra:        ModuleExtra,     // doc comments, compile flags
}
```

"Uncompiled" = **parsed but not type-checked**. The parser has already run; `UntypedModule` has a full AST where every expression's type is `()`. `infer_module` fills those in → `TypedModule`.

### `infer_module` call chain (from graphify)
```
ModuleAnalyzerConstructor::infer_module  (analyse.rs L163)
  └─ ModuleAnalyzer::infer_module        (analyse.rs L216)
       ├─ .analyse_import()
       ├─ .register_types_from_custom_type()
       ├─ .analyse_custom_type()
       ├─ .register_type_alias() / analyse_type_alias()
       ├─ .register_value_from_function()
       ├─ .infer_function()
       ├─ .infer_module_constant() / generalise_module_constant()
       ├─ generalise_function()
       └─ .check_for_type_leaks()
```

### The `im::HashMap` role
`module_types: im::HashMap<EcoString, ModuleInterface>` is the accumulator that passes type information from compiled modules to those that import them.

`im::HashMap` gives O(1) structural clone — when entering a new scope (e.g. a `case` branch), the entire scope map can be snapshotted and restored cheaply. Used pervasively in `type_/environment.rs`, `type_/hydrator.rs`, `type_/expression.rs`.

---

## Profiling

### Flamegraph (cargo flamegraph)
Installed: `flamegraph 0.6.13` at `~/.cargo/bin/flamegraph`.

**Problem discovered:** flamegraph on macOS uses DTrace/Instruments. Sibling frames in the SVG are sorted by **sample count descending**, NOT by execution time. Left-to-right ordering in the SVG does not mean "ran first → ran second". This caused initial confusion about whether `PackageLoader::run` or `analyse` ran first.

Command used:
```bash
cd test/language && rm -rf build && sudo flamegraph --freq 997 \
  --output ../../flamegraph.svg \
  -- ../../target/release/gleam build --target erlang
```
- 105 samples, 539 frames, 146KB SVG at `flamegraph.svg` (project root)
- `cargo-flamegraph.trace` written to `test/language/` (Instruments bundle)

Top hot functions from the run:
```
100  PackageCompiler::compile
 88  ProjectCompiler::compile_gleam_package
 34  Erlang::render          (codegen)
 25  package_compiler::analyse
 24  ModuleAnalyzer::infer_module
 15  PackageLoader::run
```

A converter script `scripts/stacks_to_callgraph.py` was written to parse the SVG and produce `graphify-out/callgraph_dynamic.json` (113 nodes, 68 edges).

### Samply (installing)
`cargo install samply` — in progress at session end.

Advantages over flamegraph:
- No `sudo` required on macOS
- Opens Firefox Profiler automatically in browser
- x-axis IS time — execution order is visually correct
- Call tree panel shows exact sample counts with temporal context

Command to run once installed:
```bash
cd /Users/alex/Repso/gleam/test/language && rm -rf build && samply record ../../target/release/gleam build --target erlang
```

---

## Files created/modified this session

| File | Change |
|------|--------|
| `.graphifyignore` | New — excludes snapshots, minified assets, lock files |
| `Cargo.toml` | Added `[profile.release] debug = true` |
| `scripts/stacks_to_callgraph.py` | New — SVG flamegraph → graphify-compatible call graph JSON |
| `graphify-out/flamegraph.svg` | Generated — 105-sample flamegraph (owned by root) |
| `graphify-out/callgraph_dynamic.json` | Generated — 113 nodes, 68 edges dynamic call graph |
| `personal/PHASE1.md` | This file |

---

## Open questions / next steps

1. **Rebuild graphify graph** with `--update` now that `.graphifyignore` is in place, so `build/package_compiler.rs`, `build/project_compiler.rs`, `build/package_loader.rs` get indexed
2. **Samply profile** — get a temporally accurate call trace, compare with flamegraph
3. **Go deeper into `infer_module`** — how does it walk statements, resolve names, unify types
4. **Understand `Erlang::render`** — second largest chunk in flamegraph (34 samples = codegen), what does it do with the typed AST
