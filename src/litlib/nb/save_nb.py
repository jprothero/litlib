# Auto-exported by litlib from litlib.nb.save_nb — do not edit by hand

from __future__ import annotations

import json
from pathlib import Path

def save_nb(messages: list[dict], nb_path: Path) -> Path:
    """
    Write SolveIt dialog messages to a git-clean `.ipynb` using only the standard library `json` module.

    Every `%return` saves its frame through here, so a notebook on disk must never churn in git: cell IDs are deterministic (`c000`, `c001`, …), code outputs and execution counts are dropped, and the JSON layout matches `nbformat` byte-for-byte (sorted keys, 1-space indent, `source` as a list of lines, trailing newline). Notebooks written here and notebooks written by Jupyter diff cleanly against each other.

    Messages are saved exactly as given — deciding which cells belong to a frame is the caller's job.

    ### Inputs
    - `messages: list[dict]` — SolveIt messages: `content`, `msg_type` (`code` / `note` / `prompt`), optional AI `output`, and flags such as `exported` / `skipped` / `pinned`.
    - `nb_path: Path` — destination `.ipynb` (parent folders are created).

    ### Output
    - `Path` — `nb_path`, after writing.
    """
    cells = []
    for msg in messages:
        if (cell := _clean_cell(msg, f"c{len(cells):03d}")) is not None:
            cells.append(cell)
    nb = {'cells': cells, 'metadata': {'litlib': {'version': 1}}, 'nbformat': 4, 'nbformat_minor': 5}
    text = json.dumps(nb, indent=1, sort_keys=True, ensure_ascii=False) + '\n'
    nb_path = Path(nb_path)
    nb_path.parent.mkdir(parents=True, exist_ok=True)
    nb_path.write_text(text, encoding='utf-8', newline='\n')
    return nb_path

# Imported last, so that notebooks can call each other in any direction
from ._clean_cell import _clean_cell  # noqa: E402

__all__ = ['save_nb']
