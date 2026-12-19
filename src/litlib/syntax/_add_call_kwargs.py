# Auto-exported by litlib from litlib.syntax._add_call_kwargs — do not edit by hand

from __future__ import annotations

import re

def _add_call_kwargs(source: str, call_name: str, names: list[str]) -> str:
    """Pass `names` by keyword (`secret=secret`) in every `$` call to `call_name` in a cell's source, skipping a name a call already passes by keyword. Calls are patched from the last closing parenthesis back, so a call nested in another call's arguments keeps its place."""
    calls, k = [], source.find('$')
    while k != -1:
        if (call := _parse_dollar_call(source, k)) is not None and call.name == call_name:
            calls.append(call)
        k = source.find('$', k + 1)
    result = source
    for call in sorted(calls, key=lambda c: c.next_i, reverse=True):
        missing = [n for n in names if not re.search(rf"(?<![\w.]){re.escape(n)}\s*=(?!=)", call.inner)]
        if missing:
            inner = call.inner.rstrip()
            at = call.next_i - 1 - (len(call.inner) - len(inner))
            sep = '' if not inner.strip() or inner.endswith(',') else ', '
            result = result[:at] + sep + ', '.join(f"{n}={n}" for n in missing) + result[at:]
    return result

# Imported last, so that notebooks can call each other in any direction
from ._parse_dollar_call import _parse_dollar_call  # noqa: E402

__all__ = ['_add_call_kwargs']
