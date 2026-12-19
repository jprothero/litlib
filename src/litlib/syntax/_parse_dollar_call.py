# Auto-exported by litlib from litlib.syntax._parse_dollar_call — do not edit by hand

from __future__ import annotations

import re
from types import SimpleNamespace

def _parse_dollar_call(text: str, i: int) -> SimpleNamespace | None:
    """Parse `$[!]pkg.fn(...)` starting at `i` into `(name, inner, is_edit, assign, arg_names, next_i)`, else `None`."""
    _NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
    _LHS_ASSIGN_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*$")
    n = len(text)
    j = i + 1
    is_edit = j < n and text[j] == '!'
    if is_edit:
        j += 1
    m = _NAME_RE.match(text, j)
    close = _find_close_paren(text, m.end()) if (m and m.end() < n and text[m.end()] == '(') else -1
    if close == -1:
        parsed = None
    else:
        assert m is not None
        line_start = text.rfind('\n', 0, i) + 1
        m_lhs = _LHS_ASSIGN_RE.match(text[line_start:i])
        inner = text[m.end() + 1 : close]
        parsed = SimpleNamespace(
            name=m.group(0),
            inner=inner,
            is_edit=is_edit,
            assign=m_lhs.group(1) if m_lhs else None,
            arg_names=_extract_arg_names(inner),
            next_i=close + 1,
        )
    return parsed

# Imported last, so that notebooks can call each other in any direction
from ._extract_arg_names import _extract_arg_names  # noqa: E402
from ._find_close_paren import _find_close_paren  # noqa: E402

__all__ = ['_parse_dollar_call']
