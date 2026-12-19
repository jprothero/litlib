# Auto-exported by litlib from litlib.syntax._extract_arg_names — do not edit by hand

from __future__ import annotations

def _extract_arg_names(args_src: str) -> tuple[str, ...]:
    """Extract positional identifier names from a call argument string up to the first `k=v` keyword argument."""
    parts: list[str] = []
    start = 0
    depth = 0
    i = 0
    while i < len(args_src):
        if (trivia := _scan_trivia(args_src, i)) is not None:
            _, i = trivia
            continue
        ch = args_src[i]
        if ch in '([{':
            depth += 1
        elif ch in ')]}':
            depth -= 1
        elif ch == ',' and depth == 0:
            parts.append(args_src[start:i].strip())
            start = i + 1
        i += 1
    tail = args_src[start:].strip()
    if tail:
        parts.append(tail)
    names: list[str] = []
    for p in parts:
        if not p or p.startswith('*'):
            continue
        if '=' in p and not p.startswith(('==', '!=')) and p.split('=', 1)[0].strip().isidentifier():
            break
        cand = p.rsplit('.', 1)[-1].strip()
        names.append(cand if cand.isidentifier() else '')
    result = tuple(names) if any(names) else ()
    return result

# Imported last, so that notebooks can call each other in any direction
from ._scan_trivia import _scan_trivia  # noqa: E402

__all__ = ['_extract_arg_names']
