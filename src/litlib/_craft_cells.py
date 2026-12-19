# Auto-exported by litlib from litlib._craft_cells — do not edit by hand

from __future__ import annotations

def _craft_cells() -> list[dict]:
    """The two cells of a new workspace's `CRAFT.ipynb`: one that loads litlib and imports it, so that `litlib.spec()` works right away, and a pinned guide to working with it. The guide is part of every AI prompt in the workspace, so it is kept to about 2,000 characters."""
    guide = '''
# Working with litlib

One dialog, many small notebooks: `$pkg.fn(x)` runs `notebooks/pkg/fn.ipynb`, and each `%return` also exports it to plain Python in `src/`.

## Frames
- `y = $pkg.fn(x)` runs it. If it doesn't exist yet, or fails, it opens right here between `↳` and `↰`, with only its inputs in scope. `$!pkg.fn(x)` opens it to edit.
- `%arg name` pulls in a value from outside, `%return value` saves and closes, `%revert` closes without saving. Edit the signature in the `↳` line. A reopened notebook already has its `%return`: change that one.
- `%return --rerun` runs the frame from the top first, `--force` skips the checks, `--stub` marks a placeholder.

## How we work
- **Orient first.** `litlib.spec()`, `spec('pkg')` or `spec('pkg.fn')` shows signatures, purpose and calls. Read that before opening notebooks.
- **One notebook, one small function or class**, about 15–60 lines. Split larger ones with `$` rather than inner functions, and start internal helpers with `_`. Explain each step in Markdown.
- **Cell 0 is the source of truth:** the signature in backticks, then briefly why it exists.
- **Breadth-first or depth-first.** Sketch the whole pipeline with `%return --stub <placeholder>` so it runs, then fill in each stub with `$!` (`litlib.stubs()` lists them). Or finish one notebook at a time, trying every cell on real values.
- **A person decides.** The AI proposes the next small cell and says why. The person runs `%arg`, `%return`, `%revert` and any `$` call that opens a frame.

## Also
- `with litlib.mock('pkg.fn', fn):` replaces a notebook for one block.
- `litlib.use(litlib.callbacks.TypeCheckCB)` checks values against Cell 0's types.
- `litlib.publish()` checks and exports everything and makes it installable. `litlib.docs()` writes a documentation site from Cell 0. Pushing and uploading stay with the person.
'''.strip()
    cells = [
        {'msg_type': 'code', 'content': 'import litlib\n%load_ext litlib', 'skipped': 1, 'i_collapsed': 1, 'o_collapsed': 1},
        {'msg_type': 'note', 'content': guide, 'pinned': 1},
    ]
    return cells

__all__ = ['_craft_cells']
