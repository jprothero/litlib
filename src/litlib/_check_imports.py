# Auto-exported by litlib from litlib._check_imports — do not edit by hand

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

def _check_imports(src: Path, packages: list[str]) -> list[str]:
    """
    Import every exported module of these packages the way a new user would, and return what went wrong, one line per package that fails. It catches what reading the code can't: a real import circle, a file or a setting that only exists in your session.

    Each top-level package is imported first in a process of its own. That covers every starting point, because importing any module inside a package runs the package's `__init__.py` first, and that imports the rest. So the number of processes is the number of packages, not of modules, and up to four run side by side.
    """
    script = '''
import importlib, json, os, sys, traceback
from pathlib import Path
src, package = Path(sys.argv[1]), sys.argv[2]
sys.path[0] = str(src)
names = [package]
for path in sorted((src / package).rglob('*.py')):
    if path.name != '__init__.py' and path.read_text(encoding='utf-8').startswith('# Auto-exported by litlib'):
        names.append('.'.join(path.relative_to(src).with_suffix('').parts))
problem = None
for name in names:
    try:
        importlib.import_module(name)
    except BaseException as e:
        files = [Path(frame.filename) for frame in traceback.extract_tb(e.__traceback__)]
        inside = [p.relative_to(src).with_suffix('').parts for p in files if p.is_relative_to(src) and p.name != '__init__.py']
        problem = f"{'.'.join(inside[-1]) if inside else name}: {type(e).__name__}: {e}"
        break
print('\\n@litlib ' + json.dumps(problem), flush=True)
os._exit(0)
'''
    problems = []
    for i in range(0, len(packages), 4):
        batch = [
            subprocess.Popen(
                [sys.executable, '-c', script, str(src), package], cwd=src.parent, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
            )
            for package in packages[i:i + 4]
        ]
        try:
            for package, process in zip(packages[i:i + 4], batch, strict=True):
                out, err = process.communicate()
                report = next((line for line in out.splitlines() if line.startswith('@litlib ')), None)
                if report is None:
                    last = err.strip().splitlines()[-1:]
                    problems.append(': '.join([f"{package}: Python stopped while importing it (exit code {process.returncode})", *last]))
                elif (problem := json.loads(report.removeprefix('@litlib '))) is not None:
                    problems.append(problem)
        finally:
            for process in batch:
                process.kill()
    return list(dict.fromkeys(problems))

__all__ = ['_check_imports']
