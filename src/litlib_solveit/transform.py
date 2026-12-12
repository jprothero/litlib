"""Minimal, token-safe source rewriter for `litlib_solveit`.

Rewrites exactly four literate constructs in Python code cells:
- `$foo(a, b=2)` / `$A.B(x)`      -> `__litlib__.call('A.B', x, ...)`
- `$!foo(a, b=2)`                 -> `__litlib__.call('foo', a, b=2, _edit=True, ...)`
- `$"query"` / `$A."query"`       -> `__litlib__.search('query', prefix='A')`
- `%inputs ...` / `%%inputs`      -> `__litlib__.inputs(...)`
- `%return [--collapse|--delete] expr [-> Type]` -> `__litlib__.emit(expr, ...)`
- `%litlib_abort` / `%litlib_config ...`

Pure `# inputs: x, y` comments are left untouched as valid Python and parsed statically
by `parse_inputs_cell()` when compiling or binding a sub-notebook.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

_IDENT_START = re.compile(r"[A-Za-z_]")
_DOTTED_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
_SIMPLE_ASSIGN = re.compile(r"^(?P<indent>[ \t]*)(?P<target>[A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*(?P<rhs>\$!?.*)$")
_COMMENT_INPUTS = re.compile(r"^[ \t]*#[ \t]*inputs[ \t]*:[ \t]*(?P<spec>.+?)[ \t]*$", re.IGNORECASE)
_MAGIC_INPUTS = re.compile(r"^[ \t]*%inputs(?:[ \t]+(?P<spec>.*))?$")
_MAGIC_RETURN = re.compile(r"^[ \t]*%return(?:[ \t]+(?P<rest>.*))?$")
_MAGIC_ABORT = re.compile(r"^[ \t]*%litlib_abort[ \t]*$")
_MAGIC_CONFIG = re.compile(r"^[ \t]*%litlib_config(?:[ \t]+(?P<rest>.*))?$")


@dataclass(frozen=True)
class ParamSpec:
    """One parsed parameter from `# inputs:`, `%inputs`, or `%%inputs`."""

    name: str
    annotation: str | None = None
    default_expr: str | None = None

    def format_param(self) -> str:
        out = self.name
        if self.annotation:
            out += f": {self.annotation}"
        if self.default_expr is not None:
            out += f" = {self.default_expr}"
        return out


@dataclass(frozen=True)
class ParsedInputs:
    """Parsed parameter list for a sub-notebook."""

    params: tuple[ParamSpec, ...]
    raw_spec: str
    style: str  # "comment" | "magic" | "cell_magic"

    def signature_str(self) -> str:
        return "(" + ", ".join(p.format_param() for p in self.params) + ")"


@dataclass(frozen=True)
class ParsedReturn:
    """Parsed `%return` directive."""

    expr: str
    return_type: str | None = None
    on_return: str | None = None  # None | "collapse" | "delete"


def _skip_string(src: str, i: int) -> int:
    """Advance past a single- or triple-quoted Python string starting at `src[i]`."""
    n = len(src)
    q = src[i]
    if i + 2 < n and src[i : i + 3] == q * 3:
        delim = q * 3
        i += 3
    else:
        delim = q
        i += 1
    dlen = len(delim)
    while i < n:
        if src[i] == "\\":
            i += 2
            continue
        if src[i : i + dlen] == delim:
            return i + dlen
        i += 1
    return n


def _scan_balanced_parens(src: str, open_idx: int) -> int:
    """Given `src[open_idx] == '('`, return index of matching ')' or -1."""
    n = len(src)
    depth = 0
    i = open_idx
    while i < n:
        ch = src[i]
        if ch in ("'", '"'):
            i = _skip_string(src, i)
            continue
        if ch == "#":
            nl = src.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _split_top_level_commas(text: str) -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"'):
            i = _skip_string(text, i)
            continue
        if ch == "#":
            nl = text.find("\n", i)
            i = n if nl == -1 else nl
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            part = text[start:i].strip()
            if part:
                parts.append(part)
            start = i + 1
        i += 1
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def parse_inputs_spec(spec: str, *, style: str = "comment") -> ParsedInputs:
    """Parse a Python parameter list like `x: int, y: float = 1.0` using Python's own `ast`."""
    cleaned = spec.strip()
    if not cleaned:
        return ParsedInputs(params=(), raw_spec="", style=style)
    # Strip trailing inline comments on multiline specs
    clean_lines: list[str] = []
    for ln in cleaned.splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        clean_lines.append(s)
    joined = ", ".join(ln.rstrip(",") for ln in clean_lines)
    try:
        mod = ast.parse(f"def _f({joined}):\n    pass\n")
        fn = mod.body[0]
        assert isinstance(fn, ast.FunctionDef)
        args = fn.args.args
        defaults = fn.args.defaults
        pad = len(args) - len(defaults)
        specs: list[ParamSpec] = []
        for idx, arg in enumerate(args):
            ann = ast.unparse(arg.annotation) if arg.annotation is not None else None
            def_node = defaults[idx - pad] if idx >= pad else None
            def_expr = ast.unparse(def_node) if def_node is not None else None
            specs.append(ParamSpec(name=arg.arg, annotation=ann, default_expr=def_expr))
        return ParsedInputs(params=tuple(specs), raw_spec=joined, style=style)
    except SyntaxError:
        # Fallback for loose `# inputs: x, y` lists
        specs = []
        for item in _split_top_level_commas(joined):
            nm = re.match(r"^[A-Za-z_][A-Za-z0-9_]*", item)
            if nm:
                specs.append(ParamSpec(name=nm.group(0)))
        return ParsedInputs(params=tuple(specs), raw_spec=joined, style=style)


