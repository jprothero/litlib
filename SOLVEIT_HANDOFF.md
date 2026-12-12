# `litlib_solveit` — SolveIt Live Verification & Handoff Guide

This package implements MVP1 of `litlib` specifically for **SolveIt** (`solve.it.com`): **pure Python, zero browser extensions, ~900 LOC across 6 modules**, built directly on IPython's `input_transformers_post`, `CRAFT.ipynb`, and `dialoghelper.core`.

Use this guide directly inside SolveIt (with SolveIt's AI!) to verify the live `dialoghelper` / `rustygate` glue and tune the interactive UX.

---

## 1. Install & Initialize Inside SolveIt

In a SolveIt terminal (inside `/app/data` or your project folder):

```bash
git clone <your-private-repo-url> litlib_solveit
pip install -e ./litlib_solveit
litlib init .
```

`litlib init .` creates:
- `notebooks/` — folder-as-namespace root (`notebooks/A/B.ipynb` ↔ `$A.B(...)`).
- `.litlib.toml` — workspace config (`inputs_style`, `on_return`, `focus_mode`, `autoreload`, `pycachy`).
- `CRAFT.ipynb` — SolveIt folder-level startup dialog enabling `%autoreload 2`, `pycachy` (`enable_cachy()`), `%load_ext litlib_solveit`, and a short AI prompt note. Pass `--no-autoreload` or `--no-pycachy` to omit either.

---

## 2. Architecture Map

| File | Role |
|---|---|
| `src/litlib_solveit/config.py` | `.litlib.toml` loader/saver + `JUPYGATE_ROOT` detection. |
| `src/litlib_solveit/transform.py` | `input_transformers_post`: `$foo(...)`, `$!foo(...)`, `$"query"` / `$prefix."query"`, `# inputs:` / `%inputs` / `%%inputs`, `%return`, `%revert`, `%litlib_config`. |
| `src/litlib_solveit/resolver.py` | `notebooks/` resolver, lossless `.ipynb` ↔ SolveIt message codec (`metadata["solveit"]`), and nbdev-style compiler (`.litlib_cache/compiled/`). |
| `src/litlib_solveit/index.py` | Weighted BM25 + subtoken late-interaction MaxSim (zero deps) over `notebooks/**/*.ipynb` + HTML search card + `litlib_search` & `litlib_read`. |
| `src/litlib_solveit/runtime.py` | `DialogHelperBridge` + `LitlibRuntime`: compiled execution, auto-unfold on error, strict in-place `ip.user_ns` frame stack, `post_run_cell` fold/delete, crash checkpoint. |
| `src/litlib_solveit/cli.py` | `litlib init`, `litlib search`, `litlib index`. |

---

## 3. Live SolveIt Checks (Things to Verify with SolveIt's AI)

All logic is unit-tested against a mock `dialoghelper`, so the **only** places that may need 2–5 line adjustments in live SolveIt are the `dialoghelper.core` call conventions in `runtime.py::DialogHelperBridge`:

### Check 1 — `DialogHelperBridge.current_msgid()` & `find_msgs()` field names
In `runtime.py`, `DialogHelperBridge.current_msgid()` tries `dialoghelper.core.read_msg(0, relative=True)` and expects a dict with `"id"`.
- **Verify in a SolveIt code cell:**
  ```python
  import dialoghelper.core as dhc
  print("read_msg(0):", dhc.read_msg(0, relative=True))
  print("read_msg(-1):", dhc.read_msg(-1, relative=True))
  print("find_msgs sample keys:", list(dhc.find_msgs(include_meta=True, include_skipped=True)[-1].keys()))
  ```
- **If `read_msg(0, relative=True)` returns the cell *above* or `None`,** adjust `DialogHelperBridge.current_msgid()` (or inspect `dhc.read_msgid()` / `dh_settings`).
- **If `find_msgs` uses slightly different field names** (e.g. `msg` vs `content`, or `out` vs `output`), update `runtime.py::_collect_frame_slice()` and `resolver.py::messages_to_notebook()`.

### Check 2 — `del_msgs` signature & `post_run_cell` timing
In `runtime.py::emit()`, UI cleanup (`collapse` or `delete`) is deferred to IPython's `post_run_cell` hook so `%return` finishes executing before SolveIt updates/deletes that cell.
- **Verify:**
  1. Run `cleaned = $clean_pos([1, -2, 3])` in a fresh dialog.
  2. Confirm 4 cells appear below: `#### ↳ $clean_pos`, `# inputs: arg0`, blank cell, `%return `.
  3. Confirm parent variables are hidden inside the frame (`NameError` if you reference a parent var), while SolveIt helpers (`add_msg`, `Path`, etc.) still work!
  4. Put `out = [x for x in arg0 if x > 0]` in the body cell, run it, then edit the last cell to `%return out` and run it.
  5. Confirm `notebooks/clean_pos.ipynb` is written, `cleaned == [1, 3]` in the parent namespace, and the inline block collapses cleanly (with `heading_collapsed=1` + `skipped=1`).
- **If `del_msgs(mids)` expects a different argument format** (e.g. `ids` string vs list of ids), check `inspect.signature(dhc.del_msgs)` and tweak `DialogHelperBridge.del_msgs()`.

### Check 3 — `dialog_link(rel_path)` return format in search cards
In `index.py::SearchResults._repr_html_()`, `dialog_link(rel_path)` is used as an `<a href="...">` URL.
- **Verify:**
  ```python
  import dialoghelper.core as dhc
  print(repr(dhc.dialog_link("notebooks/clean_pos.ipynb")))
  ```
- **If `dialog_link` returns a full HTML `<a>` tag or FastHTML `FT` element instead of a raw URL string,** either render it directly in `_repr_html_()` or extract its `href`.

### Check 4 — `CRAFT.ipynb` SolveIt cell format
SolveIt stores dialogs as `.ipynb` with SolveIt-specific cell metadata. Verify that opening a new dialog inside `/app/data` auto-executes our generated `CRAFT.ipynb` (loading `%autoreload 2`, `pycachy`, and `%load_ext litlib_solveit`) and injects the note into SolveIt's AI context. If SolveIt requires a top-level metadata key on `CRAFT.ipynb`, copy it from a SolveIt-created `CRAFT.ipynb` into `cli.py::build_craft_notebook()`.

### Check 5 — Compare `&litlib_read` vs SolveIt's built-in `view_dlg`
`litlib_read("stats.zscore")` is a tiny dotted-name convenience wrapper around `notebooks/stats/zscore.ipynb`. Test whether you prefer keeping `&litlib_read` or just pointing SolveIt's AI at `view_dlg` (since `litlib_search` already prints the exact `notebooks/...ipynb` path!).

---

## 4. UX Experiments to Try & Decide On!

Remember to test these 3 configurable switches live in SolveIt and update `.litlib.toml` once you know what feels best:

1. **`on_return`: `"delete"` (default) vs `"collapse"`**
   ```python
   %litlib_config on_return=delete    # default: removes builder cells cleanly
   %litlib_config on_return=collapse  # folds under `#### ✓ $foo` + skipped=1
   ```
   Compare whether you prefer a spotless parent dialog (`delete`) or a collapsed audit trail (`collapse`).

2. **`inputs_style`: `"meta"` (default) vs `"comment"` vs `"magic"`**
   ```python
   %litlib_config inputs_style=meta     # default: 3 cells (header, body, %return); inputs stored in notebook metadata
   %litlib_config inputs_style=comment  # 4 cells: adds `# inputs: x, y`
   %litlib_config inputs_style=magic    # 4 cells: adds `%inputs x, y`
   ```
   *(Even with `inputs_style=meta`, you can manually add `# inputs: x: int = 1` in cell 0 anytime you want explicit defaults or type annotations.)*

3. **`focus_mode`: `"off"` (default) vs `"skip"` vs `"collapse"`**
   ```python
   %litlib_config focus_mode=off       # SolveIt default: parent messages stay in AI context
   %litlib_config focus_mode=skip      # hides messages above `$call` from AI (`skipped=1`)
   %litlib_config focus_mode=collapse  # hides AND collapses messages above `$call`
   ```
   *(All three keep the `$call` cell itself visible as scaffolding context, and `%revert` restores everything even after a kernel restart!)*

4. **nbdev-style `exported=1` separation:**
   - Try building a sub-notebook with exploratory cells + `assert` checks, then toggle SolveIt's **Export** flag (or add `#| export`) only on the core implementation cell(s) before running `%return`.
   - Confirm `$foo(...)` executes *only* the exported logic (fast, no test/prompt noise), while `$!foo(...)` unfolds the **entire** literate notebook including notes, prompts, assertions, and previous outputs!

---

## 5. Natural MVP2 Next Steps (Once MVP1 Feels Great)
- **Test runner (`litlib test`):** nbdev-style runner that executes every notebook under `notebooks/` (running all cells including unexported assertions) using saved last-call fixtures or defaults.
- **Error-line highlight:** On runtime error auto-unfold, jump/scroll directly to the failing cell inside the unfolded inline block.
- **Optional `CRAFT.css`:** Subtle purple/indigo left border on active `litlib_frame` cells so you can visually tell at a glance when you're inside an isolated Mode A frame.
- **Optional neural embeddings hook:** Plug a remote/API late-interaction endpoint into `NotebookIndex` if BM25 + subtoken MaxSim ever needs semantic recall.
