# `litlib` MVP2 Guide — Export, Publish, Docs, & Self-Hosting

This private staging repo (`jprothero/litlib-dev`) is your scratchpad for building MVP2 features directly inside **SolveIt** — starting with **`litlib export`** and culminating in **self-hosting `litlib` itself from `litlib` notebooks**.

---

## North Star Goal

Build `notebooks/litlib/...` inside SolveIt so that:
```bash
litlib export litlib --out ./stage1_out   # or into the target repo
```
generates a clean, standalone Python package (`src/litlib/*.py`) that:
1. Overwrites **only** exported/managed package files (leaving hand-maintained files like `README.md`, `LICENSE`, `.github/`, and custom `pyproject.toml` tweaks intact).
2. Passes the full existing `tests/test_litlib.py` suite (24+ tests).
3. Can export **itself** identically (Stage-1 == Stage-2 fixed point).

---

## Git & Branch Workflow (Private WIP → Public PR)

- **`origin`** = `https://github.com/jprothero/litlib-dev.git` *(private — push all WIP notebooks, experiments, and `mvp2` commits here)*
- **`upstream`** = `https://github.com/jprothero/litlib.git` *(public — keep `main` here clean)*

```bash
# Pull latest public changes into your private mirror
git fetch upstream
git checkout main && git merge --ff-only upstream/main && git push origin main
git checkout mvp2 && git rebase main

# When a feature is clean, tested, and ready to go public:
git checkout -b feat/litlib-export upstream/main
# (cherry-pick or copy only the clean feature commits/files)
git push upstream feat/litlib-export
# Open PR on https://github.com/jprothero/litlib
```

---

## Codebase Map (`src/litlib/` & `LITLIB_SPEC.md`)

> **Read [`LITLIB_SPEC.md`](./LITLIB_SPEC.md) first** — it captures every `$` syntax rule, on-disk schema, CLI command, `&litlib_*` AI tool, and module I/O contract in ~2k tokens. Only open raw `src/litlib/<mod>.py` files *inside* an unfolded `$` frame when actively editing that module.

Everything currently lives in 10 small, dependency-layered modules:

| Module | Depends On | Key Entry Points & What to Look At |
|---|---|---|
| `config.py` | *(none)* | `PACKAGE_VERSION`, `LitlibConfig`, `detect_workspace_root`, `load_config`, `save_config` |
| `transform.py` | *(none)* | `transform_source`, `ipython_input_transformer`, `$` / `$.` / `$!` / `$?` / `$?!`, inline types |
| `resolver.py` | `transform` | `resolve_notebook_path`, `resolve_relative_prefix`, `iter_notebooks`, `iter_prefix_notebooks`, `clean_notebook`, `compile_notebook`, `archive_notebooks`, `move_notebooks` |
| `index.py` | `resolver`, `transform` | `NotebookIndex`, `SearchResults`, BM25 + subtoken MaxSim scoring, opt-in `$_prefix."q"` |
| `exporter.py` | `resolver`, `transform` | `AUTO_EXPORT_MARKER`, `export_namespace` (pure-`$` functions + hoisted classes, zero `litlib` dep) |
| `docs.py` | `resolver`, `transform` | `render_namespace_spec`, `sync_spec_file` (`--check`), `build_docs` (`fastship` Markdown + `ship.toml` + `llms.txt`), `preview_docs` |
| `publisher.py` | `exporter`, `docs` | `publish_namespace` (export + docs + pytest gate + CI/PyPI OIDC/Pages workflows + `gh repo create`) |
| `cli.py` | all above | `init_workspace`, `merge_craft_notebook`, `build_parser`, `main` (`init`, `search`, `index`, `clean`, `archive`, `mv`, `export`, `docs`, `publish`) |
| `runtime.py` | all above | `DialogHelperBridge`, `ActiveFrame`, `LitlibRuntime`, built-in `$_litlib.*`, `$?`/`$?!` AI scratchpad + caching & `exported=1` promotion |
| `__init__.py` | all above | `load_ipython_extension`, `unload_ipython_extension`, `&litlib_*` aliases |

**Tests:** `tests/test_litlib.py` (32 tests covering transform, compiler, index, mock SolveIt inline runtime, CLI, `CRAFT.ipynb`, `&litlib_extract`, `&litlib_mv`, inline call-site typing, explicit `$.` relative syntax, `$?`/`$!?` AI scratchpad caching, pure-`$` export, docs/spec sync, publish, and built-in `$_litlib.*`). Run anytime with:
```bash
pytest -q
```

---

## Ordered MVP2 Milestones

### Milestone 1 — `litlib export <namespace> --out <dir>`
Start here! You already have half the machinery in `resolver.py` (`iter_notebooks`, `clean_notebook`, `_cell_is_exported`, `extract_notebook_signature`, `compile_notebook`).

**What to design & build:**
1. **Clean + normalize first:** Run `clean_notebook` (or read cleanly) on all non-`_` notebooks under `notebooks/<namespace>/`.
2. **Standalone zero-`litlib` codegen (100% pure `$` — no separate "hybrid" notebook type!):**
   - **Function `$` notebooks** (has inputs and `%return <expr>`): export as a clean Python function `def <name>(<inputs>) -> <ret>:` (not `_litlib_entry`), keeping hoisted `import`/helper defs at module top-level and rewriting internal `$ns.helper(...)` calls into real Python imports (`from <pkg>.<submod> import helper`) instead of `__litlib__.call(...)`!
   - **Class / symbol `$` notebooks** (0-arg, defines `class RunningStats:` / `LitlibConfig` and ends with `%return RunningStats`): `compile_notebook` already hoists top-level `import`/`class`/`def` to module scope and caches compiled modules by hash so `RunningStats = $toy.RunningStats()` preserves exact class identity (`isinstance` and type hints work live!). At export time, `litlib export` detects a 0-arg `%return <HoistedSymbol>` notebook and exports `class RunningStats:` directly at module level (no wrapper function!), rewriting callers' `$toy.RunningStats()` straight to `RunningStats` + `from .RunningStats import RunningStats`.
   - **Folder → package layout:** Decide cleanly whether `notebooks/pkg/foo.ipynb` → `src/pkg/foo.py` (with `pkg/__init__.py` re-exporting public functions/classes) or rolling up a subfolder `notebooks/pkg/transform/*.ipynb` into `src/pkg/transform.py`.
