<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/jprothero/litlib/main/assets/logo-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/jprothero/litlib/main/assets/logo-light.png" />
    <img alt="litlib" src="https://raw.githubusercontent.com/jprothero/litlib/main/assets/logo-light.png" width="360" />
  </picture>
</p>

<p align="center">
  <strong>Turn <a href="https://solve.it.com">SolveIt</a> dialogs into composable Python packages &amp; <a href="https://ship.fast.ai">fastship</a> docs — without leaving your dialog.</strong>
</p>

<p align="center">
  <a href="https://jprothero.github.io/litlib/"><strong>Docs &amp; Walkthrough</strong></a> ·
  <a href="https://pypi.org/project/litlib/"><strong>PyPI</strong></a> ·
  <a href="notebooks/litlib/"><strong>Self-Hosted Source</strong></a>
</p>

Call any notebook under `notebooks/` like a Python function (`$ml.softmax(logits)`). If it doesn't exist yet — or hits a runtime error — `litlib` unfolds it **inline** right below your call in a strictly isolated scope (with `%debug`-style crash-time locals live in RAM and a native traceback under the failing cell). Run `%return`, and it saves a git-clean `.ipynb`, compiles a fast callable, updates search, and folds back into a single line.

When you're ready to reuse or share it, `$_litlib.export("ml")` compiles `notebooks/ml/` into a standard Python package with **zero `litlib` runtime dependency** — immediately importable (`from ml import softmax`, ready for SolveIt `&softmax` tools, `pytest`, or scripts) right in your next cell — and `litlib docs` builds a plug-and-play [`fastship`](https://ship.fast.ai) docs site + `llms.txt`.

> **Controller dialog vs. `litlib`:** A controller dialog orchestrates separate notebooks side by side. `litlib` is for when you're working **inline in one dialog** and want pieces of your exploration to graduate into a real, composable Python library + `fastship` docs — without switching tabs or copy-pasting into `.py` files.
>
> **Self-hosted proof:** `litlib` itself is built this way ([`notebooks/litlib/`](notebooks/litlib/), 27 pure-`$` notebooks) and exports its own `src/litlib/` package via `litlib export litlib` — verified in CI by a byte-for-byte `Stage-1 == Stage-2` fixed point.

<p align="center">
  <img alt="litlib inline creation, %debug-style auto-unfold on OverflowError, and instant export to standalone Python in SolveIt" src="https://raw.githubusercontent.com/jprothero/litlib/main/assets/demo.gif" width="860" />
</p>

## Quickstart

Run in your SolveIt terminal, then open any dialog in that folder:

```bash
pip install litlib          # includes fastship automatically on Linux / SolveIt
litlib init                 # sets up notebooks/ + managed CRAFT.ipynb cells
```

---

## Why `litlib`

