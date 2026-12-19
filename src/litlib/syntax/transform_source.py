# Auto-exported by litlib from litlib.syntax.transform_source — do not edit by hand

from __future__ import annotations

def transform_source(source: str) -> str:
    """
    Minimal token-safe syntax rewriter that turns `$` calls and `%return` / `%revert` lines into valid Python before IPython compiles a cell.

    Rewrites the 4 core forms (including multi-line and nested calls):
    - `$ml.softmax(logits)` → `__litlib__.call('ml.softmax', logits, _arg_names=('logits',))`
    - `probs = $ml.softmax(logits)` → same, plus `_assign='probs'`
    - `$!ml.softmax(logits)` → same, plus `_edit=True`
    - `%return expr` / `%revert` → `await __litlib__.emit(expr)` / `await __litlib__.revert()` (always top-level lines, where IPython accepts `await`, so SolveIt's async dialog API can be awaited); `%return --force expr` → `await __litlib__.emit(expr, _flags=('force',))`; `%return --rerun expr` → `await __litlib__.emit(None, _flags=('rerun',))`, since the value comes from rerunning the frame, and evaluating `expr` now could only give a stale value or fail
    - `%return --stub expr` → `await __litlib__.emit(expr, _flags=('stub',))`; without a value it raises a `SyntaxError`, since a placeholder that is silently `None` would only fail further down the pipeline
    - `%arg temp: float = 1.0` → `await __litlib__.arg('temp', 'float', '1.0')`

    Leaves `$` inside strings, `#` comments, `!shell` lines, and `%%cell` magics untouched.

    ### Inputs
    - `source: str` — raw Python cell source text.

    ### Output
    - `str` — valid Python source text with `$` / `%return` / `%revert` rewritten.
    """
    if source.lstrip().startswith('%%'):
        rewritten = source
    else:
        out: list[str] = []
        i = 0
        n = len(source)
        while i < n:
            at_line_start = i == 0 or source[i - 1] == '\n'
            if at_line_start and (d := _parse_directive(source, i)) is not None:
                if d.kind == 'shell':
                    out.append(d.raw)
                elif d.kind == 'arg':
                    usage = f"`%arg` takes `name[: Type][= default]`, not {d.expr!r}"
                    out.append(f"{d.indent}await __litlib__.arg({d.name!r}, {d.annotation!r}, {d.default!r})" if d.name else f"{d.indent}raise SyntaxError({usage!r})")
                elif d.kind == 'revert':
                    out.append(f"{d.indent}await __litlib__.revert()")
                elif 'stub' in d.flags and not d.expr:
                    usage = "`%return --stub` needs a placeholder value, such as `%return --stub None`"
                    out.append(f"{d.indent}raise SyntaxError({usage!r})")
                else:
                    expr_rw = transform_source(d.expr) if d.expr and 'rerun' not in d.flags else 'None'
                    flags = f", _flags={d.flags!r}" if d.flags else ''
                    out.append(f"{d.indent}await __litlib__.emit({expr_rw}{flags})")
                i = d.next_i
            elif (trivia := _scan_trivia(source, i)) is not None:
                chunk, i = trivia
                out.append(chunk)
            elif source[i] == '$' and (call := _parse_dollar_call(source, i)) is not None:
                inner_rw = transform_source(call.inner)
                extras = [
                    *(['_edit=True'] if call.is_edit else []),
                    *([f'_assign={call.assign!r}'] if call.assign else []),
                    *([f'_arg_names={call.arg_names!r}'] if call.arg_names else []),
                ]
                inner_clean = inner_rw.strip().rstrip(',').strip() if extras else inner_rw.strip()
                parts = [repr(call.name), *([inner_clean] if inner_clean else []), *extras]
                out.append(f"__litlib__.call({', '.join(parts)})")
                i = call.next_i
            else:
                out.append(source[i])
                i += 1
        rewritten = ''.join(out)
    return rewritten

# Imported last, so that notebooks can call each other in any direction
from ._parse_directive import _parse_directive  # noqa: E402
from ._parse_dollar_call import _parse_dollar_call  # noqa: E402
from ._scan_trivia import _scan_trivia  # noqa: E402

__all__ = ['transform_source']
