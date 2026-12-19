# Auto-exported by litlib from litlib.core._import_nb — do not edit by hand

from __future__ import annotations

import builtins
import importlib.util
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

def _import_nb(root_dir: Path, loaded: dict, name: str, globals: dict | None = None, locals: dict | None = None, fromlist: Sequence[str] = (), level: int = 0) -> Any:
    """What `import` does inside a notebook that runs in memory. `from ._scale import _scale` normally needs a file in `src/`. When there is only a notebook, that one is loaded instead, the way a `$` call would. Every other import is Python's own. `loaded` holds the in-memory notebooks of one call, so each runs once and two that call each other find one another."""
    mod = None
    full = importlib.util.resolve_name('.' * level + name, globals['__package__']) if level else name
    symbol = full.rpartition('.')[2]
    if symbol in (fromlist or ()):
        target = resolve_path(full, root_dir)
        if target.nb_path.is_file() and not target.py_path.is_file():
            mod = SimpleNamespace(**{symbol: _load_symbol(target, root_dir, loaded)})
    if mod is None:
        mod = builtins.__import__(name, globals, locals, fromlist, level)
    return mod

# Imported last, so that notebooks can call each other in any direction
from ._load_symbol import _load_symbol  # noqa: E402
from .resolve_path import resolve_path  # noqa: E402

__all__ = ['_import_nb']
