# Auto-exported by litlib from litlib.init — do not edit by hand

from __future__ import annotations

from pathlib import Path

def init(root_dir: Path | str = '.') -> list[Path]:
    """
    Start a workspace: create `notebooks/`, and a `CRAFT.ipynb` that loads litlib and tells the AI how to work with it.

    litlib works without this, but then the folder you happen to be in becomes the workspace. With a `notebooks/` at the top of the project, every dialog below it finds the same one.

    Nothing that exists is changed. If there is a `CRAFT.ipynb` that doesn't load litlib, the two cells to add to it are printed instead. They are also printed if litlib 0.3 made it, because its guide teaches the AI commands that no longer exist. A message also says so when the new workspace is inside another one, and when the running session keeps working in a different one. Running it again does nothing.

    ### Inputs
    - `root_dir: Path | str = '.'` — the top folder of the project; created if needed.

    ### Output
    - `list[Path]` — what was created.
    """
    root = Path(root_dir).resolve()
    nbs, craft = root / 'notebooks', root / 'CRAFT.ipynb'
    setup, guide = _craft_cells()
    created = []
    if not nbs.is_dir():
        nbs.mkdir(parents=True)
        created.append(nbs)
        outer = next((p for p in root.parents if (p / 'notebooks').is_dir()), None)
        if outer is not None:
            print(f"litlib: {root} is inside another workspace, {outer}, and separate from it. If you meant that one, delete {nbs}")
    if not craft.exists():
        created.append(save_nb([setup, guide], craft))
    else:
        text = craft.read_text(encoding='utf-8')
        todo = '' if '%load_ext litlib' in text else 'To use litlib there, add'
        if '# managed by litlib' in text or '$_litlib.' in text:
            todo = 'It is from litlib 0.3, and its guide no longer applies. Replace its litlib cells with'
        if todo:
            print(f"litlib: {craft} was left as it is. {todo} a code cell:\n\n{setup['content']}\n\nand a note:\n\n{guide['content']}")
    rt = _user_ns().get('__litlib__')
    if rt is not None and rt.root != root:
        print(f"litlib: this session still works in {rt.root}. Run `%reload_ext litlib` in {root} or below it to switch")
    return created

# Imported last, so that notebooks can call each other in any direction
from ._craft_cells import _craft_cells  # noqa: E402
from .core._user_ns import _user_ns  # noqa: E402
from .nb.save_nb import save_nb  # noqa: E402

__all__ = ['init']
