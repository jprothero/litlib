# Auto-exported by litlib from notebooks/litlib/transform/rewriter.ipynb — do not edit by hand

"""Token-safe source rewriter (`transform_source` and `ipython_input_transformer`) for `$`, `$.`, `$!`, `$?`, `$?!`, and `%return`/`%revert`."""

from __future__ import annotations

from .parsers import parse_inputs_cell, parse_return_line
from .types import _DOTTED_NAME, _MAGIC_ARG, _MAGIC_CONFIG, _MAGIC_INPUTS, _MAGIC_REVERT, _SIMPLE_ASSIGN, _extract_call_arg_meta, _scan_balanced_parens, _scan_call_return_type, _skip_string, _split_top_level_colon_and_eq, _split_top_level_commas, _strip_call_arg_annotations

import ast
from collections.abc import Callable

def _rewrite_dollar_exprs(
    code: str,
    *,
    assign_target: str | None = None,
    strip_edit: bool = False,
    resolve_name: Callable[[str], str] | None = None,
) -> str:
    """Rewrite `$name(...)`, `$.name(...)`, `$!name(...)`, `$"q"`, `$prefix."q"`, and `$."q"` outside strings/comments."""
    out: list[str] = []
    i = 0
    n = len(code)
    used_assign = False
    while i < n:
        ch = code[i]
        if ch in ("'", '"'):
            end = _skip_string(code, i)
            out.append(code[i:end])
            i = end
            continue
        if ch == "#":
            nl = code.find("\n", i)
            end = n if nl == -1 else nl
            out.append(code[i:end])
            i = end
            continue
        if ch != "$":
            out.append(ch)
            i += 1
            continue

        # Candidate `$` construct
        j = i + 1
        # 1. Bare root search: `$"query"` or `$'query'`
        if j < n and code[j] in ("'", '"'):
            end_s = _skip_string(code, j)
            q_literal = code[j:end_s]
            out.append(f"__litlib__.search({q_literal})")
            i = end_s
            continue

        # 2. Optional `!` for edit / force-requery mode: `$!foo(...)`, `$!.foo(...)`, `$!?"prompt"`
        is_edit = False
        if j < n and code[j] == "!":
            is_edit = True
            j += 1

        # 2a. Ephemeral AI scratchpad prompt: `$?"prompt"`, `$?!"prompt"` (canonical force), `$!?"prompt"` (alias), `$?(expr)`
        if j < n and code[j] == "?":
            pq = j + 1
            if pq < n and code[pq] == "!":
                is_edit = True
                pq += 1
            while pq < n and code[pq] in (" ", "\t"):
                pq += 1
            prompt_expr: str | None = None
            end_p = -1
            if pq < n and code[pq] in ("'", '"'):
                end_p = _skip_string(code, pq)
                prompt_expr = code[pq:end_p]
            elif pq < n and code[pq] == "(":
                close_p = _scan_balanced_parens(code, pq)
                if close_p != -1:
                    inner_p = code[pq + 1 : close_p].strip()
                    prompt_expr = _rewrite_dollar_exprs(
                        inner_p, strip_edit=strip_edit, resolve_name=resolve_name
                    ).strip() or "''"
                    end_p = close_p + 1
            if prompt_expr is not None:
                p_extras: list[str] = []
                if is_edit and not strip_edit:
                    p_extras.append("_force=True")
                if assign_target and not used_assign:
                    p_extras.append(f"_assign={assign_target!r}")
                    used_assign = True
                p_tail = (", " + ", ".join(p_extras)) if p_extras else ""
                out.append(f"__litlib__.prompt({prompt_expr}{p_tail})")
                i = end_p
                continue

        # 3. Optional leading dots for explicit relative paths: `$.foo(...)`, `$..foo(...)`, `$."query"`
        dot_start = j
        while j < n and code[j] == ".":
            j += 1
        dots = code[dot_start:j]

        # 3a. Relative current/parent folder search: `$."query"` or `$.."query"`
        if not is_edit and dots and j < n and code[j] in ("'", '"'):
            end_s = _skip_string(code, j)
            q_literal = code[j:end_s]
            out.append(f"__litlib__.search({q_literal}, prefix={dots!r})")
            i = end_s
            continue

        m = _DOTTED_NAME.match(code, j)
        if not m:
            out.append(ch)
            i += 1
            continue
        name = dots + m.group(0)
        k = m.end()

        # 4. Prefixed search: `$prefix."query"`, `$a.b."query"`, or relative `$.sub."query"`
        if not is_edit and k + 1 < n and code[k] == "." and code[k + 1] in ("'", '"'):
            end_s = _skip_string(code, k + 1)
            q_literal = code[k + 1 : end_s]
            out.append(f"__litlib__.search({q_literal}, prefix={name!r})")
            i = end_s
            continue

        # 5. Call: `$name(...)`, `$.name(...)`, `$!name(...)`, or `$!.name(...)`
        ws = k
        while ws < n and code[ws] in (" ", "\t"):
            ws += 1
        if ws < n and code[ws] == "(":
            close_idx = _scan_balanced_parens(code, ws)
            if close_idx != -1:
                inner_raw = code[ws + 1 : close_idx]
                inner_clean, arg_types, kw_types = _strip_call_arg_annotations(inner_raw)
                inner_rewritten = _rewrite_dollar_exprs(
                    inner_clean, strip_edit=strip_edit, resolve_name=resolve_name
                ).strip()
                arg_names, kw_literals = _extract_call_arg_meta(inner_clean)
                # Optional trailing `-> ReturnType` right after `$name(...)`
                next_idx = close_idx + 1
                ret_ws = next_idx
                while ret_ws < n and code[ret_ws] in (" ", "\t"):
                    ret_ws += 1
                call_ret_type = ""
                if code[ret_ws : ret_ws + 2] == "->":
                    scanned_rt, rt_end = _scan_call_return_type(code, ret_ws + 2)
                    if scanned_rt:
                        call_ret_type = scanned_rt
                        next_idx = rt_end
                extras: list[str] = []
                if is_edit and not strip_edit:
                    extras.append("_edit=True")
                if assign_target and not used_assign:
                    extras.append(f"_assign={assign_target!r}")
                    used_assign = True
                if arg_names and any(arg_names):
                    extras.append(f"_arg_names={arg_names!r}")
                if kw_literals:
                    extras.append(f"_kw_literals={kw_literals!r}")
                if arg_types and any(arg_types):
                    extras.append(f"_arg_types={arg_types!r}")
                if kw_types:
                    extras.append(f"_kw_types={kw_types!r}")
                if call_ret_type:
                    extras.append(f"_return_type={call_ret_type!r}")
                final_name = resolve_name(name) if resolve_name is not None else name
                call_parts = [repr(final_name)]
                if inner_rewritten:
                    call_parts.append(inner_rewritten)
                call_parts.extend(extras)
                out.append(f"__litlib__.call({', '.join(call_parts)})")
                i = next_idx
                continue

        # Otherwise leave literal `$` alone
        out.append(ch)
        i += 1
    return "".join(out)

