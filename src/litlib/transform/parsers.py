# Auto-exported by litlib from notebooks/litlib/transform/parsers.ipynb — do not edit by hand

"""Parse `# inputs:` / `%inputs` / `%%inputs`, `%return`, and format runnable click-to-copy `$name(...)` call snippets."""

from __future__ import annotations

from .types import ParamSpec, ParsedInputs, ParsedReturn, _COMMENT_INPUTS, _MAGIC_INPUTS, _MAGIC_RETURN, _scan_balanced_parens, _skip_string, _split_top_level_commas

import ast
import re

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

__all__ = ['parse_inputs_spec', 'parse_inputs_cell', 'format_call_snippet', 'parse_return_line']
