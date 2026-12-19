# Auto-exported by litlib from litlib.nb._write_init — do not edit by hand

from __future__ import annotations

from pathlib import Path

def _write_init(pkg_dir: Path, src_root: Path) -> list[Path]:
    """Regenerate `__init__.py` in `pkg_dir` and every parent package below `src_root` from the auto-exported modules on disk, returning the files that changed."""
    marker = '# Auto-exported by litlib'
    src = Path(src_root).resolve()
    pkg = Path(pkg_dir).resolve()
    changed = []
    while pkg != src and src in pkg.parents:
        mods = sorted(
            p.stem
            for p in pkg.glob('*.py')
            if not p.stem.startswith('_') and p.read_text(encoding='utf-8').startswith(marker)
        )
        subs = sorted(d.name for d in pkg.iterdir() if (d / '__init__.py').is_file())
        lines = [
            f"{marker} — do not edit by hand",
            '',
            *[f"from .{m} import {m}" for m in mods],
            *[f"from . import {s}" for s in subs],
            '',
            f"__all__ = {[*mods, *subs]!r}",
        ]
        text = '\n'.join(lines) + '\n'
        init = pkg / '__init__.py'
        old = init.read_text(encoding='utf-8') if init.is_file() else None
        if old != text and (old is None or old.startswith(marker)):
            init.write_text(text, encoding='utf-8', newline='\n')
            changed.append(init)
        pkg = pkg.parent
    return changed

__all__ = ['_write_init']
