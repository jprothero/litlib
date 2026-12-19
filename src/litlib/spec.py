# Auto-exported by litlib from litlib.spec — do not edit by hand

from __future__ import annotations

import difflib
from pathlib import Path

def spec(name: str | None = None, private: bool = False, root_dir: Path | str | None = None) -> str:
    """
    Describe a workspace on one page: every notebook's signature, the first sentence of its Cell 0, what it calls, and whether it is still a stub.

    It is for whoever arrives without knowing the code, a person or an AI: enough to see what exists and how it fits together, at a small fraction of the length of the source. Nothing has to be kept up to date, because it is read from the saved notebooks each time you ask. Nothing is run or imported either. Changes in an open frame show up once you `%return` them.

    `spec()` covers the whole workspace and `spec('ml')` one package. `spec('ml.pipeline')` covers one notebook and the ones it calls directly, private ones included: what you need to know to work on it.

    Notebooks are grouped by package. In the calls, names from the same top-level package leave it out: under `ml.core`, `nb.read` means `ml.nb.read`. Nothing is dropped silently: a notebook that can't be exported is listed with the reason, and the last lines name those without a signature and count the private ones left out.

    ### Inputs
    - `name: str | None = None` — dotted name of a package or a notebook; everything by default.
    - `private: bool = False` — include private `_` notebooks too.
    - `root_dir: Path | str | None = None` — workspace root; defaults to the one litlib is running in, or else the nearest folder, from the current directory upward, that contains `notebooks/`.

    ### Output
    - `str` — Markdown, which a notebook displays rendered. `print` it for the plain text.
    """
    root = _workspace_root(root_dir)
    target = '' if name is None else resolve_path(name, root).call_name
    nbs = root / 'notebooks'
    paths = {}
    for path in nbs.rglob('*.ipynb'):
        parts = path.relative_to(nbs).with_suffix('').parts
        if not any(part.startswith('.') for part in parts):
            paths['.'.join(parts)] = path
    found = sorted((n for n in paths if not target or f"{n}.".startswith(f"{target}.")), key=lambda n: n.rpartition('.')[::2])
    if target and not found:
        known = {'.'.join(n.split('.')[:i + 1]) for n in paths for i in range(n.count('.') + 1)}
        close = difflib.get_close_matches(target, sorted(known), n=1)
        hint = f"; did you mean {close[0]}?" if close else ''
        raise FileNotFoundError(f"no notebook or package called {target} in {nbs}{hint}")
    if found == [target]:
        shown = list(dict.fromkeys([target, *_spec_entry(target, paths[target]).refs]))
        hidden = 0
    else:
        shown = [n for n in found if private or not any(part.startswith('_') for part in n[len(target):].split('.'))]
        hidden = len(found) - len(shown)
    tops = {n.split('.')[0] for n in paths}
    groups: dict[str, list[str]] = {}
    unsigned = []
    for n in shown:
        entry = _spec_entry(n, paths.get(n))
        if entry.title is None:
            unsigned.append(f"`{n}`")
            continue
        calls = []
        for ref in entry.refs:
            short = ref.removeprefix(f"{n.split('.')[0]}.")
            label = ref if short.split('.')[0] in tops else short
            calls.append(f"`{label}`" + ('' if ref in paths else ' (missing)'))
        line = f"- `{entry.title}`" + (' **(stub)**' if entry.stub else '')
        line += f": {entry.summary}" if entry.summary else ''
        line += f" *Calls* {', '.join(calls)}" if calls else ''
        line += f" **Can't be exported:** {entry.problem}" if entry.problem else ''
        groups.setdefault(n.rpartition('.')[0], []).append(line)
    blocks = [(f"**`{pkg}`**" if pkg else '**Top level**') + '\n\n' + '\n'.join(lines) for pkg, lines in groups.items()]
    if unsigned:
        blocks.append(f"Without a signature: {', '.join(unsigned)}")
    if hidden:
        blocks.append(f"*Private notebooks not shown: {hidden} (add them with `private=True`)*")
    result = _Markdown('\n\n'.join(blocks) or f"No notebooks in `{nbs.as_posix()}` yet.")
    return result

# Imported last, so that notebooks can call each other in any direction
from .core._Markdown import _Markdown  # noqa: E402
from .core._workspace_root import _workspace_root  # noqa: E402
from .core.resolve_path import resolve_path  # noqa: E402
from .nb._spec_entry import _spec_entry  # noqa: E402

__all__ = ['spec']