def parse_inputs_cell(source: str) -> ParsedInputs | None:
    """Detect and parse `# inputs: ...`, `%inputs ...`, or `%%inputs` from a code cell."""
    stripped = source.strip()
    if not stripped:
        return None
    lines = source.splitlines()
    first = lines[0].strip()
    if first == "%%inputs" or first.startswith("%%inputs "):
        body = "\n".join(lines[1:])
        return parse_inputs_spec(body, style="cell_magic")
    m_magic = _MAGIC_INPUTS.match(first)
    if m_magic:
        return parse_inputs_spec(m_magic.group("spec") or "", style="magic")
    m_comment = _COMMENT_INPUTS.match(first)
    if m_comment:
        return parse_inputs_spec(m_comment.group("spec") or "", style="comment")
    return None


def parse_return_line(line: str) -> ParsedReturn | None:
    """Parse `%return [--collapse|--delete] <expr> [-> <type>]`."""
    m = _MAGIC_RETURN.match(line)
    if not m:
        return None
    rest = (m.group("rest") or "").strip()
    on_ret: str | None = None
    while rest.startswith("--"):
        tok, _, tail = rest.partition(" ")
        if tok == "--delete":
            on_ret = "delete"
        elif tok in ("--collapse", "--keep"):
            on_ret = "collapse"
        else:
            break
        rest = tail.strip()
    # Optional trailing `-> Type` annotation (outside quotes/brackets)
    ret_type: str | None = None
    depth = 0
    i = 0
    n = len(rest)
    arrow_idx = -1
    while i < n:
        ch = rest[i]
        if ch in ("'", '"'):
            i = _skip_string(rest, i)
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0 and rest[i : i + 2] == "->":
            arrow_idx = i
        i += 1
    if arrow_idx != -1:
        ret_type = rest[arrow_idx + 2 :].strip() or None
        rest = rest[:arrow_idx].strip()
    return ParsedReturn(expr=rest or "None", return_type=ret_type, on_return=on_ret)


