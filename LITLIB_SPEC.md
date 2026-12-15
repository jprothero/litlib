# `LITLIB_SPEC.md` — Concise Reference & Module Contracts

> **Single source of truth for agents.** `litlib` is self-hosted under `notebooks/litlib/` and exported cleanly into `src/litlib/` via `litlib export litlib --out .` (never edit auto-exported `src/litlib/**/*.py` by hand). Read this spec instead of bulk-opening notebooks in top-level dialogs; only read/edit a specific notebook inside an unfolded `$` frame.
> **Sync policy:** After editing any notebook under `notebooks/litlib/`, run `litlib export litlib --out .` and `litlib docs litlib --spec LITLIB_SPEC.md` (plus update `notebooks/litlib/cli/craft.ipynb` if user-facing). `tests/test_litlib.py` enforces `src/litlib/` freshness, Stage-1 == Stage-2 fixed-point identity, and `CRAFT.ipynb` + `LITLIB_SPEC.md` drift checks automatically.

---

## 1. Language & Runtime Contract

### `$` Syntax (rewritten token-safely outside strings and `#` comments)
- **Call:** `res = $name(args...)` or `res = $pkg.sub.fn(args...)` (root-absolute) or `res = $.fn(args...)` / `$.sub.fn(args...)` / `$..fn(args...)` (explicitly relative to current folder) → runs compiled callable. If missing or if the body raises a runtime error, unfolds inline right below the caller in a **strictly isolated Python scope** (parent globals hidden, live argument values bound). Call-boundary argument/type mismatches raise `TypeError` *without* unfolding.
- **Edit:** `$!name(args...)` / `$!.name(args...)` → unfolds an existing sub-notebook inline with its full literate history to edit code or update its signature/types.
- **Search:** `$"query"` (all public notebooks), `$prefix."query"` (subtree from root), `$."query"` / `$.sub."query"` / `$.."query"` (relative to current folder), or `$_prefix."query"` (opt-in `_`-folder search, e.g. `$_litlib."export"`).
- **Ephemeral AI scratchpad:** `$?"prompt"` / `$?(expr)` unfolds a native SolveIt Prompt cell inline in a scratch frame (shallow-copying parent RAM so temp vars never leak) and caches the human-approved `%return` result by `(context_hash, prompt)` in `.litlib_cache/ai_scratch/` (bare `%return` returns the AI's Markdown reply as the `$?` cell output; `%return <expr>` returns a Python value; cells marked Export (`exported=1` / `#| export`) inside a `$?` frame are promoted into the main dialog on `%return`; `%revert` cancels). `$?!"prompt"` (canonical; `$!?"prompt"` also accepted) reopens the saved scratchpad inline *without* auto-running the prompt so you can inspect, iterate, re-run manually, or `%revert` (symmetric with `$!`).
- **Autocomplete:** Typing `$`, `$pkg.`, `$.`, `$..`, or `$_litlib.` + `Ctrl+Space`/`Tab` completes public folders (`pkg.`), notebooks (`fn`), and built-in `$_litlib.*` commands.

### Folder-as-Namespace & Resolution Rules
- Public sub-notebooks live under `<notebooks_dir>/` (default `notebooks/`), where path == dotted `$` name (`notebooks/stats/zscore.ipynb` ↔ `$stats.zscore`).
- **Root-absolute (`$foo(...)`, `$pkg.foo(...)`):** *always* resolves from `notebooks/` root regardless of where the calling dialog lives (copy-pasting a cell between notebooks never changes what it calls).
- **Explicit relative (`$.foo(...)`, `$.sub.foo(...)`, `$..foo(...)`):** resolves relative to the active notebook's folder inside `notebooks/` (current unfolded frame if inside one, else current dialog; falls back to `notebooks/` root if outside `notebooks/`). At compile time (`COMPILER_VERSION = 4`), relative calls inside a sub-notebook bind to that notebook's own folder (like Python's `__package__`).
- **Private prefix `_`:** any file or folder starting with `_` or `.` (e.g. `_archive/`, `_dev.ipynb`, `_index.ipynb`, `_scratch/`) is excluded from bare `$"..."` search, bare `$` autocomplete, and future `litlib export`. Explicitly prefixing a `_`-folder (`$_litlib."query"`, `$_archive."scale"`, or `$_litlib.<Tab>`) opts into searching/completing non-`_` notebooks inside that folder on demand.

### Pure-`$` Philosophy (Functions, Classes & Named `SimpleNamespace` Bundles)
- Everything reusable lives as a normal `$` sub-notebook — **functions** (`$pkg.fn(x)`), **classes/dataclasses** (`MyClass = $pkg.MyClass()` ending in `%return MyClass`), and **multi-symbol module bundles** (`%return SimpleNamespace(a=a, b=b)` consumed by name via `a = $.mod().a`, `_m = $.mod(); a = _m.a`, or `m = $.mod(); m.fn(...)` — zero brittle positional tuple indices). Never invent separate non-`$` "hybrid" notebooks or hand-write `.ipynb` files via `write_notebook(...)`.
- **Hoisting & identity (`COMPILER_VERSION = 4`):** `compile_notebook` hoists top-level `import`, `class`, and `def` statements (that don't close over input params or local vars) to module scope and caches loaded modules in `sys.modules` by `(call_name, source_hash)`. Thus `$pkg.MyClass() is $pkg.MyClass()` is always `True`, `isinstance`/type hints work cleanly, and methods can call `$` helpers via module-level `__litlib__`.

### Inputs, Inline Types, `%return`, `%revert`, `#| export`, `%litlib_config`
- **Argument inference on new/`$!` calls:** positional args must be named variables/attributes (not bare literals); keyword args with scalar literals (`factor=2.0`) infer default values, while non-literal kwargs (`factor=f`) stay required.
- **Optional types:** inline at call site (`$scale(xs: list[float], factor: float = 2.0) -> list[float]`) or inside an unfolded frame (`# inputs: ...` and `%return <expr> -> ReturnType`). Typed inputs always persist a visible `# inputs: ...` comment cell on first save (matching `-> ReturnType` on `%return`) so saved `.ipynb` files are self-describing on disk.
  - Calling `$` with annotations **asserts** they match the saved helper (and validates runtime values).
  - Calling `$!` with annotations **updates** the helper's signature/types (surfacing `# inputs:` automatically if typed).
- **Finishing a frame:** edit the existing `%return` cell in place (never add a second `%return` cell) and run `%return [--collapse|--delete] <expr> [-> ReturnType]`. Call-site `-> ReturnType` is inherited automatically. Validation runs *before* saving or closing the frame; on success, saves a git-clean `.ipynb`, compiles, indexes, restores parent RAM, replays the caller cell (encoding stdout/result as valid Jupyter JSON outputs), and removes (`delete`, default) or collapses (`collapse`) the frame cells. Cancel anytime with `%revert`.
- **Selective export:** if *any* code cell has `#| export` (or SolveIt `exported=1`), only exported cells (+ inputs & `%return`) compile into the callable; unexported scratch/test cells stay colocated in the `.ipynb`.
- **Live config:** `%litlib_config key=val ... [save=true]` tunes `notebooks_dir`, `inputs_style`, `on_return`, `autoreload` live (and persists to `.litlib.toml` with `save=true`).

---

## 2. On-Disk Schemas & Paths

| Path | Role & Key Schema |
|---|---|
| `.litlib.toml` | Workspace root marker & config (`notebooks_dir`, `inputs_style="meta"`, `autoreload=true`). |
| `CRAFT.ipynb` | Managed SolveIt bootstrap (added to `.gitignore` by `litlib init`; already-tracked team copies stay tracked): 2 cells stamped with `metadata.litlib = {managed: true, role: "setup"\|"guide", version, sha256}`. Hand-edited managed cells (hash mismatch) and user cells are always preserved unless `--force-craft`. |
| `notebooks/**/*.ipynb` | Git-clean nbformat v4: deterministic IDs (`c000`, `c001`, …), code `outputs=[]`, `execution_count=null`, volatile Jupyter meta stripped; preserves `metadata.litlib = {version: 1, inputs: "..."}` and sparse `metadata.solveit` (`msg_type`, bool flags `exported`/`skipped`/`pinned`/`*_collapsed`, prompt `output`). Uses a **blocklist** so unknown SolveIt metadata keys are never dropped. |
| `notebooks/_archive/` | Archived notebooks; collisions get `_YYYYMMDD_HHMMSS[_N]` postfix so prior archives are never overwritten. |
| `.litlib_cache/compiled/<rel>.py` | Auto-compiled modules (`# litlib-source-hash: v4:<sha256[:16]>`, hoisted imports/defs/classes, `def _litlib_entry(<params>, *, __litlib__=None):`). Syntax-checked via `compile(...)` *before* writing to disk. |
| `.litlib_cache/ai_scratch/<key>.ipynb` | Bounded (64-entry) content-addressed cache for approved `$?"..."` scratchpads keyed on `sha256(context_hash + prompt)` — stores only `context_hash` (never copies parent context). |
| `.litlib_index/index.json` | Incremental search cache (`INDEX_SCHEMA_VERSION = 4`): mtime/hash-keyed `IndexedEntry` records (`call_name`, `rel_path`, `signature`, `return_type`, `summary`, `code_preview`, `tokens`). |

---

## 3. CLI, Built-In `$_litlib.*` Namespace & SolveIt `&litlib_*` Aliases

### Built-In `$_litlib.*` Commands (unified `$` interface for human & AI; disk `notebooks/_litlib/<cmd>.ipynb` overrides)
- `$_litlib.search(query, prefix="", top_k=6)` · `$_litlib.read(name)` · `$_litlib.extract(name, msg_ids, ...)` · `$_litlib.mv(src, dst, dry_run=False, force=False)` · `$_litlib.archive(patterns, restore=False, dry_run=False, force=False)` · `$_litlib.clean(paths=None)` · `$_litlib.export(namespace, out_dir, force=False, dry_run=False)` · `$_litlib.docs(namespace="*", out_dir=None, spec_out=None, check=False, item=None, build=False)` *(native SolveIt Markdown preview when `out_dir` and `spec_out` omitted)* · `$_litlib.publish(namespace, out_dir, ...)`

### CLI (`litlib <cmd>`)
- `litlib init [dir] [--dir DIR] [--notebooks-dir DIR] [--no-autoreload] [--force-craft] [--remove-craft] [--reset-config] [--verbose]` — initialize/refresh `notebooks/`, `.litlib.toml`, managed `CRAFT.ipynb`, `.gitignore`, and search index.
- `litlib search "<query>" [--prefix P] [--top-k 6] [--dir .]` — hybrid BM25 + subtoken MaxSim search.
- `litlib index [--force] [--dir .]` — rebuild/refresh `.litlib_index/index.json`.
- `litlib clean [paths...] [--dir .]` — `nbdev_clean`-style clean preserving SolveIt & `litlib` metadata.
- `litlib archive <patterns...> [--restore] [-n|--dry-run] [--force] [--dir .]` — archive to `notebooks/_archive/` (blocked if live callers exist unless `--force`) or restore.
- `litlib mv <src> <dst> [-n|--dry-run] [--force] [--dir .]` — move/rename notebook or folder, token-safely rewrite `$` callers + `$prefix."query"` searches, prune stale compiled cache, and refresh index.
- `litlib export <namespace> --out <dir> [--force] [-n|--dry-run] [--no-pyproject] [--dir .]` — pure-`$` standalone package export (functions + hoisted classes, zero `litlib` runtime dependency, safe `# Auto-exported by litlib` overwrite guard).
- `litlib docs [namespace] [--out <dir>] [--spec <file.md>] [--check] [--build] [--preview] [--dir .]` — generate plug-and-play `fastship` (`ship.fast.ai`) Markdown docs (`ship.toml`, `index.md`, folder-mirrored `.md` pages, `llms.txt`, optional `--build` via `fastship.site.Site` / `--preview` via `ship-preview` with `pip install "litlib[docs]"`) and/or auto-synced agent Markdown spec (`--check` CI drift gate). `namespace` defaults to `*` (all public notebooks under `notebooks/`).
- `litlib publish <namespace> --out <dir> [--no-docs] [--pypi] [--test] [--create-repo REPO] [--private] [--force] [-n|--dry-run] [--dir .]` — export + docs + optional pytest gate + CI/PyPI OIDC/Pages workflows + optional `gh repo create`.

### In-Kernel SolveIt AI Tool Aliases (injected into `ip.user_ns` by `%load_ext litlib`)
- `&litlib_search`, `&litlib_read`, `&litlib_extract`, `&litlib_mv` — thin aliases over the same runtime methods as `$_litlib.*`.

---

## 4. Internal Subpackage Contracts (`notebooks/litlib/` → auto-exported `src/litlib/`, leaf → root)

| Subpackage | Deps | Core Exports & Invariants |
|---|---|---|
| `config/` | *(none)* | `PACKAGE_VERSION`, `CONFIG_FILENAME`, `LitlibConfig`, `detect_workspace_root`, `load_config`, `save_config`. Root priority: explicit arg > nearest ancestor of dialog/CWD with `.litlib.toml` > CWD. |
| `transform/` | *(none)* | `ParamSpec`, `ParsedInputs`, `ParsedReturn`, `parse_inputs_spec`, `parse_inputs_cell`, `parse_return_line`, `format_call_snippet`, `transform_source`, `ipython_input_transformer`. Single-pass scanner using `_skip_string` & `#`-comment skipping; strips call-site arg/return type annotations into `_arg_types`/`_kw_types`/`_return_type`; top-level IPython calls become `await __litlib__.acall/aemit/arevert/asearch/aprompt(...)`. |
| `resolver/` | `transform` | `CompiledNotebook`, `normalize_call_name`, `resolve_notebook_path`, `resolve_relative_prefix`, `iter_notebooks`, `iter_prefix_notebooks`, `messages_to_notebook`, `clean_notebook`, `clean_notebook_file`, `notebook_to_messages`, `read_notebook`, `write_notebook`, `extract_notebook_signature`, `compile_notebook`, `load_compiled_entry`, `archive_notebooks`, `restore_notebooks`, `rewrite_call_refs`, `move_notebooks`. **Invariants:** token-safe `$` / `$.` & `$prefix."q"` scanning/rewriting (folder moves preserve still-valid `$.` sibling calls); syntax-check before caching; `sys.modules` hash-caching with old-version eviction; preserve unknown metadata keys. |
| `index/` | `resolver`, `transform` | `IndexedEntry`, `SearchHit`, `SearchResults`, `NotebookIndex`, `read_subnotebook_markdown`. Zero-dependency BM25 + camelCase/snake_case subtoken + char-trigram MaxSim scoring; opt-in `$_prefix."q"` & `extra_entries` support for built-in `$_litlib.*`. |
| `exporter/` | `resolver`, `transform` | `AUTO_EXPORT_MARKER`, `export_namespace`. Pure-`$` standalone codegen (functions, 0-arg hoisted class/symbol modules, `SimpleNamespace` named bundles, PEP 328 relative imports, syntax-checked before write, safe overwrite guard, idempotent unchanged-file skip, stale-file pruning, minimal `pyproject.toml` scaffolding). |
| `docs/` | `resolver`, `transform` | `SPEC_START_MARKER`, `SPEC_END_MARKER`, `DocEntry`, `DocsPreview`, `collect_namespace_docs`, `render_namespace_spec`, `sync_spec_file`, `build_docs`, `preview_docs`. Plug-and-play `fastship` (`ship.fast.ai`) Markdown tree (`ship.toml`, `index.md`, `llms.txt`, YAML frontmatter, relative links, optional `fastship.site.Site` HTML build), auto-synced specs (`--check`), wildcard `*` default, and native-Markdown SolveIt preview. |
| `publisher/` | `exporter`, `docs` | `publish_namespace`. Orchestrates export + docs + optional `pytest` gate + CI/PyPI OIDC/Pages workflow scaffolding + optional `gh repo create`. |
| `cli/` | `config`, `resolver`, `index`, `exporter`, `docs`, `publisher` | `build_craft_notebook`, `merge_craft_notebook`, `sync_craft_on_load`, `ensure_gitignore`, `init_workspace`, `build_parser`, `main`. Auto-syncs unedited managed `CRAFT.ipynb` cells on package version bump without touching user edits. |
| `runtime/` | all above | `DialogHelperBridge`, `ActiveFrame`, `LitlibRuntime` (composed from `bridge`, `typing_mixin`, `ai_scratch_mixin`, `builtins_mixin`, `frames_mixin`). Strict scope push/pop, built-in `$_litlib.*` dispatcher, `$?"..."`/`$?!"..."` ephemeral AI scratchpad + `(context_hash, prompt)` cache & exported-cell RAM carry-forward, runtime type validation, inline unfold/replay, IPython `$`/`$.`/`$_litlib.` completer, `aextract`, `amove`, post-run UI queue & crash checkpointing. |
| `__init__.py` | `runtime`, `cli`, `index`, `transform`, `config` | `load_ipython_extension`, `unload_ipython_extension`. Dependency-ordered leaf+subpackage reload on `%reload_ext`, registers transformer, `%return`/`%revert` magics, post-run/pause hooks, completer, `&litlib_*` tools, and `CRAFT.ipynb` version sync. |

---

## 5. Self-Hosted Notebook Graph *(Auto-Synced via `litlib docs litlib --spec LITLIB_SPEC.md`)*

<!-- litlib:auto-spec:start -->
## `litlib` API Reference *(auto-generated from `notebooks/litlib/`)*

> litlib

| Callable | Kind | Calls | Summary |
|---|---|---|---|
| `$litlib.cli.commands()` | function | `$litlib.cli.craft`, `$litlib.config.workspace`, `$litlib.docs.html_site`, `$litlib.docs.spec`, `$litlib.exporter.export_namespace`, `$litlib.index.NotebookIndex`, `$litlib.publisher.publish_namespace`, `$litlib.resolver.archive`, `$litlib.resolver.codec`, `$litlib.resolver.move`, `$litlib.resolver.paths` | CLI argument parser (`build_parser`) and entrypoint (`main`) for all `litlib` subcommands. |
| `$litlib.cli.craft()` | function | `$litlib.config.LitlibConfig`, `$litlib.config.constants`, `$litlib.config.workspace`, `$litlib.index.NotebookIndex`, `$litlib.resolver.codec` | Workspace initialization (`init_workspace`), managed `CRAFT.ipynb` merge/version sync, and `.gitignore` management. |
| `$litlib.config.constants()` | function | *(leaf)* | Core configuration constants and literal type aliases (`PACKAGE_VERSION`, `CONFIG_FILENAME`). |
| `$litlib.config.LitlibConfig()` | class | `$litlib.config.constants` | Dataclass for `.litlib.toml` workspace settings and live `%litlib_config` tuning. |
| `$litlib.config.workspace()` | function | `$litlib.config.LitlibConfig`, `$litlib.config.constants` | Detect workspace root and load/save `.litlib.toml` configuration. |
| `$litlib.docs.html_site()` | class | `$litlib.docs.spec`, `$litlib.resolver.codec`, `$litlib.resolver.paths` | Emit plug-and-play `fastship` (`ship.fast.ai`) Markdown docs + `ship.toml` + `llms.txt` (`build_docs`) and SolveIt Markdown preview (`preview_docs`). |
| `$litlib.docs.spec()` | class | `$litlib.resolver.codec`, `$litlib.resolver.paths`, `$litlib.transform.parsers`, `$litlib.transform.rewriter` | Collect namespace doc metadata (`DocEntry`) and render/drift-check auto-synced agent Markdown specs (`sync_spec_file`). |
| `$litlib.exporter.codegen()` | class | `$litlib.resolver.codec`, `$litlib.resolver.compiler`, `$litlib.resolver.paths`, `$litlib.transform.parsers`, `$litlib.transform.rewriter`, `$litlib.transform.types` | Pure-`$` standalone codegen helpers: `$`→Python rewriter, `SimpleNamespace` & tuple bundle unpacking, and PEP 328 relative imports. |
| `$litlib.exporter.export_namespace()` | function | `$litlib.exporter.codegen`, `$litlib.resolver.codec`, `$litlib.resolver.compiler`, `$litlib.resolver.paths`, `$litlib.transform.rewriter` | Export `notebooks/<namespace>/**/*.ipynb` into a standalone zero-`litlib` Python package with safe overwrite guards. |
| `$litlib.index.NotebookIndex()` | class | `$litlib.index.scoring`, `$litlib.resolver.codec`, `$litlib.resolver.paths` | Incremental BM25 + subtoken MaxSim index over `notebooks/**/*.ipynb` with opt-in `$_prefix."query"` search. |
| `$litlib.index.reader()` | function | `$litlib.resolver.codec`, `$litlib.resolver.paths` | Render any sub-notebook cleanly as Markdown (notes, signature, exported & scratch code) via `read_subnotebook_markdown`. |
| `$litlib.index.scoring()` | class | `$litlib.transform.parsers` | Zero-dependency subtokenization, char-trigram MaxSim scoring, and `IndexedEntry` / `SearchHit` / `SearchResults` cards. |
| `$litlib.publisher.publish_namespace()` | function | `$litlib.docs.html_site`, `$litlib.exporter.export_namespace` | Orchestrate `export_namespace` + `build_docs` + optional `pytest` gate + CI/PyPI OIDC/Pages workflows + `gh repo create`. |
| `$litlib.resolver.archive()` | function | `$litlib.resolver.codec`, `$litlib.resolver.paths` | Archive & restore sub-notebooks into `notebooks/_archive/` with live-caller protection and timestamped collision postfixes. |
| `$litlib.resolver.codec()` | function | `$litlib.resolver.paths`, `$litlib.transform.parsers`, `$litlib.transform.types` | Git-clean SolveIt `.ipynb` codec (`messages_to_notebook`, `clean_notebook`, `notebook_to_messages`, `extract_notebook_signature`). |
| `$litlib.resolver.compiler()` | function | `$litlib.resolver.codec`, `$litlib.resolver.paths`, `$litlib.transform.parsers`, `$litlib.transform.rewriter` | Hoisting nbdev-style compiler (`compile_notebook`) and content-hash `sys.modules` loader (`load_compiled_entry`). |
| `$litlib.resolver.move()` | function | `$litlib.resolver.codec`, `$litlib.resolver.paths`, `$litlib.transform.types` | Token-safe notebook/folder move & rename (`move_notebooks`, `rewrite_call_refs`), preserving valid relative `$.` sibling calls. |
| `$litlib.resolver.paths()` | class | `$litlib.transform.types` | Folder-as-namespace path resolution (`$`, `$.`, `$..`), public/prefix notebook walking, and token-safe `$` call extraction. |
| `$litlib.runtime.ai_scratch_mixin()` | class | `$litlib.resolver.codec`, `$litlib.runtime.bridge`, `$litlib.transform.parsers`, `$litlib.transform.rewriter` | Ephemeral `$?"..."` / `$?!"..."` AI scratchpad, promoted-cell binding extraction, and `(context_hash, prompt)` caching mixin. |
| `$litlib.runtime.bridge()` | class | `$litlib.transform.rewriter` | SolveIt `DialogHelperBridge`, `ActiveFrame`, `_LitlibCard`, `_LitlibAnswer`, and async/AST frame helpers. |
| `$litlib.runtime.builtins_mixin()` | class | `$litlib.docs.html_site`, `$litlib.docs.spec`, `$litlib.exporter.export_namespace`, `$litlib.index.scoring`, `$litlib.publisher.publish_namespace`, `$litlib.resolver.archive`, `$litlib.resolver.codec`, `$litlib.resolver.compiler`, `$litlib.resolver.move`, `$litlib.resolver.paths`, `$litlib.runtime.bridge`, `$litlib.transform.parsers` | Built-in `$_litlib.*` command dispatcher, IPython `$`/`$.`/`$_litlib.` completer, and `aextract`/`amove` refactoring mixin. |
| `$litlib.runtime.frames_mixin()` | class | `$litlib.resolver.codec`, `$litlib.resolver.compiler`, `$litlib.resolver.paths`, `$litlib.runtime.bridge`, `$litlib.transform.parsers`, `$litlib.transform.rewriter`, `$litlib.transform.types` | Inline frame lifecycle mixin (`_FramesMixin`): strict namespace push/pop, inline unfold, `%return` (`aemit`), and `%revert` (`arevert`). |
| `$litlib.runtime.LitlibRuntime()` | class | `$litlib.config.LitlibConfig`, `$litlib.config.workspace`, `$litlib.index.NotebookIndex`, `$litlib.index.reader`, `$litlib.index.scoring`, `$litlib.resolver.codec`, `$litlib.resolver.compiler`, `$litlib.resolver.paths`, `$litlib.runtime.ai_scratch_mixin`, `$litlib.runtime.bridge`, `$litlib.runtime.builtins_mixin`, `$litlib.runtime.frames_mixin`, `$litlib.runtime.typing_mixin`, `$litlib.transform.parsers` | Core SolveIt inline sub-notebook runtime (`LitlibRuntime`) composing bridge, typing, AI scratchpad, frames, and `$_litlib.*` mixins. |
| `$litlib.runtime.typing_mixin()` | class | `$litlib.transform.parsers`, `$litlib.transform.types` | Runtime argument binding and type-checking mixin (`_TypingMixin`) for inline `$` / `$!` annotations and `%return -> T`. |
| `$litlib.transform.parsers()` | function | `$litlib.transform.types` | Parse `# inputs:` / `%inputs` / `%%inputs`, `%return`, and format runnable click-to-copy `$name(...)` call snippets. |
| `$litlib.transform.rewriter()` | function | `$litlib.transform.parsers`, `$litlib.transform.types` | Token-safe source rewriter (`transform_source` and `ipython_input_transformer`) for `$`, `$.`, `$!`, `$?`, `$?!`, and `%return`/`%revert`. |
| `$litlib.transform.types()` | class | *(leaf)* | Signature/return dataclasses (`ParamSpec`, `ParsedInputs`, `ParsedReturn`), regex patterns, and token-safe string/paren scanners. |

### Class Methods
- **`$litlib.config.LitlibConfig`:** `validate(self) -> LitlibConfig`, `to_toml(self) -> str`, `as_dict(self) -> dict[str, Any]`
- **`$litlib.exporter.codegen`:** `primary_symbol(self) -> str`
- **`$litlib.index.NotebookIndex`:** `index_notebook(self, nb_path: Path, *, force: bool=False) -> IndexedEntry`, `refresh(self, *, force: bool=False) -> int`, `search(self, query: str, *, prefix: str='', top_k: int=6, refresh: bool=True, link_fn: Callable[[str], str | None] | None=None, extra_entries: list[IndexedEntry] | None=None) -> SearchResults`
- **`$litlib.index.scoring`:** `to_dict(self) -> dict[str, Any]`, `from_dict(cls, data: dict[str, Any]) -> IndexedEntry`
- **`$litlib.runtime.ai_scratch_mixin`:** `prompt(self, text: str, *, _force: bool=False, _assign: str | None=None) -> Any`, `aprompt(self, text: str, *, _force: bool=False, _assign: str | None=None) -> Any`
- **`$litlib.runtime.builtins_mixin`:** `complete_dollar(self, text_until_cursor: str) -> tuple[str, list[tuple[str, str]]] | None`, `register_completer(self) -> None`, `unregister_completer(self) -> None`, `aextract(self, name: str, msg_ids: list[str] | str, *, inputs: str='', return_expr: str='', return_type: str='', assign: str='', call_args: str='', note: str='', replace: bool=True, overwrite: bool=False) -> str`, `amove(self, src: str, dst: str, *, dry_run: bool=False, force: bool=False) -> str`
- **`$litlib.runtime.frames_mixin`:** `aemit(self, value: Any, *, on_return: str | None=None, return_type: str | None=None, _return_msgid: str | None=None, _implicit_none: bool=False) -> Any`, `emit(self, value: Any, *, on_return: str | None=None, return_type: str | None=None, _implicit_none: bool=False) -> Any`, `arevert(self) -> _LitlibCard`, `revert(self) -> _LitlibCard`, `aarg(self, spec: str) -> _LitlibCard`, `arg(self, spec: str) -> _LitlibCard`
- **`$litlib.runtime.LitlibRuntime`:** `ensure_src_on_path(self, out_dir: Path | str | None=None) -> Path | None`, `register_pause_handler(self) -> None`, `snapshot_baseline_ns(self) -> None`, `register_post_run_hook(self) -> None`, `aflush_post_run(self, delay: float=0) -> None`, `configure(self, *, save: bool=False, **kwargs: Any) -> dict[str, Any]`, `search(self, query: str, *, prefix: str='', top_k: int=6) -> SearchResults`, `asearch(self, query: str, *, prefix: str='', top_k: int=6) -> SearchResults`, `read(self, name: str) -> str`, `inputs(self, spec: str='') -> dict[str, Any]`, `call(self, name: str, *args: Any, _edit: bool=False, _assign: str | None=None, _arg_names: tuple[str, ...]=(), _kw_literals: tuple[str, ...]=(), _arg_types: tuple[str, ...]=(), _kw_types: dict[str, str] | None=None, _return_type: str | None=None, **kwargs: Any) -> Any`, `acall(self, name: str, *args: Any, _edit: bool=False, _assign: str | None=None, _arg_names: tuple[str, ...]=(), _kw_literals: tuple[str, ...]=(), _arg_types: tuple[str, ...]=(), _kw_types: dict[str, str] | None=None, _return_type: str | None=None, **kwargs: Any) -> Any`
- **`$litlib.transform.types`:** `format_param(self) -> str`
<!-- litlib:auto-spec:end -->

---

## 6. Agent Context & Workflow Rules
1. **Start from this spec:** Don't bulk-read `src/litlib/*.py` in `_dev.ipynb`; open only the target module file inside an unfolded `$` frame when implementing/editing it.
2. **Ephemeral `$`-frame prompting:** Place helper-specific prompts *inside* `#### ↳` … `#### ↰ end` so they see `_dev.ipynb`'s context while building and fold cleanly out of `_dev.ipynb` on `%return`.
3. **Keep synced:** Any contract change updates `LITLIB_SPEC.md` (and `CRAFT.ipynb` if user-facing) + `pytest -q` must pass.
