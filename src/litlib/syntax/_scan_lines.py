# Auto-exported by litlib from litlib.syntax._scan_lines — do not edit by hand

from __future__ import annotations

from types import SimpleNamespace

def _scan_lines(source: str) -> list[tuple[str, SimpleNamespace | None]]:
    """Split a cell into `(line, directive)` pairs, where `directive` is what `_parse_directive` makes of that line, or `None` for ordinary code. A `%return` written inside a triple-quoted string is text, not a directive, so strings and comments are skipped the way `transform_source` skips them, and a `%%` cell has no directives at all. Anything that reads a cell line by line goes through here, so it always agrees with what ran."""
    lines = source.splitlines()
    text = '\n'.join(lines)
    found: list[SimpleNamespace | None] = [None] * len(lines)
    i = len(text) if text.lstrip().startswith('%%') else 0
    while i < len(text):
        at_line_start = i == 0 or text[i - 1] == '\n'
        if at_line_start and (d := _parse_directive(text, i)) is not None:
            found[text.count('\n', 0, i)] = d
            i = d.next_i
        elif (trivia := _scan_trivia(text, i)) is not None:
            i = trivia[1]
        else:
            i += 1
    result = list(zip(lines, found, strict=True))
    return result

# Imported last, so that notebooks can call each other in any direction
from ._parse_directive import _parse_directive  # noqa: E402
from ._scan_trivia import _scan_trivia  # noqa: E402

__all__ = ['_scan_lines']
