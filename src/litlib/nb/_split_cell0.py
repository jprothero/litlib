# Auto-exported by litlib from litlib.nb._split_cell0 — do not edit by hand

from __future__ import annotations

def _split_cell0(messages: list[dict]) -> tuple[str | None, str]:
    """Split a notebook's Cell 0 note into `(sig, doc)`: its leading backticked signature line (or `None`) and the rest as the docstring text."""
    cell0 = messages[0]['content'] if messages and messages[0].get('msg_type') == 'note' else ''
    lines = cell0.strip().splitlines()
    sig = None
    if lines and lines[0].startswith('`(') and lines[0].endswith('`'):
        sig = lines.pop(0)[1:-1]
    result = (sig, '\n'.join(lines).strip())
    return result

__all__ = ['_split_cell0']
