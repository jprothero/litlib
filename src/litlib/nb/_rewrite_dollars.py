# Auto-exported by litlib from litlib.nb._rewrite_dollars — do not edit by hand

from __future__ import annotations

from collections.abc import Callable

def _rewrite_dollars(code: str, name_of: Callable[[str], str] | None = None) -> tuple[str, list[str]]:
    """Rewrite every `$[!]pkg.fn(...)` call in `code` to a plain `fn(...)` call (skipping strings and comments), returning `(rewritten, call_names)`. `name_of` picks the name each notebook is called by; by default, the last part of its dotted name."""
    out: list[str] = []
    refs: list[str] = []
    i = 0
    while i < len(code):
        if (trivia := _scan_trivia(code, i)) is not None:
            chunk, i = trivia
            out.append(chunk)
        elif code[i] == '$' and (call := _parse_dollar_call(code, i)) is not None:
            inner, inner_refs = _rewrite_dollars(call.inner, name_of)
            name = name_of(call.name) if name_of is not None else call.name.rsplit('.', 1)[-1]
            out.append(f"{name}({inner})")
            refs += [call.name, *inner_refs]
            i = call.next_i
        else:
            out.append(code[i])
            i += 1
    result = (''.join(out), refs)
    return result

# Imported last, so that notebooks can call each other in any direction
from ..syntax._parse_dollar_call import _parse_dollar_call  # noqa: E402
from ..syntax._scan_trivia import _scan_trivia  # noqa: E402

__all__ = ['_rewrite_dollars']
