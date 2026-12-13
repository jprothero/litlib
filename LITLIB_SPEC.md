# `LITLIB_SPEC.md` — Concise Reference & Module Contracts

> **Single source of truth for agents.** Read this spec instead of opening raw `src/litlib/*.py` files in top-level dialogs; only open a specific `src/litlib/<mod>.py` file *inside* an unfolded `$` frame when editing that module.
> **Sync policy:** Whenever a change modifies `$` syntax, CLI flags, `&litlib_*` tools, on-disk schemas, or module I/O contracts, update `LITLIB_SPEC.md` (and `CRAFT.ipynb` in `src/litlib/cli.py` if user-facing) in the same pass. `tests/test_litlib.py::test_craft_and_spec_stay_in_sync` guards CLI/tool/module drift automatically. **Near-term MVP2 goal:** auto-generate & verify this spec directly from `notebooks/litlib/` via `litlib docs`.

---

## 1. Language & Runtime Contract

### `$` Syntax (rewritten token-safely outside strings and `#` comments)
- **Call:** `res = $name(args...)` or `res = $pkg.sub.fn(args...)` (root-absolute) or `res = $.fn(args...)` / `$.sub.fn(args...)` / `$..fn(args...)` (explicitly relative to current folder) → runs compiled callable. If missing or if the body raises a runtime error, unfolds inline right below the caller in a **strictly isolated Python scope** (parent globals hidden, live argument values bound). Call-boundary argument/type mismatches raise `TypeError` *without* unfolding.
- **Edit:** `$!name(args...)` / `$!.name(args...)` → unfolds an existing sub-notebook inline with its full literate history to edit code or update its signature/types.
- **Search:** `$"query"` (all public notebooks), `$prefix."query"` (subtree from root), or `$."query"` / `$.sub."query"` / `$.."query"` (relative to current folder) → renders click-to-copy search cards (`$name(args...)`, annotations stripped).
- **Autocomplete:** Typing `$`, `$pkg.`, `$.`, or `$..` + `Ctrl+Space`/`Tab` completes public folders (`pkg.`) and notebooks (`fn`).

