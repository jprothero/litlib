# Auto-exported by litlib from litlib.nb._strip_flags — do not edit by hand

from __future__ import annotations

def _strip_flags(messages: list[dict]) -> list[dict]:
    """Take the one-time flags, `--force` and `--rerun`, off every `%return` line (`%return --force probs` → `%return probs`), so they apply to the `%return` that was run and are never saved: a saved `--force` would quietly skip the check again on every later `$!`. `--stub` stays, because it describes the notebook: its value is still a placeholder."""
    result = []
    for m in messages:
        pairs = _scan_lines(m.get('content', ''))
        if any(d is not None and {'force', 'rerun'} & {*d.flags} for _, d in pairs):
            lines = [f"{d.indent}%return {'--stub ' if 'stub' in d.flags else ''}{d.expr}".rstrip() if d is not None and d.flags else line for line, d in pairs]
            m = {**m, 'content': '\n'.join(lines)}
        result.append(m)
    return result

# Imported last, so that notebooks can call each other in any direction
from ..syntax._scan_lines import _scan_lines  # noqa: E402

__all__ = ['_strip_flags']
