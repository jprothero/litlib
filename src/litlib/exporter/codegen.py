# Auto-exported by litlib from notebooks/litlib/exporter/codegen.ipynb — do not edit by hand

"""Pure-`$` standalone codegen helpers: `$`→Python rewriter, `SimpleNamespace` & tuple bundle unpacking, and PEP 328 relative imports."""

from __future__ import annotations

from ..resolver.codec import _cell_is_exported, _cell_is_prompt, _cell_is_skipped, notebook_to_messages
from ..resolver.compiler import _assigned_names_in_stmt
from ..resolver.paths import _EXPORT_DIRECTIVE, _FUTURE_OR_STAR_IMPORT, resolve_notebook_path
from ..transform.parsers import parse_inputs_cell, parse_return_line
from ..transform.rewriter import transform_source
from ..transform.types import ParsedInputs, _DOTTED_NAME, _scan_balanced_parens, _scan_call_return_type, _skip_string, _strip_call_arg_annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

AUTO_EXPORT_MARKER = "# Auto-exported by litlib"

_UNPACK_DOLLAR_RE = re.compile(
    r"^(?P<targets>[A-Za-z_][A-Za-z0-9_]*(?:\s*,\s*[A-Za-z_][A-Za-z0-9_]*)*)\s*=\s*"
    r"\$!?(?P<ref>\.*[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\s*\(\s*\)\s*(?:#.*)?$"
)

@dataclass
class _NotebookPlan:
    call_name: str
    rel_nb_path: str
    nb_path: Path
    module_parts: tuple[str, ...]  # e.g. ("toy", "scale") or ("litlib", "config", "LitlibConfig")
    exported_symbols: tuple[str, ...]  # e.g. ("scale",) or ("ParamSpec", "ParsedInputs", "ParsedReturn")
    is_symbol_module: bool  # True for 0-arg `%return Sym`, `%return (S1, S2)`, or `%return SimpleNamespace(...)`
    is_namespace_bundle: bool  # True specifically for `%return SimpleNamespace(k=v, ...)` named module bundles
    docstring: str
    parsed_inputs: ParsedInputs | None
    return_type: str | None
    referenced_callees: set[str] = field(default_factory=set)

    @property
    def primary_symbol(self) -> str:
        return self.exported_symbols[0]

def _first_markdown_doc(nb: Any) -> str:
    """Extract the first non-empty Markdown note cell as a clean module/function docstring."""
    for m in notebook_to_messages(nb):
        if m["msg_type"] == "note":
            txt = str(m.get("content") or "").strip()
            if txt:
                return txt
    return ""

def _format_docstring(text: str) -> str:
    """Format `text` as a safe triple-quoted Python docstring."""
    clean = text.replace('"""', '\\"\\"\\"').strip()
    if not clean:
        return ""
    if "\n" not in clean:
        return f'"""{clean}"""'
    return f'"""\n{clean}\n"""'

def _relative_import_stmt(
    caller_mod_parts: tuple[str, ...],
    callee_mod_parts: tuple[str, ...],
    symbols: list[tuple[str, str | None]],
) -> str:
    """Build a PEP 328 relative import from `caller_mod_parts` to `callee_mod_parts` for `[(sym, alias), ...]`."""
    caller_pkg = caller_mod_parts[:-1]
    common = 0
    for a, b in zip(caller_pkg, callee_mod_parts, strict=False):
        if a == b:
            common += 1
        else:
            break
    dots = "." * (len(caller_pkg) - common + 1)
    tail = ".".join(callee_mod_parts[common:])
    spec_parts = [f"{sym} as {alias}" if (alias and alias != sym) else sym for sym, alias in symbols]
    return f"from {dots}{tail} import {', '.join(spec_parts)}"

