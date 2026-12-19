# Auto-exported by litlib from litlib.core._refresh_modules — do not edit by hand

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

def _refresh_modules(changed: list[Path], src_root: Path, user_ns: dict) -> list[str]:
    """Reload each changed module that is already imported, then swap every stale reference to its old symbol — in all loaded modules and in `user_ns` — for the new one, returning the reloaded module names."""
    src = Path(src_root).resolve()
    importlib.invalidate_caches()
    swaps = []
    reloaded = []
    for path in sorted(map(Path, changed), key=lambda p: (-len(p.parts), p.name == '__init__.py')):
        parts = path.resolve().relative_to(src).with_suffix('').parts
        name = '.'.join(parts[:-1] if parts[-1] == '__init__' else parts)
        if (mod := sys.modules.get(name)) is not None:
            old = getattr(mod, parts[-1], None)
            Path(importlib.util.cache_from_source(str(path))).unlink(missing_ok=True)
            importlib.reload(mod)
            new = getattr(mod, parts[-1], None)
            if old is not None and new is not old:
                swaps.append((old, new))
            reloaded.append(name)
    if swaps:
        _swap_refs(swaps, user_ns)
    return reloaded

# Imported last, so that notebooks can call each other in any direction
from ._swap_refs import _swap_refs  # noqa: E402

__all__ = ['_refresh_modules']
