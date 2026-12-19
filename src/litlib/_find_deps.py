# Auto-exported by litlib from litlib._find_deps — do not edit by hand

from __future__ import annotations

import ast
import re
import sys
from importlib import metadata
from pathlib import Path

def _find_deps(src: Path) -> dict[str, list[str]]:
    """The third-party modules that the code in `src/` imports, each with the distributions that provide it here: `{'sklearn': ['scikit-learn']}`. Usually there is one. There is none if it isn't installed, and several for a shared name such as `google`. Imports inside functions count too."""
    used = set()
    for path in src.rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_bytes(), str(path))):
            if isinstance(node, ast.Import):
                used |= {alias.name.split('.')[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and not node.level:
                used.add(node.module.split('.')[0])
    own = {path.stem for path in src.iterdir()}
    providers = metadata.packages_distributions()
    deps = {name: sorted({re.sub(r'[-_.]+', '-', d).lower() for d in providers.get(name, [])}) for name in sorted(used - own - sys.stdlib_module_names)}
    return deps

__all__ = ['_find_deps']