def _rewrite_config_line(rest: str) -> str:
    """Convert `%litlib_config key=val ...` into `__litlib__.configure(...)`."""
    rest = rest.strip()
    if not rest:
        return "__litlib__.configure()"
    kwargs: list[str] = []
    for tok in rest.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            k = k.strip()
            v = v.strip()
            if v.lower() in ("true", "false"):
                kwargs.append(f"{k}={v.lower().capitalize()}")
            elif (v.startswith("'") and v.endswith("'")) or (v.startswith('"') and v.endswith('"')):
                kwargs.append(f"{k}={v}")
            else:
                kwargs.append(f"{k}={v!r}")
    return f"__litlib__.configure({', '.join(kwargs)})"

def transform_source(
    source: str,
    *,
    strip_edit: bool = False,
    resolve_name: Callable[[str], str] | None = None,
) -> str:
    """Transform a SolveIt / IPython code cell into executable Python."""
    if not source:
        return source
    lines = source.splitlines(keepends=True)
    first_stripped = lines[0].lstrip()

    # Cell magics: handle `%%inputs`, leave every other `%%...` magic untouched
    if first_stripped.startswith("%%"):
        if first_stripped.startswith("%%inputs") and (
            len(first_stripped) == 8 or first_stripped[8] in (" ", "\t", "\r", "\n")
        ):
            parsed = parse_inputs_cell(source)
            raw_spec = parsed.raw_spec if parsed else ""
            return f"__litlib__.inputs({raw_spec!r})\n"
        return source

    out_lines: list[str] = []
    for line in lines:
        nl = "\n" if line.endswith("\n") else ""
        body = line[:-1] if nl else line
        stripped = body.lstrip()
        indent = body[: len(body) - len(stripped)]

        # Leave IPython shell escapes (`!cmd $VAR`) untouched
        if stripped.startswith("!"):
            out_lines.append(line)
            continue

        # `%inputs ...`
        m_in = _MAGIC_INPUTS.match(body)
        if m_in:
            spec = (m_in.group("spec") or "").strip()
            out_lines.append(f"{indent}__litlib__.inputs({spec!r}){nl}")
            continue

        # `%return ...`
        ret = parse_return_line(body)
        if ret is not None:
            expr_rw = _rewrite_dollar_exprs(ret.expr, strip_edit=strip_edit, resolve_name=resolve_name)
            kwargs: list[str] = []
            if ret.on_return:
                kwargs.append(f"on_return={ret.on_return!r}")
            if ret.return_type:
                kwargs.append(f"return_type={ret.return_type!r}")
            if not ret.explicit_expr:
                kwargs.append("_implicit_none=True")
            extra = (", " + ", ".join(kwargs)) if kwargs else ""
            out_lines.append(f"{indent}__litlib__.emit({expr_rw}{extra}){nl}")
            continue

        # `%revert`
        if _MAGIC_REVERT.match(body):
            out_lines.append(f"{indent}__litlib__.revert(){nl}")
            continue

        # `%arg ...` (pull a parent-scope variable into an active inline frame's scope & signature)
        m_arg = _MAGIC_ARG.match(body)
        if m_arg:
            spec = (m_arg.group("spec") or "").strip()
            out_lines.append(f"{indent}__litlib__.arg({spec!r}){nl}")
            continue

        # `%litlib_config ...`
        m_cfg = _MAGIC_CONFIG.match(body)
        if m_cfg:
            out_lines.append(f"{indent}{_rewrite_config_line(m_cfg.group('rest') or '')}{nl}")
            continue

        # Leave other `%` line magics alone
        if stripped.startswith("%"):
            out_lines.append(line)
            continue

        # Detect simple top-level assignment `res = $foo(...)` to capture `_assign='res'`
        m_assign = _SIMPLE_ASSIGN.match(body)
        if m_assign and not indent:
            target = m_assign.group("target")
            rhs = m_assign.group("rhs")
            out_lines.append(
                f"{target} = {_rewrite_dollar_exprs(rhs, assign_target=target, strip_edit=strip_edit, resolve_name=resolve_name)}{nl}"
            )
            continue

        if "$" in body:
            out_lines.append(_rewrite_dollar_exprs(body, strip_edit=strip_edit, resolve_name=resolve_name) + nl)
        else:
            out_lines.append(line)

    return "".join(out_lines)