def _rewrite_dollar_to_python(
    code: str,
    *,
    caller_nb_path: Path,
    caller_call_name: str,
    namespace: str,
    plans: dict[str, _NotebookPlan],
    root_dir: Path,
    notebooks_dir: str,
    symbol_aliases: dict[str, str],
    direct_imports: dict[str, list[tuple[str, str | None]]],
) -> str:
    """Token-safely rewrite `$` / `$.` / `$..` calls into standalone Python calls/symbols."""
    out: list[str] = []
    i = 0
    n = len(code)
    ns_prefix = f"{namespace}."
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

        j = i + 1
        if j < n and code[j] in ("'", '"', "?"):
            out.append(ch)
            i += 1
            continue
        if j < n and code[j] == "!":
            j += 1
        dot_start = j
        while j < n and code[j] == ".":
            j += 1
        dots = code[dot_start:j]
        m = _DOTTED_NAME.match(code, j)
        if not m:
            out.append(ch)
            i += 1
            continue
        raw_name = dots + m.group(0)
        k = m.end()
        ws = k
        while ws < n and code[ws] in (" ", "\t"):
            ws += 1
        if ws < n and code[ws] == "(":
            close_idx = _scan_balanced_parens(code, ws)
            if close_idx != -1:
                _, target_name = resolve_notebook_path(
                    raw_name,
                    root_dir,
                    notebooks_dir=notebooks_dir,
                    current_dialog=caller_nb_path,
                )
                if target_name != namespace and not target_name.startswith(ns_prefix):
                    raise ValueError(
                        f"Cannot export `${caller_call_name}`: calls `${target_name}` outside namespace `{namespace}`."
                    )
                if target_name not in plans:
                    raise ValueError(
                        f"Cannot export `${caller_call_name}`: referenced sub-notebook `${target_name}` does not exist."
                    )
                callee = plans[target_name]
                py_ident = symbol_aliases[target_name]
                inner_raw = code[ws + 1 : close_idx]
                inner_clean, _, _ = _strip_call_arg_annotations(inner_raw)
                inner_rw = _rewrite_dollar_to_python(
                    inner_clean,
                    caller_nb_path=caller_nb_path,
                    caller_call_name=caller_call_name,
                    namespace=namespace,
                    plans=plans,
                    root_dir=root_dir,
                    notebooks_dir=notebooks_dir,
                    symbol_aliases=symbol_aliases,
                    direct_imports=direct_imports,
                ).strip()

                next_idx = close_idx + 1
                # Named bundle attribute access: `$pkg.mod().sym` -> `from ..pkg.mod import sym` + `sym`
                if callee.is_namespace_bundle and not inner_rw and next_idx < n and code[next_idx] == ".":
                    m_attr = re.match(r"\.([A-Za-z_][A-Za-z0-9_]*)", code[next_idx:])
                    if m_attr and m_attr.group(1) in callee.exported_symbols:
                        attr_name = m_attr.group(1)
                        if target_name != caller_call_name:
                            pair = (attr_name, None)
                            lst = direct_imports.setdefault(target_name, [])
                            if pair not in lst:
                                lst.append(pair)
                        out.append(attr_name)
                        i = next_idx + len(m_attr.group(0))
                        continue

                if target_name != caller_call_name:
                    pair = (callee.primary_symbol, None if py_ident == callee.primary_symbol else py_ident)
                    lst = direct_imports.setdefault(target_name, [])
                    if pair not in lst:
                        lst.append(pair)

                ret_ws = next_idx
                while ret_ws < n and code[ret_ws] in (" ", "\t"):
                    ret_ws += 1
                if code[ret_ws : ret_ws + 2] == "->":
                    scanned_rt, rt_end = _scan_call_return_type(code, ret_ws + 2)
                    if scanned_rt:
                        next_idx = rt_end

                if callee.is_symbol_module and not inner_rw:
                    out.append(py_ident)
                else:
                    out.append(f"{py_ident}({inner_rw})")
                i = next_idx
                continue

        out.append(ch)
        i += 1
    return "".join(out)

