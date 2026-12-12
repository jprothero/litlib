# `litlib_solveit`

Minimal, zero-extension literate sub-notebook composition for [SolveIt](https://solve.it.com).

## Core Ideas
- **Folder-as-namespace (`notebooks/`):** Every `.ipynb` under `notebooks/` is callable via `$` — `notebooks/clean.ipynb` is `$clean(...)`, `notebooks/stats/zscore.ipynb` is `$stats.zscore(...)`.
- **Mode A inline frames (strict Python scope, SolveIt-native context):**
  - Calling `$foo(x)` when `notebooks/foo.ipynb` doesn't exist unfolds a bounded inline sub-notebook right below your cell with **strict Python RAM isolation** (live `x` bound with zero pickling; parent globals hidden so `foo.ipynb` is guaranteed self-contained).
  - Calling `$!foo(x)` (or hitting a runtime error in `$foo(x)`) unfolds the **full existing literate `notebooks/foo.ipynb`** (notes, prompts, code, previous outputs) inline for live debugging & editing.
  - `%return out` saves the full literate dialog to `notebooks/foo.ipynb`, compiles a fast callable to `.litlib_cache/compiled/` (nbdev-style: uses `exported=1` / `#| export` cells if marked, else all non-skipped code cells), updates the search index, restores parent RAM (`res = out`), and removes (`delete`, default) or folds (`collapse`) the builder cells.
- **Smart search (`$"..."` + `&litlib_search`):** Zero-dependency weighted BM25 + subtoken late-interaction MaxSim over `notebooks/**/*.ipynb`, with folder prefix filtering (`$stats."zscore"`).

## Quickstart inside SolveIt
```bash
pip install -e ./litlib_solveit
litlib init /app/data
```
Open any dialog in `/app/data` — `CRAFT.ipynb` auto-loads `%autoreload 2`, `pycachy`, `%load_ext litlib_solveit`, and the AI usage note.

See [SOLVEIT_HANDOFF.md](./SOLVEIT_HANDOFF.md) for the live SolveIt verification checklist and tuning knobs.
