# Auto-exported by litlib from notebooks/litlib/transform/types.ipynb — do not edit by hand

"""Signature/return dataclasses (`ParamSpec`, `ParsedInputs`, `ParsedReturn`), regex patterns, and token-safe string/paren scanners."""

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

_MAGIC_REVERT = re.compile(r"^[ \t]*%revert[ \t]*$")

_MAGIC_ARG = re.compile(r"^[ \t]*%arg(?:[ \t]+(?P<spec>.*))?$")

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

__all__ = ['_IDENT_START', '_DOTTED_NAME', '_SIMPLE_ASSIGN', '_COMMENT_INPUTS', '_MAGIC_INPUTS', '_MAGIC_RETURN', '_MAGIC_REVERT', '_MAGIC_ARG', '_MAGIC_CONFIG', 'ParamSpec', 'ParsedInputs', 'ParsedReturn', '_skip_string', '_scan_balanced_parens', '_split_top_level_commas', '_is_scalar_literal_ast', '_split_top_level_colon_and_eq', '_strip_call_arg_annotations', '_scan_call_return_type', '_extract_call_arg_meta']