def _rewrite_unpack_imports(
    block: str,
    *,
    caller_nb_path: Path,
    caller_call_name: str,
    namespace: str,
    plans: dict[str, _NotebookPlan],
    root_dir: Path,
    notebooks_dir: str,
    direct_imports: dict[str, list[tuple[str, str | None]]],
) -> str:
    """Turn top-level `A, B = $.mod()` (calling a 0-arg symbol-bundle notebook) straight into relative imports."""
    ns_prefix = f"{namespace}."
    kept_lines: list[str] = []
    for ln in block.splitlines():
        if ln != ln.lstrip():  # only top-level unindented bindings
            kept_lines.append(ln)
            continue
        m = _UNPACK_DOLLAR_RE.match(ln.strip())
        if not m:
            kept_lines.append(ln)
            continue
        raw_ref = m.group("ref")
        targets = [t.strip() for t in m.group("targets").split(",") if t.strip()]
        try:
            _, target_name = resolve_notebook_path(
                raw_ref, root_dir, notebooks_dir=notebooks_dir, current_dialog=caller_nb_path
            )
        except ValueError:
            kept_lines.append(ln)
            continue
        if (target_name != namespace and not target_name.startswith(ns_prefix)) or target_name not in plans:
            kept_lines.append(ln)
            continue
        callee = plans[target_name]
        if not callee.is_symbol_module or len(targets) != len(callee.exported_symbols):
            kept_lines.append(ln)
            continue
        if target_name != caller_call_name:
            lst = direct_imports.setdefault(target_name, [])
            for tgt, sym in zip(targets, callee.exported_symbols, strict=True):
                if tgt == "_":
                    continue
                pair = (sym, None if tgt == sym else tgt)
                if pair not in lst:
                    lst.append(pair)
        # Statement is completely replaced by the relative import!
    return "\n".join(kept_lines).strip()

