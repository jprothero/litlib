# Auto-exported by litlib from litlib.syntax._parse_directive — do not edit by hand

from __future__ import annotations

import ast
import re
from types import SimpleNamespace

def _parse_directive(text: str, i: int) -> SimpleNamespace | None:
    """Classify a line starting at `i` as `!shell`, `%revert`, `%arg`, or `%return` (`SimpleNamespace(kind, indent, expr, flags, raw, next_i)`), else `None`. An `%arg name[: Type][= default]` line also carries `name`, `annotation` and `default` (source text, or `None`), read with `ast` as the annotated assignment it looks like; `name` is `None` when the line isn't one. A `%return` may carry flags (`--force`, `--rerun`, `--stub`) before or after its value — `%return --force probs` or `%return probs --force` — which are taken off `expr` into `flags`, so every reader of the line (the transformer, the exporter) sees the same value. Only known words count: a leading flag must be followed by a space or the end of the line, a trailing one preceded by a space, so `%return --x` still returns `x`."""
    _RETURN_RE = re.compile(r"^(\s*)%return(?:\s+(.*))?$")
    _REVERT_RE = re.compile(r"^(\s*)%revert\s*$")
    _ARG_RE = re.compile(r"^(\s*)%arg(?:\s+(.*))?$")
    _FLAG_RE = re.compile(r"--(force|rerun|stub)(?:\s+|$)")
    _TRAIL_RE = re.compile(r"\s--(force|rerun|stub)\s*$")
    nl = text.find('\n', i)
    line_end = len(text) if nl == -1 else nl
    line = text[i:line_end]
    if line.lstrip().startswith('!'):
        directive = SimpleNamespace(kind='shell', indent='', expr='', flags=(), raw=line, next_i=line_end)
    elif (m_rev := _REVERT_RE.match(line)) is not None:
        directive = SimpleNamespace(kind='revert', indent=m_rev.group(1), expr='', flags=(), raw=line, next_i=line_end)
    elif (m_arg := _ARG_RE.match(line)) is not None:
        spec = (m_arg.group(2) or '').strip()
        try:
            body = ast.parse(spec).body
        except SyntaxError:
            body = []
        node = body[0] if len(body) == 1 else None
        if isinstance(node, ast.AnnAssign):
            target, ann, value = node.target, node.annotation, node.value
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, ann, value = node.targets[0], None, node.value
        else:
            target, ann, value = (node.value if isinstance(node, ast.Expr) else None), None, None
        named = isinstance(target, ast.Name)
        directive = SimpleNamespace(
            kind='arg',
            indent=m_arg.group(1),
            expr=spec,
            flags=(),
            raw=line,
            next_i=line_end,
            name=target.id if named else None,
            annotation=ast.get_source_segment(spec, ann) if named and ann is not None else None,
            default=ast.get_source_segment(spec, value) if named and value is not None else None,
        )
    elif (m_ret := _RETURN_RE.match(line)) is not None:
        expr, flags = (m_ret.group(2) or '').strip(), []
        while (m_flag := _FLAG_RE.match(expr)) is not None:
            flags.append(m_flag.group(1))
            expr = expr[m_flag.end():]
        while (m_flag := _TRAIL_RE.search(expr)) is not None:
            flags.insert(0, m_flag.group(1))
            expr = expr[: m_flag.start()].rstrip()
        directive = SimpleNamespace(
            kind='return',
            indent=m_ret.group(1),
            expr=expr,
            flags=tuple(flags),
            raw=line,
            next_i=line_end,
        )
    else:
        directive = None
    return directive

__all__ = ['_parse_directive']
