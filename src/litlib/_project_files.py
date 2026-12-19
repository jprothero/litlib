# Auto-exported by litlib from litlib._project_files — do not edit by hand

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

def _project_files(root: Path, packages: list[str], deps: list[str]) -> dict[Path, str]:
    """The files an installable project needs and this one doesn't have yet, with their text: `pyproject.toml`, `.gitignore`, and a GitHub workflow unless there is one of any name. They are starting points that belong to you afterwards."""
    python = f"{sys.version_info.major}.{sys.version_info.minor}"
    name = packages[0] if len(packages) == 1 else re.sub(r'[^A-Za-z0-9]+', '-', root.name).strip('-') or packages[0]
    readme = 'readme = "README.md"\n' if (root / 'README.md').is_file() else ''
    dependencies = ''.join(f"    {json.dumps(dep)},\n" for dep in deps)
    pyproject = f'''[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "{name}"
version = "0.1.0"
{readme}requires-python = ">={python}"
dependencies = [
{dependencies}]

[tool.setuptools.packages.find]
where = ["src"]
'''
    workflow = f'''name: CI

on:
  push:
  pull_request:

permissions:
  contents: read

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "{python}"
      - name: Install
        run: pip install .
      - name: Import every package
        run: |
          for init in src/*/__init__.py; do
            python -c "import $(basename "$(dirname "$init")")"
          done
      - name: Run the tests
        if: hashFiles('tests/**/test_*.py') != ''
        run: |
          pip install pytest
          pytest -q
'''
    ignored = ['__pycache__/', '*.egg-info/', 'build/', 'dist/', '.venv/', '.pytest_cache/', '.ipynb_checkpoints/', '/ship/_docs/']
    files = {root / 'pyproject.toml': pyproject, root / '.gitignore': '\n'.join(ignored) + '\n'}
    workflows = root / '.github' / 'workflows'
    if not any(p.suffix in ('.yml', '.yaml') for p in workflows.glob('*')):
        files[workflows / 'ci.yml'] = workflow
    files = {path: text for path, text in files.items() if not path.exists()}
    return files

__all__ = ['_project_files']
