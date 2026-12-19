# Auto-exported by litlib from litlib.syntax._find_close_paren — do not edit by hand

from __future__ import annotations

def _find_close_paren(text: str, open_idx: int) -> int:
    """Find the closing `)` matching `(` at `open_idx`, ignoring brackets inside strings and `#` comments (or `-1`)."""
    depth = 1
    i = open_idx + 1
    close_idx = -1
    while i < len(text) and depth > 0:
        if (trivia := _scan_trivia(text, i)) is not None:
            _, i = trivia
            continue
        ch = text[i]
        if ch in '([{':
            depth += 1
        elif ch in ')]}':
            depth -= 1
            if depth == 0:
                close_idx = i
                break
        i += 1
    return close_idx

# Imported last, so that notebooks can call each other in any direction
from ._scan_trivia import _scan_trivia  # noqa: E402

__all__ = ['_find_close_paren']
