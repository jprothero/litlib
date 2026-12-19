# Auto-exported by litlib from litlib.core._load_symbol — do not edit by hand

from __future__ import annotations

import builtins
import importlib
import linecache
from pathlib import Path
from types import ModuleType
from typing import Any

def _load_symbol(target: Any, root_dir: Path, loaded: dict | None = None) -> Any:
    """Return the callable behind a resolved `$` name: imported from `src/` for a public notebook (exporting it first on a fresh checkout), or rendered and run in memory for a private `_` notebook that no public notebook has pulled into `src/` (a private helper already in `src/` is imported like any other module). The notebooks it calls load the same way, through `_import_nb`, which passes on `loaded`, the ones in memory so far. An in-memory notebook's source is registered with `linecache` under its `.ipynb` path, so tracebacks through it show real lines."""
    if target.is_private and not target.py_path.is_file():
        loaded = {} if loaded is None else loaded
        if target.call_name not in loaded:
            py_src, _ = _render_py(read_nb(target.nb_path), target.call_name)
            mod = loaded[target.call_name] = ModuleType(target.module_name)
            mod.__package__ = target.module_name.rpartition('.')[0]
            mod.__builtins__ = {**vars(builtins), '__import__': lambda *args, **kwargs: _import_nb(root_dir, loaded, *args, **kwargs)}
            linecache.cache[str(target.nb_path)] = (len(py_src), None, py_src.splitlines(keepends=True), str(target.nb_path))
            exec(compile(py_src, str(target.nb_path), 'exec'), mod.__dict__)
        symbol = getattr(loaded[target.call_name], target.symbol_name)
    else:
        if not target.py_path.is_file():
            export_nb(target.call_name, root_dir)
            importlib.invalidate_caches()
        symbol = getattr(importlib.import_module(target.module_name), target.symbol_name)
    return symbol

# Imported last, so that notebooks can call each other in any direction
from ..nb._render_py import _render_py  # noqa: E402
from ..nb.export_nb import export_nb  # noqa: E402
from ..nb.read_nb import read_nb  # noqa: E402
from ._import_nb import _import_nb  # noqa: E402

__all__ = ['_load_symbol']
