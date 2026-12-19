# Auto-exported by litlib from litlib._declared_deps — do not edit by hand

from __future__ import annotations

import re
import tomllib
from pathlib import Path

def _declared_deps(pyproject: Path) -> set[str] | None:
    """The distributions a `pyproject.toml` names in `[project]`, optional ones included, spelled the way PyPI compares them (`Foo_Bar` is `foo-bar`). `None` if it doesn't list its dependencies there, as with Poetry's own table or `dynamic`. A file that isn't valid TOML raises a `ValueError`."""
    project = tomllib.loads(pyproject.read_text(encoding='utf-8')).get('project')
    declared = None
    if project is not None and 'dependencies' not in project.get('dynamic', []):
        reqs = [*project.get('dependencies', []), *(r for extra in project.get('optional-dependencies', {}).values() for r in extra)]
        declared = {re.sub(r'[-_.]+', '-', re.match(r'[\w.-]*', r.strip())[0]).lower() for r in reqs}
    return declared

__all__ = ['_declared_deps']