def _extract_positional_arg_names(args_src: str) -> tuple[str, ...]:
    """Infer clean parameter names from positional call arguments (e.g. `raw, 2` -> `('raw', '')`)."""
    names: list[str] = []
    for part in _split_top_level_commas(args_src):
        if part.startswith("*"):
            continue
        # Check for top-level keyword arg `k=v` (ignoring `==`, `!=`, `<=`, `>=`, `:=`)
        try:
            call_ast = ast.parse(f"_f({part})").body[0]
            assert isinstance(call_ast, ast.Expr) and isinstance(call_ast.value, ast.Call)
            if call_ast.value.keywords:
                continue
            if call_ast.value.args:
                arg0 = call_ast.value.args[0]
                if isinstance(arg0, ast.Name):
                    names.append(arg0.id)
                elif isinstance(arg0, ast.Attribute):
                    names.append(arg0.attr)
                else:
                    names.append("")
        except SyntaxError:
            names.append("")
    return tuple(names)


def _rewrite_dollar_exprs(code: str, *, assign_target: str | None = None) -> str:
    """Rewrite `$name(...)`, `$!name(...)`, `$"query"`, and `$prefix."query"` outside strings/comments."""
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
        # 1. Bare search: `$"query"` or `$'query'`
        if j < n and code[j] in ("'", '"'):
            end_s = _skip_string(code, j)
            q_literal = code[j:end_s]
            out.append(f"__litlib__.search({q_literal})")
            i = end_s
            continue

        # 2. Optional `!` for edit mode: `$!foo(...)`
        is_edit = False
        if j < n and code[j] == "!":
            is_edit = True
            j += 1

        m = _DOTTED_NAME.match(code, j)
        if not m:
            out.append(ch)
            i += 1
            continue
        name = m.group(0)
        k = m.end()

        # 3. Prefixed search: `$prefix."query"` or `$a.b."query"`
        if not is_edit and k + 1 < n and code[k] == "." and code[k + 1] in ("'", '"'):
            end_s = _skip_string(code, k + 1)
            q_literal = code[k + 1 : end_s]
            out.append(f"__litlib__.search({q_literal}, prefix={name!r})")
            i = end_s
            continue

        # 4. Call: `$name(...)` or `$!name(...)`
        ws = k
        while ws < n and code[ws] in (" ", "\t"):
            ws += 1
        if ws < n and code[ws] == "(":
            close_idx = _scan_balanced_parens(code, ws)
            if close_idx != -1:
                inner_raw = code[ws + 1 : close_idx]
                inner_rewritten = _rewrite_dollar_exprs(inner_raw).strip()
                arg_names = _extract_positional_arg_names(inner_raw)
                extras: list[str] = []
                if is_edit:
                    extras.append("_edit=True")
                if assign_target and not used_assign:
                    extras.append(f"_assign={assign_target!r}")
                    used_assign = True
                if arg_names and any(arg_names):
                    extras.append(f"_arg_names={arg_names!r}")
                call_parts = [repr(name)]
                if inner_rewritten:
                    call_parts.append(inner_rewritten)
                call_parts.extend(extras)
                out.append(f"__litlib__.call({', '.join(call_parts)})")
                i = close_idx + 1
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


def transform_source(source: str) -> str:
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
            expr_rw = _rewrite_dollar_exprs(ret.expr)
            kwargs: list[str] = []
            if ret.on_return:
                kwargs.append(f"on_return={ret.on_return!r}")
            if ret.return_type:
                kwargs.append(f"return_type={ret.return_type!r}")
            extra = (", " + ", ".join(kwargs)) if kwargs else ""
            out_lines.append(f"{indent}__litlib__.emit({expr_rw}{extra}){nl}")
            continue

        # `%litlib_abort`
        if _MAGIC_ABORT.match(body):
            out_lines.append(f"{indent}__litlib__.abort(){nl}")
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
            out_lines.append(f"{target} = {_rewrite_dollar_exprs(rhs, assign_target=target)}{nl}")
            continue

        if "$" in body:
            out_lines.append(_rewrite_dollar_exprs(body) + nl)
        else:
            out_lines.append(line)

    return "".join(out_lines)


def ipython_input_transformer(lines: list[str]) -> list[str]:
    """IPython `input_transformers_post` entry point."""
    joined = "".join(lines)
    transformed = transform_source(joined)
    if transformed == joined:
        return lines
    return transformed.splitlines(keepends=True)
