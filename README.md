<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/jprothero/litlib/main/assets/logo-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/jprothero/litlib/main/assets/logo-light.png" />
    <img alt="litlib" src="https://raw.githubusercontent.com/jprothero/litlib/main/assets/logo-light.png" width="380" />
  </picture>
</p>

<p align="center">
  <strong>Build a live, composable library of notebooks inside <a href="https://solve.it.com">SolveIt</a>.</strong>
</p>

Call any notebook under `notebooks/` like a Python function (`$stats.zscore(xs)`). Unlike switching tabs or using `import_dlg`, calling a missing helper — or prefixing `$!` to edit — unfolds it **inline** right below your call in a strictly isolated Python scope with your live RAM objects already bound. Run `%return`, and `litlib` saves a git-clean `.ipynb`, compiles a fast callable, updates the search index, and folds cleanly back into your dialog.

No browser extensions, no custom server, and zero lock-in — every helper is just a standard `.ipynb` on disk built on top of SolveIt's own `dialoghelper`, `CRAFT.ipynb`, Export flags, and `%autoreload 2`.

<p align="center">
  <img alt="litlib inline creation, auto-unfold debugging, and namespace search in SolveIt" src="https://raw.githubusercontent.com/jprothero/litlib/main/assets/demo.gif" width="880" />
</p>

---

## The 30-Second Loop

You're working through a SolveIt dialog and want a reusable step:

```python
raw = [1, -2, 3, -4]
cleaned = $clean_pos(raw)
```

1. **Unfolds inline:** Because `notebooks/clean_pos.ipynb` doesn't exist yet, `litlib` opens a bounded inline block right below your call (`#### ↳ $clean_pos(raw)` … `#### ↰ end $clean_pos`) in a **strictly isolated Python scope** — `raw` is bound live (zero pickling), while parent globals are hidden so the helper stays self-contained.
2. **Build with SolveIt:** Write code, notes, plots, or SolveIt AI prompts inside the block.
3. **Return & reuse:** Run `%return out` (or `%return out -> list[int]`). `litlib` saves a git-clean `.ipynb` (stripping volatile code outputs while keeping notes and AI prompt replies), compiles it, indexes it, removes the inline scaffolding, and binds `cleaned` in your parent dialog.

Every future `$clean_pos([10, -5, 20])` — from any dialog — executes the compiled Python function directly.

---

## Why `litlib`

Build on what SolveIt already does well while removing the usual notebook friction:

- **Stay in one dialog:** Author, edit (`$!`), and debug sub-notebooks inline with live DataFrames, tensors, and connections — no context switching across tabs.
- **Strict scope isolation:** Sub-notebooks cannot silently read parent globals or leak temporary variables back out, catching missing imports and hidden-state bugs as you write them.
- **Composable library (`nbdev`-style):** Each helper lives as a git-clean `.ipynb` under `notebooks/` with its notes, AI prompts, and tests colocated. Toggle SolveIt's **Export** flag (`#| export`) on core cells to compile only the implementation while keeping checks and explorations beside it.
- **Keep dialogs readable:** Split logic into modular `$folder.name(...)` helpers top-down as you go — or ask SolveIt's AI to refactor existing cells with `&litlib_extract` — instead of refactoring giant notebooks later.
- **Lightweight contracts & instant debugging:** Inferred signatures and literal defaults (`$scale(xs, factor=2)`), optional inline type annotations (`$scale(xs: list[float], factor: float = 2.0) -> list[float]`) checked at runtime, and automatic inline unfold with live inputs bound whenever a function body raises an error.
- **Built-in discovery & opinionated defaults:** Folder-as-namespace (`notebooks/stats/zscore.ipynb` ↔ `$stats.zscore`), intent search (`$"..."`, `$stats."..."`, `Ctrl+Space`, `&litlib_search`), cleanup (`litlib archive`, `litlib clean`), and `%autoreload 2` wired safely via `CRAFT.ipynb`.

---

## Quickstart (SolveIt)

```bash
pip install litlib
litlib init
```

*(For local development / editable install: `git clone https://github.com/jprothero/litlib.git && pip install -e ./litlib`.)*

Open any SolveIt dialog in that directory. `litlib init` merges 2 tagged cells into `CRAFT.ipynb` (preserving any existing cells you have) to load `%load_ext litlib`, `%autoreload 2`, and a concise AI guide so SolveIt knows how to search, read, and extract helpers in `notebooks/`.

---

## Cheat Sheet

| Syntax | What it does |
|---|---|
| `res = $foo(x)` / `$stats.zscore(xs)` | Run compiled notebook from `notebooks/` root; unfolds inline if missing or on body runtime error |
| `$.foo(x)` / `$..foo(x)` | Explicit relative call from the active notebook's folder |
| `$!foo(x)` / `$!.foo(x)` | Unfold existing notebook (notes, prompts, code) inline to edit |
| `$"query"` / `$stats."query"` / `$_litlib."q"` | Search `notebooks/` (or a folder / opt-in `_`-folder) with BM25 + subtoken MaxSim |
| `$` / `$.` / `$_litlib.` + `Ctrl+Space` | Autocomplete sub-notebook names, folders, and built-in `$_litlib.*` commands in SolveIt |
| `%return expr` / `%return expr -> T` | Validate optional `-> T`, save git-clean `.ipynb`, compile, index, restore scope |
| `%revert` | Cancel an active inline edit and restore parent scope + dialog cleanly |
| `$_litlib.*` / `&litlib_*` | Built-in `search`, `read`, `extract`, `mv`, `archive`, `clean`, `export`, `docs`, `publish` |

