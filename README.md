<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/logo-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="./assets/logo-light.png" />
    <img alt="litlib" src="./assets/logo-light.png" width="380" />
  </picture>
</p>

<p align="center">
  <strong>Turn your <a href="https://solve.it.com">SolveIt</a> notebooks into a live, composable library.</strong>
</p>

Call any notebook like a function — `$stats.zscore(xs)`. If it doesn't exist yet (or hits an error), it unfolds **right inline** in a strictly isolated scope with your live RAM objects already bound. Build it with SolveIt's AI, run `%return`, and `litlib` saves the full literate notebook, compiles a fast callable, updates your search index, and folds cleanly back into your main dialog.

---

## The 30-Second Loop

You're exploring data in a SolveIt dialog and want a reusable step:

```python
raw = [1, -2, 3, -4]
cleaned = $clean_pos(raw)
```

1. **Unfolds inline:** Because `notebooks/clean_pos.ipynb` doesn't exist yet, `litlib` opens 3 clean cells right below your call (`#### ↳ $clean_pos(raw)`, a focused code cell, and `%return `) inside a **strictly isolated Python scope** — `raw` is bound live (zero pickling), while parent globals are hidden so your sub-notebook stays self-contained.
2. **Build with SolveIt:** Write code, notes, plots, or SolveIt AI prompts freely inside the block.
3. **Return & reuse:** Run `%return out`. `litlib` saves the full literate history to `notebooks/clean_pos.ipynb`, compiles it, indexes it, removes the inline scaffolding, and binds `cleaned` in your parent dialog.

Next time you run `$clean_pos([10, -5, 20])` — from *any* dialog — it executes the compiled function immediately.

---

## Why Composable Notebooks?

- **Top-down literate programming, finally live:** Name the abstraction you wish existed (`$clean_pos(raw)`), step into it with your real live DataFrames/tensors/connections, and `%return` to the main narrative without breaking flow or juggling tabs.
- **Strict isolation, zero hidden globals:** Temporary variables never leak into your parent dialog, and accidentally referencing an undeclared parent variable or missing `import` fails immediately while you build — guaranteeing every notebook in your library works standalone.
- **Full literate history + fast execution (`nbdev`-native):** Every `notebooks/*.ipynb` keeps your notes, SolveIt AI prompts, and explorations intact while stripping volatile code outputs for clean git diffs. Toggle SolveIt's **Export** flag (`#| export`) on core cells to compile *only* the implementation for `$` calls while keeping scratch checks/tests right beside it.
- **Interactive post-mortem debugging:** Calling `$!clean_pos(raw)` — or hitting a runtime error in `$clean_pos(raw)` — unfolds the full literate notebook inline with the exact live inputs bound, so you fix it right where it broke.
- **Folder-as-namespace + smart search:** `notebooks/stats/zscore.ipynb` is `$stats.zscore(...)`. Search your whole library (or any folder prefix) by intent with `$"normalize vector"` / `$stats."zscore"`, or let SolveIt's AI discover existing helpers with `&litlib_search`.

---

## Quickstart (SolveIt)

```bash
git clone https://github.com/jprothero/litlib.git
pip install -e ./litlib
litlib init
```

Open any dialog in that folder — `CRAFT.ipynb` automatically loads `%load_ext litlib`, `%autoreload 2`, `pycachy`, and a concise AI guide note so SolveIt knows how to search and compose your `notebooks/` library.

---

## Cheat Sheet

| Syntax | What it does |
|---|---|
| `res = $foo(x)` / `$stats.zscore(xs)` | Run compiled notebook; unfolds inline if missing or on runtime error |
| `$!foo(x)` | Unfold existing `notebooks/foo.ipynb` (notes, prompts, code) inline to edit |
| `$"query"` / `$stats."query"` | Search `notebooks/` (or a subfolder) with BM25 + subtoken late-interaction |
| `$` / `$stats.` + `Ctrl+Space` | Autocomplete sub-notebook names and folder namespaces in SolveIt |
| `%return expr` | Save git-clean `.ipynb` (strips code outputs, keeps AI prompts), compile, index, restore parent scope |
| `%revert` | Undo an active inline edit and restore parent scope + dialog cleanly |

---

<details>
<summary><strong>Under the hood &amp; power features</strong></summary>

### Multi-`$` Cells &amp; Nested Edits
- **Multiple `$` calls in one cell** (`a = $step1(x)\nb = $step2(a)` or `$step2($step1(x))`): if `$step1` unfolds, the cell pauses silently (no red traceback), and `%return` automatically resumes the cell right into `$step2`.
- **Nested `%return $!step2()` chaining:** stepping into `$!step2()` inside `$!step1()` unwinds straight back through `step1` on `%return`, while keeping `$!step2()` intact in `step1.ipynb` (compiled `$step1()` runs `$step2()` normally without unfolding).

### Inputs Metadata (Zero Boilerplate)
- By default (`inputs_style = "meta"`), parameter signatures — including literal keyword defaults like `$scale(xs, factor=2)` — are inferred from your call arguments and stored in `.ipynb` metadata (`metadata["litlib"]["inputs"]`), keeping new sub-notebooks to 3 clean cells.
- Need explicit defaults or type annotations? Add `# inputs: xs: list[float], scale: float = 1.0` (or `%inputs ...`) in cell 0 anytime — explicit declarations always take precedence, and `$!edit` auto-updates mismatched signatures while preserving matching defaults/types.

### Safe `CRAFT.ipynb` &amp; Upgrades
- `litlib init` merges just **2 tagged managed cells** into any existing `CRAFT.ipynb` without touching your own cells (and skips `%autoreload` / `enable_cachy` if you already have them).
- Hand-editing a managed cell automatically opts it out of future overwrites (via `sha256` check); pass `--force-craft` to reset or `--remove-craft` to remove managed cells cleanly.
- Package upgrades auto-sync unedited managed cells and lazily invalidate compiled/index caches via schema version stamps.

### CLI &amp; Configuration (`.litlib.toml`)
- `litlib init [--no-autoreload] [--no-pycachy] [--inputs-style meta|comment|magic] [--verbose]`
- `litlib search "<query>" [--prefix stats]`
- `litlib index [--force]`
- `litlib archive <patterns...> [--restore] [--dry-run] [--force]` — move matching notebooks (globs like `qa/*` or dotted `qa.*`) to `notebooks/_archive/` (any `_`-prefixed folder/file stays private and unindexed) with live-caller warnings
- `litlib clean [paths...]` — strip volatile code outputs, execution counts, and random cell IDs while keeping AI prompt replies & `litlib` metadata (also runs automatically on `%return`)
- Live tuning inside a dialog: `%litlib_config inputs_style=comment save=true`

</details>
