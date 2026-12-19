# Auto-exported by litlib from litlib.nb._locate_line — do not edit by hand

from __future__ import annotations

import re

def _locate_line(messages: list[dict], line: str) -> tuple[int, int] | None:
    """
    Find the cell a line of an exported module came from: `(message index, 1-based line in that cell)`, or `None`.

    Export moves lines around (imports are hoisted, the body is wrapped in a `def`), so line numbers in `src/` do not map back to cells. The text does: each code cell's lines are rewritten the way the exporter rewrites `$` calls and compared with the module line, with `%return x` standing for `return x`, and any alias the exporter gave a called notebook (`_total` for `$ml.total`) accepted for its name. The first match wins; failing that, the `%return` line is the best guess.
    """
    target = line.strip()
    alt = f"%return {target.removeprefix('return').strip()}".strip() if target.split(' ')[0] == 'return' else None
    result = fallback = None
    for i, m in enumerate(messages):
        if (m.get('msg_type') or 'code') != 'code':
            continue
        for n, raw in enumerate(m['content'].splitlines(), 1):
            text = _rewrite_dollars(raw, lambda ref: f"__litlib__{ref.rsplit('.', 1)[-1]}")[0].strip()
            pattern = re.compile(re.escape(text).replace('__litlib__', r'\w*'))
            if result is None and target and any(pattern.fullmatch(t) for t in (target, alt) if t):
                result = (i, n)
            if text.split(' ')[0] == '%return':
                fallback = (i, n)
    result = result or fallback
    return result

# Imported last, so that notebooks can call each other in any direction
from ._rewrite_dollars import _rewrite_dollars  # noqa: E402

__all__ = ['_locate_line']