---

<details>
<summary><strong>Under the hood, CLI &amp; configuration</strong></summary>

### Signatures, Named Arguments & Type Checks
- **Zero-boilerplate inputs & inline types:** Signatures and literal defaults are inferred from your call (`$scale(xs, factor=2)`), or annotated directly at the call site (`$scale(xs: list[float], factor: float = 2.0) -> list[float]`). When creating a helper or adding parameters via `$!`, positional arguments must be named variables/attributes (not bare literals) or keyword arguments (`factor=2` infers a literal default; `factor=f` stays required).
- **Contract checks (`$` vs `$!`):** On normal `$` calls, bad arguments, input-type mismatches, or diverging call-site annotations raise a clean `TypeError` (with a `$!` tip) *without* unfolding; return-type violations during compiled calls auto-unfold inline. On `$!` edits, inline annotations (or editing `# inputs:` / `%return ... -> T`) update the contract and are strictly validated on `%return` (keeping the frame open on typos or mismatches).

### Multi-`$` Cells & Nested Edits
- **Multiple `$` calls in one cell** (e.g. `a = $step1(x); b = $step2(a)` or `$step2($step1(x))`): pauses cleanly on the first unfold and automatically resumes into the next `$` call on `%return`.
- **Nested `%return $!step2()` chaining:** stepping into `$!step2()` inside `$!step1()` unwinds straight back through `step1` on `%return`, while compiled `$step1()` runs `$step2()` directly without unfolding.
- **Focus flow:** `Shift+Enter` on a `$` call advances focus to the next cell on `%return`; `Ctrl+Enter` / `Cmd+Enter` stays on the `$` call cell.

### Safe `CRAFT.ipynb` & Upgrades
- `litlib init` merges 2 tagged managed cells into any existing `CRAFT.ipynb` without touching your own cells (skipping `%autoreload` if already present) and appends missing cache/generated entries to `.gitignore`.
- Hand-editing a managed cell opts it out of future overwrites (via `sha256`); use `--force-craft` to reset or `--remove-craft` to remove managed cells cleanly.

### CLI
- `litlib init [--no-autoreload] [--verbose]`
- `litlib search "<query>" [--prefix stats]`
- `litlib index [--force]`
- `litlib mv <src> <dst> [--dry-run] [--force]` — move/rename notebooks or folders, token-safely rewriting `$` callers + `$prefix."query"` searches
- `litlib archive <patterns...> [--restore] [--dry-run] [--force]` — move matching notebooks (`qa/*` or `qa.*`) to `notebooks/_archive/` (any `_`-prefixed folder/file stays private and unindexed) with live-caller warnings
- `litlib clean [paths...]` — strip volatile code outputs, execution counts, and random cell IDs while keeping AI prompt replies & all native SolveIt/`litlib` metadata (also runs automatically on `%return`)
- `litlib export <namespace> --out <dir> [--force] [--dry-run]` — export pure-`$` functions, hoisted classes, and `SimpleNamespace` bundles into a standalone zero-`litlib` Python package
- `litlib docs [namespace] [--out ./ship] [--build] [--preview] [--spec SPEC.md] [--check]` — generate `fastship` (`ship.fast.ai`) Markdown/HTML docs (`pip install "litlib[docs]"`) + `llms.txt` and auto-synced agent specs
- `litlib publish <namespace> --out <dir> [--pypi] [--test] [--create-repo owner/repo]` — export + docs + pytest gate + GitHub Actions CI/PyPI/Pages workflows

</details>

---

## Documentation & Self-Hosting

`litlib` is **self-hosted**: all of `src/litlib/` is auto-exported directly from [`notebooks/litlib/`](notebooks/litlib/) via `litlib export litlib --out .` (verified in CI by byte-for-byte freshness and a Stage-1 == Stage-2 fixed point).

Browse the live `fastship` docs (Getting Started, start-to-finish Architecture Walkthrough, API Reference, and `llms.txt`) at **[jprothero.github.io/litlib](https://jprothero.github.io/litlib/)**.

---

## Roadmap

- **Local Jupyter / `nbclassic` & MCP live-kernel pairing:** Auto-detect whether `litlib` is running inside SolveIt or a local notebook server, adapt inline frames accordingly, and integrate with local AI coding harnesses.
- **Optional semantic search:** Pluggable local late-interaction / neural embeddings alongside BM25 for large notebook libraries.

---

## Contributing & License

Early feedback, bug reports, workflow ideas, example notebooks, and PRs are very welcome — open an [issue](https://github.com/jprothero/litlib/issues) or PR on GitHub.

Licensed under the [Apache License 2.0](https://github.com/jprothero/litlib/blob/main/LICENSE).
