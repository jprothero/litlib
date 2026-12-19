<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="assets/logo-light.png" />
    <img alt="litlib" src="assets/logo-light.png" width="360" />
  </picture>
</p>

<p align="center">
  <strong>Call a function before it exists. Write it right there, in your <a href="https://solve.it.com">SolveIt</a> dialog. Import it like any other.</strong>
</p>

<p align="center">
  <a href="https://jprothero.github.io/litlib/"><strong>Docs</strong></a> ·
  <a href="https://jprothero.github.io/litlib/walkthrough.html"><strong>Walkthrough</strong></a> ·
  <a href="https://pypi.org/project/litlib/"><strong>PyPI</strong></a>
</p>

Put a `$` in front of a call, and litlib looks for a notebook of that name. If there is none, it opens a place to write it, right below your cell, with the values you passed. `%return` folds it away again, gives your call its answer, and leaves you two files: a notebook with everything you tried, and a plain Python module.

<p align="center">
  <img alt="In a SolveIt dialog: a call to a missing softmax opens a place to write it, folds away with the result, opens again where a larger input breaks it, and is imported as plain Python at the end" src="assets/demo.gif" width="860" />
</p>

<details>
<summary><strong>The same thing, one step at a time</strong></summary>

**1. Call it before it exists.** There is no softmax yet. Call it anyway, with a `$` in front.

<img src="assets/walkthrough/1-call.png" width="720" alt="Call it before it exists" />

```python
logits = [2.0, 1.0, 0.0]
$ml.softmax(logits)
```

**2. It opens right below.** litlib opens a place to write it, indented under your call, with only `logits` inside.

<img src="assets/walkthrough/2-opens.png" width="720" alt="It opens right below" />

**3. Write it with real values.** Try things on the list you passed, then `%return` the result.

<img src="assets/walkthrough/3-write.png" width="720" alt="Write it with real values" />

```python
import math
exps = [math.exp(x) for x in logits]
%return [round(e / sum(exps), 3) for e in exps]
```

**4. It folds away.** Your call gets its answer. The cells are saved as a notebook, and as plain Python in `src/`.

<img src="assets/walkthrough/4-folds.png" width="720" alt="It folds away" />

```
[0.665, 0.245, 0.09]
```

**5. Try something harder.**

<img src="assets/walkthrough/5-harder.png" width="720" alt="Try something harder" />

```python
$ml.softmax([1000.0, 1001.0])
```

**6. It opens where it broke.** The traceback is under the cell that failed, and the values that caused it are still there.

<img src="assets/walkthrough/6-breaks.png" width="720" alt="It opens where it broke" />

**7. Fix it there.** Subtract the largest value first, and run the cell again.

<img src="assets/walkthrough/7-fix.png" width="720" alt="Fix it there" />

```python
import math
m = max(logits)
exps = [math.exp(x - m) for x in logits]
%return [round(e / sum(exps), 3) for e in exps]
```

**8. Your call finishes.** The call that failed gets its answer after all. You don't run it again.

<img src="assets/walkthrough/8-finishes.png" width="720" alt="Your call finishes" />

```
[0.269, 0.731]
```

**9. It was a Python package all along.** There is nothing to export or build.

<img src="assets/walkthrough/9-import.png" width="720" alt="It was a Python package all along" />

```python
from ml import softmax
softmax([1000.0, 1001.0])
```

</details>

## Start

In your SolveIt terminal:

```bash
pip install litlib
litlib init
```

Then open a dialog in that folder and call something that doesn't exist yet. `litlib init` creates `notebooks/` and a `CRAFT.ipynb`, which loads litlib in every dialog and tells the AI how to work with it.

It needs Python 3.11 or later. It also works in plain IPython: run `%load_ext litlib`, and write the function in the cells that follow.

## Why

- **You write with real values.** The inputs are the ones you passed, so you can look at them, plot them and try things, rather than imagine them.
- **Functions stay separate.** Inside, only the inputs can be seen. Nothing comes to depend on a variable that happened to be in your dialog.
- **Errors open where they happened.** A failing call opens the notebook that broke, however deep it is, with its variables as they were. Fix it, and your call finishes.
- **Your dialog stays short.** The exploring, the notes and the dead ends are kept in the function's own notebook, not in your way.
- **You decide.** The AI can write cells and suggest steps, but only you open, save and close a notebook.
- **The result is plain Python.** It doesn't import litlib, and it runs without it:

```python
# src/ml/softmax.py
import math

def softmax(logits):
    m = max(logits)
    exps = [math.exp(x - m) for x in logits]
    return [round(e / sum(exps), 3) for e in exps]
```

## What you can type

| In a cell | What it does |
|---|---|
| `y = $ml.softmax(x)` | Runs `notebooks/ml/softmax.ipynb`. Opens it if it doesn't exist yet, or fails. |
| `$!ml.softmax(x)` | Opens it to change it. |
| `%arg temp` | Brings in a value from outside as one more input. |
| `%return y` | Saves, closes, and gives your call its answer. |
| `%return --stub 0` | The same, marked as a placeholder to fill in later. |
| `%revert` | Closes without saving. |

`%return` only saves what you actually ran: if a cell was edited since, it says so. `--rerun` runs everything from the top first, and `--force` saves anyway.

| In Python | What it does |
|---|---|
| `litlib.spec()` | Shows everything there is on one page: signatures, purpose, and what calls what. |
| `litlib.stubs()` | Lists the placeholders, so you can sketch a whole pipeline first. |
| `litlib.mock('ml.softmax', fn)` | Replaces a notebook inside a `with` block. |
| `litlib.use(litlib.callbacks.TypeCheckCB)` | Checks values against the types in the signature. |
| `litlib.publish()` | Checks and exports everything, and makes it installable with `pip`. |
| `litlib.docs()` | Writes a documentation site from your notebooks, for [fastship](https://ship.fast.ai). |

`litlib publish` and `litlib docs` work in the terminal too. Neither uploads anything: they print the commands that are left for you to run.

## Coming from 0.3

0.4 is a rewrite, and smaller. Two things change in a notebook:

- It starts with a note that has the signature in backticks: `` `(xs: list[float], factor: float = 2.0) -> list[float]` ``. To have it added, open the notebook with its inputs by name, `$!stats.scale(xs=[1.0], factor=2.0)`, and `%return`.
- `%return x -> T` is now `%return x`. The type is in the signature.

Run `litlib init` as well: it tells you which cells of an old `CRAFT.ipynb` to replace. Search, `$_litlib` commands and relative calls like `$.scale(x)` are gone. To stay on the old version, use `pip install "litlib<0.4"`.

## How it is made

litlib is written with itself. Its source is the notebooks in [`notebooks/litlib/`](https://github.com/jprothero/litlib/tree/main/notebooks/litlib), and a test checks that they give exactly the Python in `src/litlib/`. [How litlib was built](https://jprothero.github.io/litlib/story.html) goes through it piece by piece.

Bug reports, ideas and pull requests are welcome in the [issues](https://github.com/jprothero/litlib/issues). Licensed under the [Apache License 2.0](https://github.com/jprothero/litlib/blob/main/LICENSE).
