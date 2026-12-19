# Auto-exported by litlib from litlib.core._workspace_root — do not edit by hand

from __future__ import annotations

from pathlib import Path

def _workspace_root(root_dir: Path | str | None = None) -> Path:
    """The workspace a helper such as `stubs()` or `mock()` works on: `root_dir` if given, else the one the running `Runtime` was loaded for, which need not contain the current directory, else the nearest folder above it with a `notebooks/` (see `_find_root`)."""
    rt = _user_ns().get('__litlib__')
    if root_dir is not None:
        root = Path(root_dir)
    elif rt is not None:
        root = rt.root
    else:
        root = _find_root()
    return root

# Imported last, so that notebooks can call each other in any direction
from ._find_root import _find_root  # noqa: E402
from ._user_ns import _user_ns  # noqa: E402

__all__ = ['_workspace_root']
