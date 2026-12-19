# Auto-exported by litlib from litlib.syntax._scan_trivia — do not edit by hand

from __future__ import annotations

def _scan_trivia(text: str, i: int) -> tuple[str, int] | None:
    """Return `(chunk, next_i)` if `i` starts a Python string literal or `#` comment, else `None`."""
    ch = text[i]
    if ch == '#':
        nl = text.find('\n', i)
        j = len(text) if nl == -1 else nl
        trivia = (text[i:j], j)
    elif ch in ("'", '"'):
        quote = ch * 3 if text.startswith(ch * 3, i) else ch
        j = i + len(quote)
        while j < len(text) and not text.startswith(quote, j) and (len(quote) == 3 or text[j] != '\n'):
            j += 2 if text[j] == '\\' else 1
        if text.startswith(quote, j):
            j += len(quote)
        j = min(j, len(text))
        trivia = (text[i:j], j)
    else:
        trivia = None
    return trivia

__all__ = ['_scan_trivia']
