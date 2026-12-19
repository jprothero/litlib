# Auto-exported by litlib from litlib.nb.export_package — do not edit by hand

from __future__ import annotations

from pathlib import Path

def export_package(name: str, root_dir: Path | str) -> list[Path]:
    """
    Export a whole package to plain Python in `src/`, and return the files that changed.

    Day to day, each `%return` exports its own notebook. This brings everything in step at once, which is what publishing needs, as well as a checkout whose notebooks changed outside a dialog. Every public notebook is exported, along with the private ones they call; a page of notes, with neither a signature nor a class of its own, is skipped.

    Nothing is touched unless the whole package can be exported: otherwise every broken notebook is named at once, including those that are only called.

    Modules left behind by a notebook that was deleted or renamed are removed, and so is the `__init__.py` of a subpackage with nothing left in it. Only exported files are ever removed or overwritten, never hand-written ones. Running it again changes nothing.

    ### Inputs
    - `name: str` — dotted name of a package, a folder in `notebooks/` (e.g. `ml`).
    - `root_dir: Path | str` — workspace root holding `notebooks/` and `src/`.

    ### Output
    - `list[Path]` — the files that were written or removed.
    """
    root = Path(root_dir).resolve()
    nbs, src = root / 'notebooks', root / 'src'
    target = resolve_path(name, root)
    publics, entries = _package_entries(target.call_name, root)
    broken = [f"- {n}: {entry.problem}" for n, entry in sorted(entries.items()) if entry.problem]
    if broken:
        raise ValueError('\n'.join([f"{target.call_name} can't be exported:", *broken]))
    out = target.py_path.with_suffix('')
    marker = '# Auto-exported by litlib'
    changed = []
    for path in out.rglob('*.py'):
        nb_path = nbs / path.relative_to(src).with_suffix('.ipynb')
        if path.name != '__init__.py' and not nb_path.is_file() and path.read_text(encoding='utf-8').startswith(marker):
            path.unlink()
            changed.append(path)
    for call_name in publics:
        changed += export_nb(call_name, root)
    for init in sorted(out.rglob('__init__.py'), key=lambda p: len(p.parts), reverse=True):
        pkg = init.parent
        in_use = any(p != init for p in pkg.glob('*.py')) or any(pkg.glob('*/__init__.py'))
        if in_use or not init.read_text(encoding='utf-8').startswith(marker):
            changed += _write_init(pkg, src)
        else:
            init.unlink()
            changed.append(init)
    result = list(dict.fromkeys(changed))
    return result

# Imported last, so that notebooks can call each other in any direction
from ..core.resolve_path import resolve_path  # noqa: E402
from ._package_entries import _package_entries  # noqa: E402
from ._write_init import _write_init  # noqa: E402
from .export_nb import export_nb  # noqa: E402

__all__ = ['export_package']