3. **Safe target-repo overwrite:**
   - Stamp exported `.py` files with a header (`# Auto-exported by litlib from notebooks/... — do not edit by hand`).
   - Only overwrite/prune files carrying that header (never clobber hand-written `README.md`, `LICENSE`, `.github/`, or custom `pyproject.toml`).
   - If `--out` is a fresh directory (or missing `pyproject.toml`), scaffold a minimal `pyproject.toml` + `src/<pkg>/__init__.py`.
4. **First smoke test:** Create a tiny 3-notebook `notebooks/toy/` library via normal `$` calls (`$toy.scale`, `$toy.normalize`, and `RunningStats = $toy.RunningStats()` calling `$toy.scale` inside a method!), run `litlib export toy --out /tmp/toy_pkg`, and `pip install /tmp/toy_pkg && python -c "import toy; ..."` with **no `litlib` import at runtime**.

### Milestone 2 — Auto-Synced Spec & Docs (`litlib docs`) *(High Near-Term Priority)*
Eliminate manual spec/doc drift early — make `litlib` generate and verify its own concise agent spec & human docs straight from notebooks:
- **`litlib docs <namespace> --out <dir>`** (and `--spec <file.md>` / `--check`):
  - Pull each notebook's 1-line Markdown summary note, signature + type annotations (`extract_notebook_signature`), exported classes/docstrings, and cross-notebook `$` call graph.
  - Emit a **maximally concise agent-ready Markdown spec** (auto-updating `LITLIB_SPEC.md`'s module/API reference section, plus a `--check` CI gate so code and docs never drift!).
  - Emit clean `nbdev`-style static docs using `notebooks/<namespace>/_index.ipynb` (if present) as the landing page (`index.md` / `index.html`) — zero `00_`/`01_` numbering needed!

### Milestone 3 — Self-Host `litlib` Bottom-Up
Rewrite `litlib` as notebooks under `notebooks/litlib/` in strict **leaf-to-root dependency order** so every module can be tested against `tests/test_litlib.py` immediately (and auto-documented via Milestone 2!):
1. `config` *(101 lines — zero internal deps; easiest first win!)*
2. `transform` *(696 lines — pure functions, zero internal deps; great test of `$` helper composition)*
3. `resolver` *(depends on `transform`)*
4. `index` *(depends on `resolver`, `transform`)*
5. `cli` *(depends on `config`, `resolver`, `index`)*
6. `runtime` *(good chance to split cleanly into `bridge`, `typing`, `completer`, `frames`, `extract`!)*
7. `__init__` *(extension loader)*

**Bootstrap safety rule:** Never overwrite the live editable `src/litlib/` driving your SolveIt kernel without testing first! Export to `./stage1_out`, run `PYTHONPATH=./stage1_out/src pytest tests/test_litlib.py -q`, and only copy/export into `./src/litlib/` on a clean git commit once Stage-1 passes all tests.

### Milestone 4 — `litlib publish <namespace>`
Builds directly on `litlib export` + `litlib docs`:
- Runs `litlib export` + `litlib docs --check` + `pytest` gate.
- Optional `--create-repo` (`gh repo create`) to initialize/push a standalone GitHub repo.
- Optional `--pypi` to scaffold `.github/workflows/ci.yml` + `.github/workflows/publish.yml` (OIDC Trusted Publishing) and print the 5 PyPI Pending Publisher fields.

---

## Tips for Driving Development Inside SolveIt
- **Work in `notebooks/litlib/_dev.ipynb`:** This `_`-prefixed dev workbench sits right inside `notebooks/litlib/`, so explicit relative calls like `$.export(...)`, `$.config(...)`, or `$.sub.helper(...)` resolve directly under `notebooks/litlib/` (while `$toy.scale(...)` always resolves from `notebooks/` root), and the leading `_` keeps `_dev.ipynb` excluded from `$` search and `.py` code export. Reserve `notebooks/litlib/_index.ipynb` as a clean docs landing page for Milestone 2 (`litlib docs`).
- **Keep context lean via ephemeral `$`-frame prompting:** Do helper-specific AI prompts *inside* an unfolded `$helper(...)` frame (`#### ↳` ... `#### ↰ end`). While open, the AI sees `_dev.ipynb`'s full project context; as soon as you run `%return`, those working prompts and tool outputs fold cleanly out of `_dev.ipynb`, keeping per-turn token cost low without losing project context.
- **Use an editable install (`pip install -e .`)** so `%autoreload 2` picks up `src/litlib/*.py` edits immediately.
- **Keep throwaway scratch dialogs `_`-prefixed** (e.g. `notebooks/_scratch/`) so they never pollute `$` search or `litlib export`.
- **Lean on `&litlib_extract` and `&litlib_mv`** as you prototype `export` / `docs` helpers inside SolveIt dialogs — dogfood the exact workflow you're building!
