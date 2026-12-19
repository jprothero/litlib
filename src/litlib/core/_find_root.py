# Auto-exported by litlib from litlib.core._find_root — do not edit by hand

from __future__ import annotations

from pathlib import Path

def _find_root() -> Path:
    """The workspace root: the nearest folder, from the current directory upward, that contains `notebooks/`, or the current directory itself when there is none yet."""
    here = Path.cwd()
    root = next((p for p in (here, *here.parents) if (p / 'notebooks').is_dir()), here)
    return root

__all__ = ['_find_root']