_ASYNC_NAMES = {"call": "acall", "emit": "aemit", "revert": "arevert", "arg": "aarg", "search": "asearch", "prompt": "aprompt"}

_SYNC_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)

def _await_top_level(code: str) -> str:
    """Rewrite top-level `__litlib__.call/emit/revert/search(...)` into `(await __litlib__.acall/...(...))`.

    Calls inside `def`, `lambda`, `class` bodies and comprehensions stay synchronous (`await` is invalid there).
    Unparseable code is returned unchanged so Python reports the user's own `SyntaxError`.
    """
    parse_lines: list[str] = []
    for ln in code.split("\n"):
        s = ln.lstrip()
        if s.startswith(("%", "!")):
            parse_lines.append(ln[: len(ln) - len(s)] + "pass")
        else:
            parse_lines.append(ln)
    try:
        tree = ast.parse("\n".join(parse_lines))
    except SyntaxError:
        return code
    sites: list[ast.Call] = []

    def visit(node: ast.AST, top: bool) -> None:
        f = getattr(node, "func", None)
        if (
            top
            and isinstance(node, ast.Call)
            and isinstance(f, ast.Attribute)
            and f.attr in _ASYNC_NAMES
            and isinstance(f.value, ast.Name)
            and f.value.id == "__litlib__"
        ):
            sites.append(node)
        for child in ast.iter_child_nodes(node):
            visit(child, top and not isinstance(node, _SYNC_SCOPES))

    visit(tree, True)
    if not sites:
        return code
    # AST columns are UTF-8 byte offsets: edit encoded lines, last position first
    blines = code.encode().split(b"\n")
    edits: list[tuple[int, int, int, bytes]] = []
    for node in sites:
        f = node.func
        edits.append((node.end_lineno, node.end_col_offset, 0, b")"))
        edits.append((f.end_lineno, f.end_col_offset - len(f.attr), len(f.attr), _ASYNC_NAMES[f.attr].encode()))
        edits.append((node.lineno, node.col_offset, 0, b"(await "))
    for lineno, col, n_del, ins in sorted(edits, key=lambda e: e[:2], reverse=True):
        b = blines[lineno - 1]
        blines[lineno - 1] = b[:col] + ins + b[col + n_del :]
    return b"\n".join(blines).decode()

