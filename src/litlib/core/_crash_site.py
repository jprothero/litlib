# Auto-exported by litlib from litlib.core._crash_site — do not edit by hand

from __future__ import annotations

import linecache
from pathlib import Path

def _crash_site(exc: BaseException, root_dir: Path) -> tuple[str, str, dict] | None:
    """
    Find where in the notebooks an exception really happened: `(call_name, line, names)` for the deepest traceback frame that belongs to a notebook, or `None` when no notebook code was involved (say, a wrong argument count at the call itself).

    A frame belongs to a notebook when its file is a module under `src/` (other than an `__init__.py`), or a private notebook's `.ipynb`, which is how in-memory notebooks are compiled. `names` is what `%debug` would show at the crash: the module's globals (its imports and the helpers it calls), overlaid with the failing function's locals. A comprehension or an inner function that fails has a frame of its own, with little in it, so the locals of the function around it are added, and win where both use a name: they are what the cells need to run again. Python's own `__dunder__` names and the `annotations` future flag are left out, so seeding a frame with them can never clobber IPython's `__name__` or `__builtins__`.
    """
    src, nbs = (Path(root_dir) / 'src').resolve(), (Path(root_dir) / 'notebooks').resolve()
    sites = []
    tb = exc.__traceback__
    while tb is not None:
        path = Path(tb.tb_frame.f_code.co_filename).resolve()
        if path.suffix == '.py' and path.name != '__init__.py' and path.is_relative_to(src):
            sites.append(('.'.join(path.relative_to(src).with_suffix('').parts), tb))
        elif path.suffix == '.ipynb' and path.is_relative_to(nbs):
            sites.append(('.'.join(path.relative_to(nbs).with_suffix('').parts), tb))
        tb = tb.tb_next
    result = None
    if sites:
        call_name, tb = sites[-1]
        f = tb.tb_frame
        names = {k: v for k, v in f.f_globals.items() if not (k.startswith('__') and k.endswith('__')) and k != 'annotations'}
        names.pop(call_name.rsplit('.', 1)[-1], None)
        scope = f.f_code.co_qualname
        for _, outer_tb in reversed(sites):
            outer = outer_tb.tb_frame
            name = outer.f_code.co_qualname
            if outer is f or (outer.f_code.co_filename == f.f_code.co_filename and scope.startswith(f"{name}.<locals>.")):
                names.update((k, v) for k, v in outer.f_locals.items() if k.isidentifier())
                scope = name
        result = (call_name, linecache.getline(f.f_code.co_filename, tb.tb_lineno).strip(), names)
    return result

__all__ = ['_crash_site']
