# Auto-exported by litlib from litlib.stubs — do not edit by hand

from __future__ import annotations

from pathlib import Path

def stubs(root_dir: Path | str | None = None) -> list[str]:
    """
    List the notebooks that are still stubs: the to-do list for a pipeline sketched from the top down.

    While sketching, end a helper you haven't written yet with `%return --stub <placeholder>`. It is exported and called like any other notebook, so the whole pipeline runs end to end on placeholder values, and the mark stays in the saved `%return` line, where it shows in the cell and in git diffs. To finish one, reopen it with `$!`, write the real code, and `%return` without `--stub`; it then drops off this list. An empty list means nothing is still faked.

    Only the notebooks' text is read — nothing is run or imported. The `%return` that counts is the one the exporter uses, the last in the notebook, leaving out skipped cells. A `%return --stub` inside a string or a comment is just text.

    ### Inputs
    - `root_dir: Path | str | None = None` — workspace root; defaults to the one litlib is running in, or else the nearest folder, from the current directory upward, that contains `notebooks/`.

    ### Output
    - `list[str]` — dotted names, sorted, private `_` helpers included (e.g. `['ml._scale', 'ml.softmax']`).
    """
    nbs = _workspace_root(root_dir) / 'notebooks'
    names = []
    for path in nbs.rglob('*.ipynb'):
        parts = path.relative_to(nbs).with_suffix('').parts
        if any(part.startswith('.') for part in parts):
            continue
        if _is_stub(read_nb(path)):
            names.append('.'.join(parts))
    names.sort()
    return names

# Imported last, so that notebooks can call each other in any direction
from .core._workspace_root import _workspace_root  # noqa: E402
from .nb._is_stub import _is_stub  # noqa: E402
from .nb.read_nb import read_nb  # noqa: E402

__all__ = ['stubs']