- **Build & `%debug` inline — zero tab-switching:** Call `$ml.softmax(logits)` or `$!ml.softmax(logits)` to author or edit sub-notebooks inline with live DataFrames and tensors already in RAM. On a runtime error, `litlib` unfolds the failing notebook with a native traceback right under the culprit cell and crash-time locals live in RAM — no `import_dlg`, no pickling, no browser extension.
- **Strict scope isolation & live `%arg`:** Sub-notebooks can't silently read parent globals (helpful `NameError` hint tells you when a variable lives in the parent scope, and `%arg temp = 1.0` pulls it in live without abandoning your edit). Notes, prompts, and scratch checks stay colocated in each `.ipynb` so your main dialog stays short and clean.
- **Standalone Python + [`fastship`](https://ship.fast.ai) docs in one step:** `$_litlib.export("ml")` emits a pure-Python package (functions, hoisted classes, `SimpleNamespace` modules) with **zero `litlib` dependency** and puts `src/` on `sys.path` immediately (`from ml import softmax` works in the next cell — usable with SolveIt `&tool`, `pytest`, or scripts). `litlib docs` generates `ship.fast.ai`-style HTML docs, `llms.txt`, and auto-synced agent specs; `litlib publish` wires pytest, GitHub Actions, PyPI, and Pages.
- **Built-in discovery & optional inline types:** Folder-as-namespace (`notebooks/stats/zscore.ipynb` ↔ `$stats.zscore`), BM25 + subtoken search (`$"..."`, `Ctrl+Space`), and call-site type checks (`$scale(xs: list[float], factor: float = 2.0) -> list[float]`).

---

## The 30-Second Loop

```python
logits = [2.0, 1.0, 0.0]
$ml.softmax(logits)
```

1. **Unfolds inline** because `notebooks/ml/softmax.ipynb` doesn't exist yet — `logits` is bound live in an isolated Python scope right below your call.
2. **Iterate with SolveIt** using code, notes, plots, and AI prompts; run `%return [round(e / sum(exps), 3) for e in exps]` to save a git-clean `.ipynb`, compile & index it, and fold back to `[0.665, 0.245, 0.09]`.
3. **Hit an edge case (`$ml.softmax([1000.0, 1001.0])`):** `litlib` auto-unfolds inline with a native `OverflowError` traceback right under the failing cell and crash-time locals live in RAM. Subtract `max(logits)`, run `%return`, and it folds cleanly back to `[0.269, 0.731]`.
4. **Graduate to a real package anytime:**
   ```python
   $_litlib.export("ml")         # writes src/ml/softmax.py (zero litlib dependency)
   from ml import softmax        # immediately importable in the very next cell
   ```

---

## Cheat Sheet

| Syntax | What it does |
|---|---|
| `res = $stats.zscore(xs)` | Call compiled notebook from `notebooks/`; unfolds inline if missing or on body error |
| `$.helper(x)` / `$..helper(x)` | Explicit relative call from the active notebook's folder |
| `$!stats.zscore(xs)` | Unfold existing notebook (notes, prompts, code) inline to edit |
| `$"query"` / `$stats."query"` | Search `notebooks/` (or a prefix / opt-in `_`-folder) with BM25 + subtoken MaxSim |
| `$` / `$.` / `$_litlib.` + `Ctrl+Space` | Autocomplete helpers, folders, and built-in `$_litlib.*` commands |
| `%arg name[: T][= val]` | Pull a parent variable into an active inline frame's scope & signature (updates caller on `%return`) |
| `%return expr` / `%return expr -> T` | Validate optional `-> T`, save git-clean `.ipynb`, compile, index, fold back |
| `%revert` | Cancel an active inline edit and restore parent scope + dialog cleanly |
| `$_litlib.*` | Built-in `search`, `read`, `extract`, `mv`, `archive`, `clean`, `export`, `docs`, `publish` |

---

## Live Docs & Self-Hosting Walkthrough

Read the full **`fastship`-built documentation** at **[jprothero.github.io/litlib](https://jprothero.github.io/litlib/)**:

- **[Getting Started](https://jprothero.github.io/litlib/getting_started.html)** — 5-minute SolveIt tour from `litlib init` to standalone package export.
- **[Architecture Walkthrough](https://jprothero.github.io/litlib/walkthrough.html)** — Start-to-finish literate tour of how `litlib` is built inside itself (`config` → `transform` → `resolver` → `index` → `exporter` → `docs` → `publisher` → `runtime` → `cli`) and exports its own `n → n+1` releases.
- **[API Reference](https://jprothero.github.io/litlib/api/index.html)** & **[`llms.txt`](https://jprothero.github.io/litlib/llms.txt)** — Generated directly from `notebooks/litlib/`.

---

<details>
<summary><strong>CLI reference, typing details &amp; safe CRAFT.ipynb setup</strong></summary>

### CLI
- `litlib init [--no-autoreload] [--verbose]` — create `notebooks/`, `.litlib.toml`, `.gitignore` entries, and merge 2 tagged cells into `CRAFT.ipynb` (`--force-craft` to reset, `--remove-craft` to remove)
- `litlib export <namespace> [--out <dir>] [--force] [--dry-run]` — export pure-`$` functions, hoisted classes, and `SimpleNamespace` bundles into a standalone zero-`litlib` Python package (defaults to workspace root)
- `litlib docs [namespace] [--out ./ship] [--build] [--preview] [--spec SPEC.md] [--check]` — generate `fastship` Markdown/HTML docs + `llms.txt` and auto-synced agent specs
- `litlib publish <namespace> [--out <dir>] [--pypi] [--test] [--create-repo owner/repo]` — export + docs + pytest gate + GitHub Actions CI / PyPI / Pages workflows (defaults to workspace root)
- `litlib mv <src> <dst> [--dry-run] [--force]` — move/rename notebooks or folders, token-safely rewriting `$` callers & `$prefix."query"` searches
- `litlib archive <patterns...> [--restore] [--dry-run] [--force]` — move notebooks to `notebooks/_archive/` with live-caller warnings (`_`-prefixed paths stay private/unindexed)
- `litlib search "<query>" [--prefix stats]` · `litlib index [--force]` · `litlib clean [paths...]`

### Contracts, Multi-`$` Cells & Safety
- **Inline types & defaults:** `$scale(xs, factor=2)` infers literal defaults; `$scale(xs: list[float], factor: float = 2.0) -> list[float]` enforces runtime type checks. Bad call-site args raise a clean `TypeError` (with a `$!` tip) without unfolding; body runtime errors auto-unfold inline with live inputs bound.
- **Multi-`$` cells & nested `$!` edits:** Multiple `$` calls in one cell pause on the first unfold and resume automatically on `%return`; nested `%return $!step2()` unwinds cleanly through parent frames.
- **Safe `CRAFT.ipynb` upgrades:** Hand-editing a managed cell opts it out of future overwrites (via `sha256`); `%autoreload` is skipped if you already configured it.

</details>

---

## Contributing & License

Feedback, bug reports, example notebook libraries, and PRs are very welcome — open an [issue](https://github.com/jprothero/litlib/issues) or PR on GitHub.

Licensed under the [Apache License 2.0](https://github.com/jprothero/litlib/blob/main/LICENSE).
