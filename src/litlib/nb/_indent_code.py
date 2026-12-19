# Auto-exported by litlib from litlib.nb._indent_code — do not edit by hand

from __future__ import annotations

def _indent_code(code: str) -> str:
    """Indent `code` by four spaces to make it a function body. Lines that start inside a multi-line string stay as they are, since spaces added there would change the string's value."""
    lines = code.split('\n')
    in_string: set[int] = set()
    i = 0
    while i < len(code):
        if (trivia := _scan_trivia(code, i)) is not None:
            first = code.count('\n', 0, i)
            in_string.update(range(first + 1, first + 1 + trivia[0].count('\n')))
            i = trivia[1]
        else:
            i += 1
    result = '\n'.join(line if n in in_string or not line.strip() else f"    {line}" for n, line in enumerate(lines))
    return result

# Imported last, so that notebooks can call each other in any direction
from ..syntax._scan_trivia import _scan_trivia  # noqa: E402

__all__ = ['_indent_code']