def _is_litlib_zero_arg_call(node: ast.AST) -> str | None:
    """If `node` is `__litlib__.call('<ref>', ...)` with 0 user args, return `<ref>` else None."""
    if not isinstance(node, ast.Call):
        return None
    fn = node.func
    if not (
        isinstance(fn, ast.Attribute)
        and isinstance(fn.value, ast.Name)
        and fn.value.id == "__litlib__"
        and fn.attr == "call"
    ):
        return None
    if len(node.args) != 1 or not (isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
        return None
    if any(kw.arg and not kw.arg.startswith("_") for kw in node.keywords):
        return None
    return node.args[0].value

def _rewrite_namespace_imports(
    blocks: list[str],
    *,
    caller_nb_path: Path,
    caller_call_name: str,
    namespace: str,
    plans: dict[str, _NotebookPlan],
    root_dir: Path,
    notebooks_dir: str,
    direct_imports: dict[str, list[tuple[str, str | None]]],
    module_imports: dict[str, list[tuple[str, str | None]]],
) -> list[str]:
    """Rewrite named `SimpleNamespace` module imports across `blocks` into clean PEP 328 relative imports.

    Supports:
    - `sym = $pkg.mod().sym` / `alias = $pkg.mod().sym` -> `from ..pkg.mod import sym [as alias]`
    - `_m = $pkg.mod()` + `a, b = _m.a, _m.b` (single or multiline) -> `from ..pkg.mod import a, b`
    - `m = $pkg.mod()` used as `m.fn(...)` in the body -> `from ..pkg import mod [as m]`
    """
    if not blocks:
        return blocks
    ns_prefix = f"{namespace}."

    def _resolve_ns_bundle(raw_ref: str) -> tuple[str, _NotebookPlan] | None:
        try:
            _, target_name = resolve_notebook_path(
                raw_ref, root_dir, notebooks_dir=notebooks_dir, current_dialog=caller_nb_path
            )
        except ValueError:
            return None
        if (target_name != namespace and not target_name.startswith(ns_prefix)) or target_name not in plans:
            return None
        callee = plans[target_name]
        if not callee.is_namespace_bundle:
            return None
        return target_name, callee

    # Parse each block individually (tracking bound namespace variables across blocks in order)
    parsed_blocks: list[tuple[str, ast.Module | None]] = []
    for blk in blocks:
        try:
            tree = ast.parse(transform_source(blk, strip_edit=True))
        except SyntaxError:
            tree = None
        parsed_blocks.append((blk, tree))

    ns_vars: dict[str, tuple[str, _NotebookPlan]] = {}
    drop_by_block: list[set[int]] = [set() for _ in blocks]

    for b_idx, (_, tree) in enumerate(parsed_blocks):
        if tree is None:
            continue
        for s_idx, stmt in enumerate(tree.body):
            if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
                continue
            tgt = stmt.targets[0]
            val = stmt.value
            # Pattern 1: `var = $pkg.mod()`
            if isinstance(tgt, ast.Name):
                raw_ref = _is_litlib_zero_arg_call(val)
                if raw_ref is not None:
                    resolved = _resolve_ns_bundle(raw_ref)
                    if resolved is not None:
                        ns_vars[tgt.id] = resolved
                        drop_by_block[b_idx].add(s_idx)
                        continue
            # Pattern 2: `alias = $pkg.mod().attr`
            if isinstance(tgt, ast.Name) and isinstance(val, ast.Attribute):
                raw_ref = _is_litlib_zero_arg_call(val.value)
                if raw_ref is not None:
                    resolved = _resolve_ns_bundle(raw_ref)
                    if resolved is not None and val.attr in resolved[1].exported_symbols:
                        target_name, _ = resolved
                        if target_name != caller_call_name:
                            pair = (val.attr, None if tgt.id == val.attr else tgt.id)
                            lst = direct_imports.setdefault(target_name, [])
                            if pair not in lst:
                                lst.append(pair)
                        drop_by_block[b_idx].add(s_idx)
                        continue
            # Pattern 3: `x = var.attr` or `x, y = var.a, var.b` (single or multiline!)
            pairs_to_extract: list[tuple[str, str, str]] = []
            if isinstance(tgt, ast.Name) and isinstance(val, ast.Attribute) and isinstance(val.value, ast.Name):
                if val.value.id in ns_vars and val.attr in ns_vars[val.value.id][1].exported_symbols:
                    pairs_to_extract.append((val.value.id, val.attr, tgt.id))
            elif (
                isinstance(tgt, (ast.Tuple, ast.List))
                and isinstance(val, (ast.Tuple, ast.List))
                and len(tgt.elts) == len(val.elts)
                and len(tgt.elts) > 0
            ):
                all_ok = True
                for t_el, v_el in zip(tgt.elts, val.elts, strict=True):
                    if (
                        isinstance(t_el, ast.Name)
                        and isinstance(v_el, ast.Attribute)
                        and isinstance(v_el.value, ast.Name)
                        and v_el.value.id in ns_vars
                        and v_el.attr in ns_vars[v_el.value.id][1].exported_symbols
                    ):
                        pairs_to_extract.append((v_el.value.id, v_el.attr, t_el.id))
                    else:
                        all_ok = False
                        break
                if not all_ok:
                    pairs_to_extract = []
            if pairs_to_extract:
                for var_nm, attr_nm, tgt_nm in pairs_to_extract:
                    target_name, _ = ns_vars[var_nm]
                    if target_name != caller_call_name and tgt_nm != "_":
                        pair = (attr_nm, None if tgt_nm == attr_nm else tgt_nm)
                        lst = direct_imports.setdefault(target_name, [])
                        if pair not in lst:
                            lst.append(pair)
                drop_by_block[b_idx].add(s_idx)

    # Check if any bound `ns_vars` name is still referenced in remaining statements (module-style `paths.fn(...)`)
    if ns_vars:
        still_used: set[str] = set()
        for b_idx, (_, tree) in enumerate(parsed_blocks):
            if tree is None:
                continue
            for s_idx, stmt in enumerate(tree.body):
                if s_idx in drop_by_block[b_idx]:
                    continue
                for node in ast.walk(stmt):
                    if isinstance(node, ast.Name) and node.id in ns_vars:
                        still_used.add(node.id)
        for var_nm in sorted(still_used):
            target_name, callee = ns_vars[var_nm]
            if target_name != caller_call_name:
                mod_leaf = callee.module_parts[-1]
                pair = (mod_leaf, None if var_nm == mod_leaf else var_nm)
                lst = module_imports.setdefault(target_name, [])
                if pair not in lst:
                    lst.append(pair)

    out_blocks: list[str] = []
    for b_idx, (blk, tree) in enumerate(parsed_blocks):
        if tree is None or not drop_by_block[b_idx]:
            out_blocks.append(blk)
            continue
        lines = blk.splitlines()
        drop_ranges: list[tuple[int, int]] = []
        for s_idx in drop_by_block[b_idx]:
            st = tree.body[s_idx]
            drop_ranges.append((st.lineno, st.end_lineno or st.lineno))
        kept = [
            ln for lno, ln in enumerate(lines, 1) if not any(lo <= lno <= hi for lo, hi in drop_ranges)
        ]
        cleaned = "\n".join(kept).strip()
        if cleaned:
            out_blocks.append(cleaned)
    return out_blocks

def _strip_unused_simplenamespace_import(blocks: list[str]) -> list[str]:
    """Drop `from types import SimpleNamespace` if `SimpleNamespace` is no longer referenced after stripping `%return`."""
    joined = "\n\n".join(b for b in blocks if b.strip()).strip()
    if not joined or "SimpleNamespace" not in joined:
        return blocks
    try:
        tree = ast.parse(joined)
    except SyntaxError:
        return blocks
    # Check whether `SimpleNamespace` is referenced anywhere outside import statements
    used = False
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            continue
        for node in ast.walk(stmt):
            if isinstance(node, ast.Name) and node.id == "SimpleNamespace":
                used = True
                break
        if used:
            break
    if used:
        return blocks

    out: list[str] = []
    for blk in blocks:
        try:
            bt = ast.parse(blk)
        except SyntaxError:
            out.append(blk)
            continue
        lines = blk.splitlines()
        drop_ranges: list[tuple[int, int]] = []
        replace_lines: dict[int, str] = {}
        for st in bt.body:
            if isinstance(st, ast.ImportFrom) and st.module == "types":
                kept_aliases = [a for a in st.names if (a.asname or a.name) != "SimpleNamespace"]
                if len(kept_aliases) != len(st.names):
                    if not kept_aliases:
                        drop_ranges.append((st.lineno, st.end_lineno or st.lineno))
                    else:
                        drop_ranges.append((st.lineno + 1, st.end_lineno or st.lineno))
                        spec = ", ".join(f"{a.name} as {a.asname}" if a.asname else a.name for a in kept_aliases)
                        replace_lines[st.lineno] = f"from types import {spec}"
        if not drop_ranges and not replace_lines:
            out.append(blk)
            continue
        new_lines: list[str] = []
        for lno, ln in enumerate(lines, 1):
            if lno in replace_lines:
                new_lines.append(replace_lines[lno])
            elif any(lo <= lno <= hi for lo, hi in drop_ranges):
                continue
            else:
                new_lines.append(ln)
        c = "\n".join(new_lines).strip()
        if c:
            out.append(c)
    return out

def _is_declarative_mod_stmt(stmt: ast.stmt, ns_vars: set[str] | None = None) -> bool:
    """Return True if `stmt` is a declarative module-level definition (import, `$` unpack, class, def, constant/type)."""
    if isinstance(stmt, (ast.Import, ast.ImportFrom, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
        return True
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
        return True  # module docstring
    if isinstance(stmt, ast.Assign):
        val = stmt.value
        if _is_litlib_zero_arg_call(val) is not None:
            return True  # `$` import/unpack binding (`A, b = $.mod()` or `_m = $.mod()`)
        if isinstance(val, ast.Attribute) and _is_litlib_zero_arg_call(val.value) is not None:
            return True  # `sym = $.mod().sym`
        if ns_vars:
            if isinstance(val, ast.Attribute) and isinstance(val.value, ast.Name) and val.value.id in ns_vars:
                return True  # `sym = _m.sym`
            if isinstance(val, (ast.Tuple, ast.List)) and val.elts and all(
                isinstance(e, ast.Attribute) and isinstance(e.value, ast.Name) and e.value.id in ns_vars
                for e in val.elts
            ):
                return True  # `a, b = _m.a, _m.b`
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        names = _assigned_names_in_stmt(stmt)
        if not names:
            return False
        # Allow constants (`ALL_CAPS`, `_PRIVATE_CONST`), type aliases (`PascalCase`), or pure constant/literal bindings
        return all(nm.isupper() or nm.startswith("_") or nm[0].isupper() for nm in names)
    return False

def _strip_final_return(blocks: list[str]) -> list[str]:
    """Strip the final top-level `return ...` statement from a symbol module's blocks."""
    joined = "\n\n".join(b for b in blocks if b.strip()).strip()
    if not joined:
        return []
    try:
        tree = ast.parse(joined)
    except SyntaxError:
        return blocks
    if not tree.body or not isinstance(tree.body[-1], ast.Return):
        return blocks
    lines = joined.splitlines()
    start_lno = getattr(tree.body[-1], "lineno", len(lines))
    trimmed = "\n".join(lines[: start_lno - 1]).strip()
    return [trimmed] if trimmed else []

def _extract_returned_symbols(blocks: list[str]) -> tuple[tuple[str, ...] | None, bool, list[str]]:
    """Inspect whether a 0-arg notebook is a declarative symbol/class/constant/SimpleNamespace bundle.

    Imperative 0-arg functions (e.g. `p = ArgumentParser(); p.add_argument(...); return p`) stay normal `def fn():` functions!
    Returns `(returned_names | None, is_namespace_bundle, blocks_without_final_return)`.
    """
    joined = "\n\n".join(b for b in blocks if b.strip()).strip()
    if not joined:
        return None, False, blocks
    try:
        tree = ast.parse(joined)
    except SyntaxError:
        return None, False, blocks
    if not tree.body or not isinstance(tree.body[-1], ast.Return):
        return None, False, blocks

    ns_vars: set[str] = set()
    for stmt in tree.body[:-1]:
        if not _is_declarative_mod_stmt(stmt, ns_vars):
            return None, False, blocks
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and _is_litlib_zero_arg_call(stmt.value) is not None
        ):
            ns_vars.add(stmt.targets[0].id)

    ret_stmt = tree.body[-1]
    val = ret_stmt.value
    names: list[str] = []
    is_ns_bundle = False
    if isinstance(val, ast.Name):
        names = [val.id]
    elif isinstance(val, ast.Tuple) and val.elts and all(isinstance(e, ast.Name) for e in val.elts):
        names = [e.id for e in val.elts if isinstance(e, ast.Name)]
    elif isinstance(val, ast.Call) and not val.args and val.keywords:
        fn = val.func
        is_sn = (isinstance(fn, ast.Name) and fn.id == "SimpleNamespace") or (
            isinstance(fn, ast.Attribute)
            and isinstance(fn.value, ast.Name)
            and fn.value.id == "types"
            and fn.attr == "SimpleNamespace"
        )
        if is_sn and all(kw.arg and isinstance(kw.value, ast.Name) and kw.arg == kw.value.id for kw in val.keywords):
            names = [kw.arg for kw in val.keywords if kw.arg]
            is_ns_bundle = True
        else:
            return None, False, blocks
    else:
        return None, False, blocks

    defined: set[str] = set()
    for stmt in tree.body[:-1]:
        if isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            defined.add(stmt.name)
        elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
            for alias in stmt.names:
                defined.add(alias.asname or alias.name.split(".", 1)[0])
        else:
            defined.update(_assigned_names_in_stmt(stmt))

    if not all(nm in defined for nm in names):
        return None, False, blocks

    lines = joined.splitlines()
    start_lno = getattr(ret_stmt, "lineno", len(lines))
    trimmed = "\n".join(lines[: start_lno - 1]).strip()
    return tuple(names), is_ns_bundle, ([trimmed] if trimmed else [])

def _strip_self_assign_noop(block_code: str, imported_names: set[str]) -> str:
    """Drop trivial `Foo = Foo` statements left over when `Foo = $pkg.Foo()` rewrites to `Foo = Foo`."""
    if not imported_names:
        return block_code
    try:
        tree = ast.parse(block_code)
    except SyntaxError:
        return block_code
    lines = block_code.splitlines()
    drop_ranges: list[tuple[int, int]] = []
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and isinstance(stmt.value, ast.Name)
            and stmt.targets[0].id == stmt.value.id
            and stmt.targets[0].id in imported_names
        ):
            drop_ranges.append((stmt.lineno, stmt.end_lineno or stmt.lineno))
    if not drop_ranges:
        return block_code
    kept: list[str] = []
    for lno, ln in enumerate(lines, 1):
        if any(lo <= lno <= hi for lo, hi in drop_ranges):
            continue
        kept.append(ln)
    return "\n".join(kept).strip()

def _extract_raw_blocks(
    nb: Any,
    parsed_in: ParsedInputs | None,
) -> tuple[list[str], list[str], list[str]]:
    """Return `(future_imports, raw_code_blocks, param_names)` for export."""
    code_cells = [
        (idx, c)
        for idx, c in enumerate(nb.cells)
        if c.cell_type == "code" and not _cell_is_prompt(c) and not _cell_is_skipped(c)
    ]
    any_exported = any(_cell_is_exported(c) for _, c in code_cells)
    inputs_idx: int | None = None
    return_idx: int | None = None
    for idx, c in code_cells:
        if inputs_idx is None and parse_inputs_cell(c.source) is not None:
            inputs_idx = idx
        for ln in c.source.splitlines():
            if parse_return_line(ln) is not None:
                return_idx = idx

    future_imports: list[str] = []
    raw_blocks: list[str] = []
    for idx, c in code_cells:
        is_in = idx == inputs_idx
        is_ret = idx == return_idx
        if any_exported and not (_cell_is_exported(c) or is_in or is_ret):
            continue
        lines = c.source.splitlines()
        cleaned: list[str] = []
        for lno, ln in enumerate(lines):
            if lno == 0 and _EXPORT_DIRECTIVE.match(ln):
                continue
            if is_in and lno == 0 and parse_inputs_cell(c.source) is not None:
                if ln.strip().startswith("%%inputs"):
                    cleaned = []
                    break
                continue
            if _FUTURE_OR_STAR_IMPORT.match(ln):
                s_ln = ln.strip()
                if s_ln.startswith("from __future__"):
                    future_imports.append(s_ln)
                else:
                    cleaned.append(s_ln)
                continue
            ret = parse_return_line(ln)
            if ret is not None:
                indent = ln[: len(ln) - len(ln.lstrip())]
                cleaned.append(f"{indent}return {ret.expr}")
                continue
            cleaned.append(ln)
        block = "\n".join(cleaned).strip()
        if block:
            raw_blocks.append(block)
    return future_imports, raw_blocks, [p.name for p in (parsed_in.params if parsed_in else ())]

def _minimal_pyproject(pkg_name: str) -> str:
    return (
        "[build-system]\n"
        'requires = ["setuptools>=77"]\n'
        'build-backend = "setuptools.build_meta"\n\n'
        "[project]\n"
        f'name = "{pkg_name}"\n'
        'version = "0.1.0"\n'
        f'description = "Exported from litlib notebooks/{pkg_name}/"\n'
        'requires-python = ">=3.11"\n'
        "dependencies = []\n\n"
        "[tool.setuptools.packages.find]\n"
        'where = ["src"]\n'
    )

def _is_auto_exported(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        first_line = path.read_text(encoding="utf-8", errors="replace").splitlines()[:1]
        return bool(first_line and first_line[0].startswith(AUTO_EXPORT_MARKER))
    except OSError:
        return False

def _build_symbol_aliases(cname: str, plan: _NotebookPlan, plans: dict[str, _NotebookPlan]) -> dict[str, str]:
    sym_counts: dict[str, int] = {}
    for other in plans.values():
        sym_counts[other.primary_symbol] = sym_counts.get(other.primary_symbol, 0) + 1
    aliases: dict[str, str] = {}
    for ocname, other in plans.items():
        sym = other.primary_symbol
        if sym_counts[sym] > 1 or (ocname != cname and sym in plan.exported_symbols):
            aliases[ocname] = "_".join(other.module_parts[1:] or other.module_parts)
        else:
            aliases[ocname] = sym
    return aliases

__all__ = ['AUTO_EXPORT_MARKER', '_NotebookPlan', '_first_markdown_doc', '_format_docstring', '_relative_import_stmt', '_rewrite_dollar_to_python', '_rewrite_unpack_imports', '_rewrite_namespace_imports', '_strip_unused_simplenamespace_import', '_strip_final_return', '_extract_returned_symbols', '_strip_self_assign_noop', '_extract_raw_blocks', '_minimal_pyproject', '_is_auto_exported', '_build_symbol_aliases']