### Folder-as-Namespace & Resolution Rules
- Public sub-notebooks live under `<notebooks_dir>/` (default `notebooks/`), where path == dotted `$` name (`notebooks/stats/zscore.ipynb` ↔ `$stats.zscore`).
- **Root-absolute (`$foo(...)`, `$pkg.foo(...)`):** *always* resolves from `notebooks/` root regardless of where the calling dialog lives (copy-pasting a cell between notebooks never changes what it calls).
- **Explicit relative (`$.foo(...)`, `$.sub.foo(...)`, `$..foo(...)`):** resolves relative to the active notebook's folder inside `notebooks/` (current unfolded frame if inside one, else current dialog; falls back to `notebooks/` root if outside `notebooks/`). At compile time (`COMPILER_VERSION = 4`), relative calls inside a sub-notebook bind to that notebook's own folder (like Python's `__package__`).
- **Private prefix `_`:** any file or folder starting with `_` or `.` (e.g. `_archive/`, `_dev.ipynb`, `_index.ipynb`, `_scratch/`) is excluded from bare `$"..."` search, bare `$` autocomplete, and future `litlib export`. Explicitly prefixing a `_`-folder (`$_litlib."query"`, `$_archive."scale"`, or `$_litlib.<Tab>`) opts into searching/completing non-`_` notebooks inside that folder on demand.

### Pure-`$` Philosophy (Functions AND Classes)
- Everything reusable lives as a normal `$` sub-notebook — both **functions** (`$pkg.fn(x)`) and **classes/dataclasses** (`MyClass = $pkg.MyClass()` ending in `%return MyClass`). Never invent separate non-`$` "hybrid" notebooks or hand-write `.ipynb` files via `write_notebook(...)`.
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
| `.litlib_index/index.json` | Incremental search cache (`INDEX_SCHEMA_VERSION = 4`): mtime/hash-keyed `IndexedEntry` records (`call_name`, `rel_path`, `signature`, `return_type`, `summary`, `code_preview`, `tokens`). |

---

## 3. CLI & SolveIt `&litlib_*` AI Tools

### CLI (`litlib <cmd>`)
- `litlib init [dir] [--dir DIR] [--notebooks-dir DIR] [--no-autoreload] [--force-craft] [--remove-craft] [--reset-config] [--verbose]` — initialize/refresh `notebooks/`, `.litlib.toml`, managed `CRAFT.ipynb`, `.gitignore`, and search index.
- `litlib search "<query>" [--prefix P] [--top-k 6] [--dir .]` — hybrid BM25 + subtoken MaxSim search.
- `litlib index [--force] [--dir .]` — rebuild/refresh `.litlib_index/index.json`.
- `litlib clean [paths...] [--dir .]` — `nbdev_clean`-style clean preserving SolveIt & `litlib` metadata.
- `litlib archive <patterns...> [--restore] [-n|--dry-run] [--force] [--dir .]` — archive to `notebooks/_archive/` (blocked if live callers exist unless `--force`) or restore.
- `litlib mv <src> <dst> [-n|--dry-run] [--force] [--dir .]` — move/rename notebook or folder, token-safely rewrite `$` callers + `$prefix."query"` searches, prune stale compiled cache, and refresh index.

### In-Kernel SolveIt AI Tools (injected into `ip.user_ns` by `%load_ext litlib`)
- `&litlib_search(query, prefix="", top_k=6) -> str` — Markdown search results with runnable call snippets.
- `&litlib_read(name) -> str` — formatted Markdown view of a sub-notebook (notes, signature, exported & scratch code).
- `&litlib_extract(name, msg_ids, inputs="", return_expr="", return_type="", assign="", call_args="", note="", replace=True, overwrite=False) -> str` — atomically extract existing dialog cells into a compiled `$name(...)` notebook and replace with a `$` call.
- `&litlib_mv(src, dst, dry_run=False, force=False) -> str` — move/rename on disk + rewrite live dialog cells via `dialoghelper` (skipping disk write for the open live dialog) + refresh index.

---

## 4. Internal Module Contracts (`src/litlib/`, leaf → root)

| Module | Deps | Core Exports & Invariants |
|---|---|---|
| `config.py` | *(none)* | `PACKAGE_VERSION`, `CONFIG_FILENAME`, `LitlibConfig`, `detect_workspace_root`, `load_config`, `save_config`. Root priority: explicit arg > nearest ancestor of dialog/CWD with `.litlib.toml` > CWD. |
| `transform.py` | *(none)* | `ParamSpec`, `ParsedInputs`, `ParsedReturn`, `parse_inputs_spec`, `parse_inputs_cell`, `parse_return_line`, `format_call_snippet`, `transform_source`, `ipython_input_transformer`. Single-pass scanner using `_skip_string` & `#`-comment skipping; strips call-site arg/return type annotations into `_arg_types`/`_kw_types`/`_return_type`; top-level IPython calls become `await __litlib__.acall/aemit/arevert/asearch(...)`. |
| `resolver.py` | `transform` | `CompiledNotebook`, `normalize_call_name`, `resolve_notebook_path`, `resolve_relative_prefix`, `iter_notebooks`, `iter_prefix_notebooks`, `messages_to_notebook`, `clean_notebook`, `clean_notebook_file`, `notebook_to_messages`, `read_notebook`, `write_notebook`, `extract_notebook_signature`, `compile_notebook`, `load_compiled_entry`, `archive_notebooks`, `restore_notebooks`, `rewrite_call_refs`, `move_notebooks`. **Invariants:** token-safe `$` / `$.` & `$prefix."q"` scanning/rewriting (folder moves preserve still-valid `$.` sibling calls); syntax-check before caching; `sys.modules` hash-caching with old-version eviction; preserve unknown metadata keys. |
| `index.py` | `resolver`, `transform` | `IndexedEntry`, `SearchHit`, `SearchResults`, `NotebookIndex`, `read_subnotebook_markdown`. Zero-dependency BM25 + camelCase/snake_case subtoken + char-trigram MaxSim scoring; `SearchResults.to_markdown()` / `_repr_html_()` with click-to-copy snippets. |
| `cli.py` | `config`, `resolver`, `index` | `build_craft_notebook`, `merge_craft_notebook`, `sync_craft_on_load`, `ensure_gitignore`, `init_workspace`, `build_parser`, `main`. Auto-syncs unedited managed `CRAFT.ipynb` cells on package version bump without touching user edits. |
| `runtime.py` | all above | `DialogHelperBridge`, `ActiveFrame`, `LitlibRuntime`. Strict scope push/pop (`_push_strict_ns`/`_pop_strict_ns`), baseline namespace snapshot, runtime type validation (including `Union`/`\|`, `list[T]`, `dict[K, V]`, fixed & variadic `tuple[...]`, `Literal`, `Any`, `Callable`, `Optional`), inline unfold/replay with Jupyter JSON output array encoding, IPython `$` completer, `aextract`, `amove`, post-run UI queue & crash checkpointing. |
| `__init__.py` | `runtime`, `cli`, `index`, `transform`, `config` | `load_ipython_extension`, `unload_ipython_extension`. Dependency-ordered submodule reload on `%reload_ext`, registers transformer, `%return`/`%revert` magics, post-run/pause hooks, completer, `&litlib_*` tools, and `CRAFT.ipynb` version sync. |

---

## 5. Agent Context & Workflow Rules
1. **Start from this spec:** Don't bulk-read `src/litlib/*.py` in `_dev.ipynb`; open only the target module file inside an unfolded `$` frame when implementing/editing it.
2. **Ephemeral `$`-frame prompting:** Place helper-specific prompts *inside* `#### ↳` … `#### ↰ end` so they see `_dev.ipynb`'s context while building and fold cleanly out of `_dev.ipynb` on `%return`.
3. **Keep synced:** Any contract change updates `LITLIB_SPEC.md` (and `CRAFT.ipynb` if user-facing) + `pytest -q` must pass.
