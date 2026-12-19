# Auto-exported by litlib from litlib.publish — do not edit by hand

from __future__ import annotations

from pathlib import Path

def publish(root_dir: Path | str | None = None) -> list[Path]:
    """
    Get a workspace ready to share: check it, export it, make it installable, and print the commands that are left.

    `src/` is plain Python already, so most of this is checking. It stops with a list of everything that is in the way: notebooks that are broken or still stubs, and calls to notebooks that don't exist. Until that list is empty, nothing is written. Then every package is exported, and imported in a fresh Python process, where nothing from your session can help it along.

    It covers the whole workspace, because packages that call each other only work together. Folders in `notebooks/` that start with `_` stay out unless something calls into them, and folders without a single signature are skipped, which is mentioned.

    A `pyproject.toml`, a `.gitignore` and a GitHub workflow are created if they don't exist. The dependencies come from the imports in `src/`. If you have a `pyproject.toml` already, it isn't changed, and you are told what is missing from it.

    Everything stays on this computer. Creating a repository, pushing and uploading are yours to do. Running it again changes nothing.

    ### Inputs
    - `root_dir: Path | str | None = None` — workspace root; defaults to the one litlib is running in, or else the nearest folder, from the current directory upward, that contains `notebooks/`.

    ### Output
    - `list[Path]` — the files that were written or removed.
    """
    root = _workspace_root(root_dir)
    nbs, src, pyproject = root / 'notebooks', root / 'src', root / 'pyproject.toml'
    packages, skipped, entries = _workspace_packages(root)
    if not packages:
        raise FileNotFoundError(f"nothing to publish: no package in {nbs} has a notebook with a signature")
    problems = []
    for call_name, entry in sorted(entries.items()):
        if entry.problem:
            problems.append(f"- {call_name}: {entry.problem}")
        elif entry.stub:
            problems.append(f"- {call_name}: it is still a stub")
        elif '.' not in call_name:
            problems.append(f"- {call_name}: it is outside any package, so it can't be installed; move it into one")
    declared = None
    if pyproject.is_file():
        try:
            declared = _declared_deps(pyproject)
        except ValueError as e:
            problems.append(f"- pyproject.toml: {e}")
    if problems:
        raise ValueError('\n'.join([f"{root.name} isn't ready to publish:", *problems]))
    changed = [path for package in packages for path in export_package(package, root)]
    broken = _check_imports(src, sorted({call_name.split('.')[0] for call_name in entries}))
    if broken:
        raise ImportError('\n'.join([f"{root.name} is exported, but importing it in a fresh Python fails:", *(f"- {problem}" for problem in broken)]))
    deps = _find_deps(src)
    known = sorted({dists[0] for dists in deps.values() if len(dists) == 1})
    unclear = [f"{name} ({' or '.join(dists) or 'not installed here'})" for name, dists in deps.items() if len(dists) != 1 and not (declared or set()) & {name.lower().replace('_', '-'), *dists}]
    undeclared = [dep for dep in known if dep not in declared] if declared is not None else []
    unchecked = pyproject.is_file() and declared is None
    created = _project_files(root, packages, known)
    for path, text in created.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
    lines = [f"{', '.join(packages)}: {f'{len(set(changed))} files changed in src/' if changed else 'src/ is up to date'}, and every module imports"]
    if skipped:
        lines.append(f"Skipped, without a notebook that has a signature: {', '.join(skipped)}")
    if created:
        lines.append(f"Created {', '.join(path.relative_to(root).as_posix() for path in created)}")
    if undeclared:
        lines.append(f"Missing from the dependencies in pyproject.toml: {', '.join(undeclared)}")
    if unclear:
        lines.append(f"Add to the dependencies in pyproject.toml yourself, under the right name: {', '.join(unclear)}")
    if unchecked:
        lines.append(f"pyproject.toml doesn't list dependencies under [project], so they weren't checked. The code uses: {', '.join(known) or 'none'}")
    rt = _user_ns().get('__litlib__')
    if rt is not None and rt.root == root and rt.frames:
        lines.append(f"Still open, so only what was last saved is included: {', '.join(frame.call_name for frame in rt.frames)}")
    shared = ['notebooks', 'src', 'tests', 'ship', 'CRAFT.ipynb', 'README.md', 'LICENSE', 'pyproject.toml', '.gitignore', '.github']
    steps = [
        ('pip install -e .', 'use it like any installed package; edits show up right away'),
        *([] if any((folder / '.git').exists() for folder in (root, *root.parents)) else [('git init', '')]),
        (f"git add {' '.join(name for name in shared if (root / name).exists())}", ''),
        ('git commit -m "Publish"', ''),
        ('git push', 'for a new repository: gh repo create --source . --private --push'),
        ('pip install build twine', 'the rest is for PyPI only'),
        ('python -m build', ''),
        ('python -m twine upload dist/*', 'public, and a version can never be replaced'),
    ]
    steps = [command + (why and f"  # {why}") for command, why in steps]
    lines += ['', f"Next, in {root}:", *(f"    {command}" for command in steps)]
    print('\n'.join(lines))
    return list(dict.fromkeys([*changed, *created]))

# Imported last, so that notebooks can call each other in any direction
from ._check_imports import _check_imports  # noqa: E402
from ._declared_deps import _declared_deps  # noqa: E402
from ._find_deps import _find_deps  # noqa: E402
from ._project_files import _project_files  # noqa: E402
from .core._user_ns import _user_ns  # noqa: E402
from .core._workspace_root import _workspace_root  # noqa: E402
from .nb._workspace_packages import _workspace_packages  # noqa: E402
from .nb.export_package import export_package  # noqa: E402

__all__ = ['publish']