def is_arg_line(line: str) -> bool:
    """Return True if `line` is an ephemeral `%arg ...` magic directive."""
    return bool(_MAGIC_ARG.match(line))

def append_args_to_dollar_call(source: str, call_name: str, added_args: list[str]) -> str:
    """Token-safely append `added_args` to the first matching `$[!]call_name(...)` in `source`."""
    if not source or not call_name or not added_args:
        return source
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        if ch in ("'", '"'):
            i = _skip_string(source, i)
            continue
        if ch == "#":
            nl = source.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if ch != "$":
            i += 1
            continue
        j = i + 1
        if j < n and source[j] == "!":
            j += 1
        dot_start = j
        while j < n and source[j] == ".":
            j += 1
        dots = source[dot_start:j]
        m = _DOTTED_NAME.match(source, j)
        if not m:
            i += 1
            continue
        found_name = dots + m.group(0)
        k = m.end()
        if found_name == call_name and k < n and source[k] == "(":
            close = _scan_balanced_parens(source, k)
            if close != -1:
                inner = source[k + 1 : close]
                parts = [p.strip() for p in _split_top_level_commas(inner) if p.strip()] if inner.strip() else []
                existing_names: set[str] = set()
                has_kw = False
                for part in parts:
                    if part.startswith("**"):
                        has_kw = True
                        continue
                    colon_idx, eq_idx = _split_top_level_colon_and_eq(part)
                    if eq_idx != -1:
                        has_kw = True
                    cut = colon_idx if colon_idx != -1 else (eq_idx if eq_idx != -1 else len(part))
                    lhs_s = part[:cut].strip()
                    if lhs_s.isidentifier():
                        existing_names.add(lhs_s)
                to_add: list[str] = []
                for arg_name in added_args:
                    if arg_name in existing_names:
                        continue
                    to_add.append(f"{arg_name}={arg_name}" if has_kw else arg_name)
                if not to_add:
                    return source
                new_inner = ", ".join([*parts, *to_add])
                return source[: k + 1] + new_inner + source[close:]
        i = k
    return source

def ipython_input_transformer(lines: list[str]) -> list[str]:
    """IPython `input_transformers_cleanup` entry point (runs before IPython's own `%` magic handling).

    Unlike `transform_source`, top-level litlib calls are awaited so `dialoghelper` runs on the kernel's own loop.
    """
    joined = "".join(lines)
    transformed = transform_source(joined)
    if transformed == joined:
        return lines
    return _await_top_level(transformed).splitlines(keepends=True)

__all__ = ['transform_source', 'ipython_input_transformer', 'is_arg_line', 'append_args_to_dollar_call']
