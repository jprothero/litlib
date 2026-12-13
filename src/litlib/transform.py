"""Minimal, token-safe source rewriter for `litlib`.

Rewrites exactly four literate constructs in Python code cells:
- `$foo(a, b=2)` / `$A.B(x)`      -> `__litlib__.call('A.B', x, ...)`
- `$!foo(a, b=2)`                 -> `__litlib__.call('foo', a, b=2, _edit=True, ...)`
- `$"query"` / `$A."query"`       -> `__litlib__.search('query', prefix='A')`
- `%inputs ...` / `%%inputs`      -> `__litlib__.inputs(...)`
- `%return [--collapse|--delete] expr [-> Type]` -> `__litlib__.emit(expr, ...)`
- `%revert` / `%litlib_config ...`

Pure `# inputs: x, y` comments are left untouched as valid Python and parsed statically
by `parse_inputs_cell()` when compiling or binding a sub-notebook.
The IPython entry point additionally awaits top-level calls (`acall`/`aemit`/`arevert`/`asearch`).
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from dataclasses import dataclass

_IDENT_START = re.compile(r"[A-Za-z_]")
_DOTTED_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
_SIMPLE_ASSIGN = re.compile(r"^(?P<indent>[ \t]*)(?P<target>[A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*(?P<rhs>\$!?.*)$")
_COMMENT_INPUTS = re.compile(r"^[ \t]*#[ \t]*inputs[ \t]*:[ \t]*(?P<spec>.+?)[ \t]*$", re.IGNORECASE)
_MAGIC_INPUTS = re.compile(r"^[ \t]*%inputs(?:[ \t]+(?P<spec>.*))?$")
_MAGIC_RETURN = re.compile(r"^[ \t]*%return(?:[ \t]+(?P<rest>.*))?$")
_MAGIC_REVERT = re.compile(r"^[ \t]*%revert[ \t]*$")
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
    explicit_expr: bool = True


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


def format_call_snippet(call_name: str, signature: str) -> str:
    """Format a runnable `$name(args...)` call snippet by stripping `: Type` and `-> ReturnType` annotations."""
    clean_name = call_name.lstrip("$!").strip()
    sig = signature.strip()
    inner = ""
    if sig.startswith("("):
        end = _scan_balanced_parens(sig, 0)
        if end != -1:
            inner = sig[1:end].strip()
    parsed = parse_inputs_spec(inner, style="meta")
    parts: list[str] = []
    for p in parsed.params:
        parts.append(f"{p.name}={p.default_expr}" if p.default_expr is not None else p.name)
    return f"${clean_name}({', '.join(parts)})"


def _pop_trailing_return_flag(text: str) -> tuple[str, str | None]:
    """Strip a trailing `--collapse` / `--keep` / `--delete` flag (preceded by whitespace or at start)."""
    s = text.rstrip()
    for flag, mode in (("--delete", "delete"), ("--collapse", "collapse"), ("--keep", "collapse")):
        if s == flag:
            return "", mode
        if s.endswith(flag) and s[-len(flag) - 1] in (" ", "\t"):
            return s[: -len(flag)].rstrip(), mode
    return text, None


def parse_return_line(line: str) -> ParsedReturn | None:
    """Parse `%return [--collapse|--delete] <expr> [-> <type>] [--collapse|--delete]`."""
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
    # Optional trailing flag at the very end (`%return n * 2 -> int --collapse` or `%return n * 2 --collapse`)
    rest, tail_flag = _pop_trailing_return_flag(rest)
    if tail_flag:
        on_ret = tail_flag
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
        rest, mid_flag = _pop_trailing_return_flag(rest)
        if mid_flag:
            on_ret = mid_flag
    return ParsedReturn(expr=rest or "None", return_type=ret_type, on_return=on_ret, explicit_expr=bool(rest))


def _is_scalar_literal_ast(node: ast.AST) -> bool:
    """Return True iff `node` is a syntactic scalar literal (not a variable, attribute, or expression)."""
    if isinstance(node, ast.Constant):
        return node.value is None or isinstance(node.value, (bool, int, float, str))
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.UAdd, ast.USub))
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, (int, float))
        and not isinstance(node.operand.value, bool)
    ):
        return True
    return False


def _split_top_level_colon_and_eq(part: str) -> tuple[int, int]:
    """Return `(colon_idx, eq_idx)` at nesting depth 0 (ignoring `:=`, `==`, `!=`, `<=`, `>=`, strings, comments)."""
    depth = 0
    i = 0
    n = len(part)
    colon_idx = -1
    eq_idx = -1
    while i < n:
        ch = part[i]
        if ch in ("'", '"'):
            i = _skip_string(part, i)
            continue
        if ch == "#":
            nl = part.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0:
            if ch == ":" and colon_idx == -1 and eq_idx == -1:
                if i + 1 < n and part[i + 1] == "=":
                    i += 2
                    continue
                colon_idx = i
            elif ch == "=" and eq_idx == -1:
                prev = part[i - 1] if i > 0 else ""
                nxt = part[i + 1] if i + 1 < n else ""
                if prev not in ("=", "!", "<", ">", ":") and nxt != "=":
                    eq_idx = i
        i += 1
    return colon_idx, eq_idx


def _strip_call_arg_annotations(args_src: str) -> tuple[str, tuple[str, ...], dict[str, str]]:
    """Strip inline call-site type annotations (`xs: list[float]`, `factor: float = 2.0`) into valid Python args + metadata."""
    cleaned_parts: list[str] = []
    pos_types: list[str] = []
    kw_types: dict[str, str] = {}
    for part in _split_top_level_commas(args_src):
        if part.startswith("*"):
            cleaned_parts.append(part)
            continue
        if re.match(r"^lambda\b", part):
            cleaned_parts.append(part)
            pos_types.append("")
            continue
        colon_idx, eq_idx = _split_top_level_colon_and_eq(part)
        if colon_idx != -1 and eq_idx != -1 and colon_idx < eq_idx:
            kw_name = part[:colon_idx].strip()
            ann = part[colon_idx + 1 : eq_idx].strip()
            val_expr = part[eq_idx + 1 :].strip()
            if kw_name.isidentifier() and ann and val_expr:
                cleaned_parts.append(f"{kw_name}={val_expr}")
                kw_types[kw_name] = ann
                continue
        elif colon_idx != -1 and eq_idx == -1:
            expr = part[:colon_idx].strip()
            ann = part[colon_idx + 1 :].strip()
            if expr and ann:
                cleaned_parts.append(expr)
                pos_types.append(ann)
                continue
        cleaned_parts.append(part)
        if eq_idx == -1:
            pos_types.append("")
    return ", ".join(cleaned_parts), tuple(pos_types), kw_types


def _scan_call_return_type(code: str, start_idx: int) -> tuple[str, int]:
    """Scan a trailing type expression after `$fn(...) -> ` up to a statement/expression boundary."""
    n = len(code)
    i = start_idx
    while i < n and code[i] in (" ", "\t"):
        i += 1
    type_start = i
    depth = 0
    while i < n:
        ch = code[i]
        if ch in ("'", '"'):
            i = _skip_string(code, i)
            continue
        if ch in "([{":
            depth += 1
            i += 1
            continue
        if ch in ")]}":
            if depth == 0:
                break
            depth -= 1
            i += 1
            continue
        if depth == 0:
            if ch in ("\n", "\r", "#", ";", ","):
                break
            if code[i : i + 2] in ("==", "!=", "<=", ">="):
                break
            if ch in ("<", ">"):
                break
            if ch.isalpha() and (i == type_start or code[i - 1] in (" ", "\t")):
                m_kw = re.match(r"(?:and|or|if|else|in|is|not)\b", code[i:])
                if m_kw and i > type_start:
                    break
        i += 1
    raw = code[type_start:i]
    stripped = raw.rstrip(" \t")
    end_idx = type_start + len(stripped)
    return stripped, end_idx


def _extract_call_arg_meta(args_src: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return `(positional_arg_names, literal_kwarg_names)` parsed directly from the call-site AST."""
    names: list[str] = []
    kw_literals: list[str] = []
    for part in _split_top_level_commas(args_src):
        if part.startswith("*"):
            continue
        # Check for top-level keyword arg `k=v` (ignoring `==`, `!=`, `<=`, `>=`, `:=`)
        try:
            call_ast = ast.parse(f"_f({part})").body[0]
            assert isinstance(call_ast, ast.Expr) and isinstance(call_ast.value, ast.Call)
            if call_ast.value.keywords:
                kw = call_ast.value.keywords[0]
                if kw.arg and _is_scalar_literal_ast(kw.value):
                    kw_literals.append(kw.arg)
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
    return tuple(names), tuple(kw_literals)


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


_ASYNC_NAMES = {"call": "acall", "emit": "aemit", "revert": "arevert", "search": "asearch", "prompt": "aprompt"}
_SYNC_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _await_top_level(code: str) -> str:
    """Rewrite top-level `__litlib__.call/emit/revert/search(...)` into `(await __litlib__.acall/...(...))`.

    Calls inside `def`, `lambda`, `class` bodies and comprehensions stay synchronous (`await` is invalid there).
    Unparseable code is returned unchanged so Python reports the user's own `SyntaxError`.
    """
    try:
        tree = ast.parse(code)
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


def ipython_input_transformer(lines: list[str]) -> list[str]:
    """IPython `input_transformers_cleanup` entry point (runs before IPython's own `%` magic handling).

    Unlike `transform_source`, top-level litlib calls are awaited so `dialoghelper` runs on the kernel's own loop.
    """
    joined = "".join(lines)
    transformed = transform_source(joined)
    if transformed == joined:
        return lines
    return _await_top_level(transformed).splitlines(keepends=True)
