# Auto-exported by litlib from litlib.nb.export_nb — do not edit by hand

from __future__ import annotations

from pathlib import Path

def export_nb(call_name: str, root_dir: Path | str) -> list[Path]:
    """
    Export one notebook to plain Python in `src/`, and return the files that changed.

    Every `%return` on a public notebook ends here. The module is rendered from the notebook alone, written only when its content changed (so reloads track real edits), and never written over a hand-written `.py` file. Private `_` helpers it calls are exported along with it — that is the only way a private notebook reaches `src/` — as are public notebooks it calls that have no module yet (on a fresh checkout), and `__init__.py` is regenerated up the package tree.

    ### Inputs
    - `call_name: str` — root-absolute dotted name (e.g. `ml.softmax`).
    - `root_dir: Path | str` — workspace root holding `notebooks/` and `src/`.

    ### Output
    - `list[Path]` — the `.py` and `__init__.py` files that were written (unchanged files are left out).
    """
    todo = [resolve_path(call_name, root_dir)]
    done = {}
    changed = []
    while todo:
        target = todo.pop()
        if target.call_name in done:
            continue
        done[target.call_name] = target.py_path.parent
        py_src, refs = _render_py(read_nb(target.nb_path), target.call_name)
        old = target.py_path.read_text(encoding='utf-8') if target.py_path.is_file() else None
        if old is not None and not old.startswith('# Auto-exported by litlib'):
            raise FileExistsError(f"Refusing to overwrite hand-written {target.py_path}")
        if old != py_src:
            target.py_path.parent.mkdir(parents=True, exist_ok=True)
            target.py_path.write_text(py_src, encoding='utf-8', newline='\n')
            changed.append(target.py_path)
        for ref in refs:
            if (callee := resolve_path(ref, root_dir)).is_private or not callee.py_path.is_file():
                todo.append(callee)
    for folder in dict.fromkeys(done.values()):
        changed += _write_init(folder, Path(root_dir).resolve() / 'src')
    changed = list(dict.fromkeys(changed))
    return changed

# Imported last, so that notebooks can call each other in any direction
from ..core.resolve_path import resolve_path  # noqa: E402
from ._render_py import _render_py  # noqa: E402
from ._write_init import _write_init  # noqa: E402
from .read_nb import read_nb  # noqa: E402

__all__ = ['export_nb']
