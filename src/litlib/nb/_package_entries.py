# Auto-exported by litlib from litlib.nb._package_entries — do not edit by hand

from __future__ import annotations

from pathlib import Path
from typing import Any

def _package_entries(name: str, root_dir: Path | str) -> tuple[list[str], dict[str, Any]]:
    """What exporting a package involves: its public notebooks, and a `_spec_entry` for each of them and for everything they call, in other packages too. Pages of notes are left out. An entry's `problem` also covers a hand-written `.py` file where its module would go, so a caller can refuse before writing anything."""
    root = Path(root_dir).resolve()
    nbs = root / 'notebooks'
    target = resolve_path(name, root)
    folder = target.nb_path.with_suffix('')
    if not folder.is_dir():
        raise FileNotFoundError(f"no package called {target.call_name} in {nbs}")
    entries = {}
    for path in folder.rglob('*.ipynb'):
        parts = path.relative_to(nbs).with_suffix('').parts
        if not any(part.startswith(('_', '.')) for part in parts):
            entry = _spec_entry('.'.join(parts), path)
            if entry.title is not None:
                entries['.'.join(parts)] = entry
    publics = sorted(entries)
    todo = [ref for entry in entries.values() for ref in entry.refs]
    while todo:
        if (ref := todo.pop()) not in entries:
            nb_path = resolve_path(ref, root).nb_path
            entries[ref] = _spec_entry(ref, nb_path if nb_path.is_file() else None)
            todo += entries[ref].refs
    for call_name, entry in entries.items():
        py_path = root.joinpath('src', *call_name.split('.')).with_suffix('.py')
        if not entry.problem and py_path.is_file() and not py_path.read_text(encoding='utf-8').startswith('# Auto-exported by litlib'):
            entry.problem = f"{py_path.relative_to(root).as_posix()} is hand-written, and would be overwritten"
    return publics, entries

# Imported last, so that notebooks can call each other in any direction
from ..core.resolve_path import resolve_path  # noqa: E402
from ._spec_entry import _spec_entry  # noqa: E402

__all__ = ['_package_entries']
