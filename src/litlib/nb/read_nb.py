# Auto-exported by litlib from litlib.nb.read_nb — do not edit by hand

from __future__ import annotations

import json
from pathlib import Path

def read_nb(nb_path: Path) -> list[dict]:
    """
    Read an `.ipynb` back into SolveIt messages — the inverse of `save_nb`, using only the standard library `json` module.

    Reopening a notebook inline with `$!` and exporting it to `src/` both start here. Code cells come back as `code` messages and markdown cells as `note` (or `prompt` when SolveIt marked them); code outputs are ignored. Because only the SolveIt metadata `save_nb` writes is carried over, `save_nb(read_nb(p), p)` leaves a clean notebook byte-for-byte unchanged.

    ### Inputs
    - `nb_path: Path` — `.ipynb` file to read.

    ### Output
    - `list[dict]` — one message per cell: `content` and `msg_type`, plus `output` and flags (`exported`, `skipped`, `pinned`, …) only when set.
    """
    nb = json.loads(Path(nb_path).read_text(encoding='utf-8'))
    messages = []
    for cell in nb['cells']:
        source = cell.get('source', '')
        si = cell.get('metadata', {}).get('solveit', {})
        messages.append({
            'content': source if isinstance(source, str) else ''.join(source),
            'msg_type': si.get('msg_type') or ('code' if cell['cell_type'] == 'code' else 'note'),
            **{k: v for k, v in si.items() if k != 'msg_type'},
        })
    return messages

__all__ = ['read_nb']
