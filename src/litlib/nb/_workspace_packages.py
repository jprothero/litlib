# Auto-exported by litlib from litlib.nb._workspace_packages — do not edit by hand

from __future__ import annotations

from pathlib import Path
from typing import Any

def _workspace_packages(root_dir: Path | str) -> tuple[list[str], list[str], dict[str, Any]]:
    """What a workspace has to share: its packages, the folders skipped, and the `_package_entries` of all packages together. A folder in `notebooks/` counts as a package when one of its public notebooks has a signature. Folders that start with `_` are neither, though a private notebook that a package calls is among the entries."""
    packages, skipped, entries = [], [], {}
    for folder in sorted((Path(root_dir) / 'notebooks').glob('*/')):
        if folder.is_dir() and not folder.name.startswith(('_', '.')):
            publics, found = _package_entries(folder.name, root_dir) if folder.name.isidentifier() else ([], {})
            if any(found[call_name].signed for call_name in publics):
                packages.append(folder.name)
                entries |= found
            else:
                skipped.append(folder.name)
    return packages, skipped, entries

# Imported last, so that notebooks can call each other in any direction
from ._package_entries import _package_entries  # noqa: E402

__all__ = ['_workspace_packages']
