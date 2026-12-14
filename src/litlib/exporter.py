"""Pure-`$` standalone package exporter (`litlib export <namespace> --out <dir>`).

Generates clean, zero-`litlib`-dependency Python packages from `notebooks/<namespace>/**/*.ipynb`:
- Function `$` notebooks -> top-level `def <name>(<params>) -> <ret>:` with hoisted imports/helpers.
- Class / constant / multi-symbol `$` notebooks (0-arg, `%return Sym` or `%return (Sym1, Sym2, ...)`) ->
  top-level module definitions with NO wrapper function, rewriting callers' `$pkg.Sym()` / `A, B = $.mod()`
  into clean PEP 328 relative imports (`from .mod import A, B`).
- Optional `__init__.ipynb` inside a package folder controls that package's `__init__.py` exports cleanly.
- Subpackages exporting `main` automatically receive a thin `__main__.py` so `python -m <pkg>.<subpkg>` works.
- Safe target-repo overwrites: stamps generated `.py` files with `AUTO_EXPORT_MARKER` and never clobbers
  hand-maintained files (`README.md`, `LICENSE`, `.github/`, existing `pyproject.toml`, or unstamped `.py`).
"""

from __future__ import annotations

import ast
import re
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from litlib.resolver import (
    _EXPORT_DIRECTIVE,
    _FUTURE_OR_STAR_IMPORT,
    _assigned_names_in_stmt,
    _cell_is_exported,
    _cell_is_prompt,
    _cell_is_skipped,
    _prune_empty_parents,
    _split_hoistable_block,
    call_name_from_path,
    extract_notebook_signature,
    iter_prefix_notebooks,
    notebook_to_messages,
    notebooks_root,
    read_notebook,
    resolve_notebook_path,
)
from litlib.transform import (
    _DOTTED_NAME,
    ParsedInputs,
    _scan_balanced_parens,
    _scan_call_return_type,
    _skip_string,
    _strip_call_arg_annotations,
    parse_inputs_cell,
    parse_return_line,
    transform_source,
)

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


def export_namespace(
    root_dir: Path | str,
    namespace: str,
    out_dir: Path | str,
    *,
    notebooks_dir: str = "notebooks",
    force: bool = False,
    dry_run: bool = False,
    scaffold_pyproject: bool = True,
) -> dict[str, Any]:
    """Export `notebooks/<namespace>/**/*.ipynb` to a standalone zero-`litlib` Python package under `out_dir`."""
    root = Path(root_dir).resolve()
    out = Path(out_dir).resolve()
    clean_ns = namespace.strip().lstrip("$!").strip("/\\.").replace("/", ".")
    if not clean_ns:
        raise ValueError("Namespace must be non-empty (e.g. 'toy' or 'litlib').")
    pkg_name = clean_ns.split(".")[-1]

    nb_paths = iter_prefix_notebooks(root, clean_ns, notebooks_dir=notebooks_dir)
    if not nb_paths:
        raise FileNotFoundError(f"No public notebooks found under {notebooks_dir}/{clean_ns.replace('.', '/')}/")

    # Pass 1: inspect every notebook to classify symbol/bundle modules vs function modules
    plans: dict[str, _NotebookPlan] = {}
    raw_blocks_by_nb: dict[str, tuple[list[str], list[str], list[str]]] = {}
    for p in nb_paths:
        cname = call_name_from_path(p, root, notebooks_dir)
        rel_nb = p.resolve().relative_to(root).as_posix()
        nb = read_notebook(p)
        parsed_in, ret_type = extract_notebook_signature(nb)
        doc = _first_markdown_doc(nb)
        futs, raw_blks, param_names = _extract_raw_blocks(nb, parsed_in)
        raw_blocks_by_nb[cname] = (futs, raw_blks, param_names)

        ast_safe_blks = [transform_source(blk, strip_edit=True) for blk in raw_blks]
        ret_syms, is_ns_bundle, _ = _extract_returned_symbols(ast_safe_blks)
        is_symbol_mod = (not parsed_in or not parsed_in.params) and ret_syms is not None

        if cname == clean_ns:
            mod_parts = (pkg_name,)
        else:
            suffix_parts = cname[len(clean_ns) + 1 :].split(".")
            mod_parts = (pkg_name, *suffix_parts)

        exported_syms = ret_syms if (is_symbol_mod and ret_syms) else (mod_parts[-1],)
        plans[cname] = _NotebookPlan(
            call_name=cname,
            rel_nb_path=rel_nb,
            nb_path=p,
            module_parts=mod_parts,
            exported_symbols=exported_syms,
            is_symbol_module=is_symbol_mod,
            is_namespace_bundle=is_symbol_mod and is_ns_bundle,
            docstring=doc,
            parsed_inputs=parsed_in,
            return_type=ret_type,
        )

    # Pass 2: rewrite `$` calls into standalone Python + PEP 328 relative imports and build module sources
    generated_files: dict[Path, str] = {}
    pkg_root = out / "src" / pkg_name

    for cname, plan in sorted(plans.items()):
        futs, raw_blks, param_names = raw_blocks_by_nb[cname]
        aliases = _build_symbol_aliases(cname, plan, plans)
        direct_imports: dict[str, list[tuple[str, str | None]]] = {}
        module_imports: dict[str, list[tuple[str, str | None]]] = {}

        ns_rewritten_blks = _rewrite_namespace_imports(
            raw_blks,
            caller_nb_path=plan.nb_path,
            caller_call_name=cname,
            namespace=clean_ns,
            plans=plans,
            root_dir=root,
            notebooks_dir=notebooks_dir,
            direct_imports=direct_imports,
            module_imports=module_imports,
        )
        rewritten_blks: list[str] = []
        for blk in ns_rewritten_blks:
            blk_unpacked = _rewrite_unpack_imports(
                blk,
                caller_nb_path=plan.nb_path,
                caller_call_name=cname,
                namespace=clean_ns,
                plans=plans,
                root_dir=root,
                notebooks_dir=notebooks_dir,
                direct_imports=direct_imports,
            )
            if not blk_unpacked:
                continue
            rw = _rewrite_dollar_to_python(
                blk_unpacked,
                caller_nb_path=plan.nb_path,
                caller_call_name=cname,
                namespace=clean_ns,
                plans=plans,
                root_dir=root,
                notebooks_dir=notebooks_dir,
                symbol_aliases=aliases,
                direct_imports=direct_imports,
            )
            rewritten_blks.append(rw)

        imported_ident_set = {
            (alias or sym) for pairs in direct_imports.values() for sym, alias in pairs
        } | {
            (alias or sym) for pairs in module_imports.values() for sym, alias in pairs
        }
        plan.referenced_callees = (set(direct_imports.keys()) | set(module_imports.keys())) - {cname}
        rel_import_stmts = [
            _relative_import_stmt(plan.module_parts, plans[c].module_parts, sorted(direct_imports[c]))
            for c in plan.referenced_callees
            if direct_imports.get(c)
        ]
        for c in plan.referenced_callees:
            if module_imports.get(c):
                rel_import_stmts.append(
                    _relative_import_stmt(plan.module_parts, plans[c].module_parts[:-1], sorted(module_imports[c]))
                )
        rel_imports = sorted(rel_import_stmts)

        header = f"{AUTO_EXPORT_MARKER} from {plan.rel_nb_path} — do not edit by hand"
        sections: list[str] = [header]
        dedup_futures = list(dict.fromkeys(futs))

        if plan.is_symbol_module:
            if plan.docstring:
                sections.append(_format_docstring(plan.docstring))
            if dedup_futures:
                sections.append("\n".join(dedup_futures))
            if rel_imports:
                sections.append("\n".join(rel_imports))
            cleaned_blks = [
                c_blk for blk in rewritten_blks if (c_blk := _strip_self_assign_noop(blk, imported_ident_set))
            ]
            mod_body_blks = _strip_final_return(cleaned_blks)
            if plan.is_namespace_bundle:
                mod_body_blks = _strip_unused_simplenamespace_import(mod_body_blks)
            if mod_body_blks:
                sections.append("\n\n".join(mod_body_blks))
        else:
            forbidden = set(param_names)
            all_futures = list(dedup_futures)
            hoisted_blocks: list[str] = []
            body_blocks: list[str] = []
            for blk in rewritten_blks:
                blk_clean = _strip_self_assign_noop(blk, imported_ident_set)
                if not blk_clean:
                    continue
                b_futs, b_hoists, b_stmts, newly = _split_hoistable_block(blk_clean, forbidden)
                all_futures.extend(b_futs)
                hoisted_blocks.extend(b_hoists)
                body_blocks.extend(b_stmts)
                forbidden.update(newly)

            dedup_all_futs = list(dict.fromkeys(all_futures))
            if dedup_all_futs:
                sections.append("\n".join(dedup_all_futs))
            if rel_imports:
                sections.append("\n".join(rel_imports))
            if hoisted_blocks:
                sections.append("\n\n".join(hoisted_blocks))

            params_list = [p.format_param() for p in (plan.parsed_inputs.params if plan.parsed_inputs else ())]
            ret_ann = f" -> {plan.return_type}" if plan.return_type else ""
            fn_sig = f"def {plan.primary_symbol}({', '.join(params_list)}){ret_ann}:"
            fn_lines: list[str] = []
            if plan.docstring:
                fn_lines.append(_format_docstring(plan.docstring))
            if body_blocks:
                fn_lines.extend(body_blocks)
            else:
                fn_lines.append("return None")
            fn_code = fn_sig + "\n" + textwrap.indent("\n".join(fn_lines), "    ")
            sections.append(fn_code)

        sections.append(f"__all__ = {list(plan.exported_symbols)!r}")
        py_src = "\n\n".join(s for s in sections if s).rstrip() + "\n"

        rel_py = Path(*plan.module_parts[1:]).with_suffix(".py") if len(plan.module_parts) > 1 else Path(f"{pkg_name}.py")
        target_py = pkg_root / rel_py
        compile(py_src, str(target_py), "exec")
        generated_files[target_py] = py_src

    # Pass 3: generate `__init__.py` (using optional `__init__.ipynb` if present!) + `__main__.py` if `main` exported
    pkg_dirs: dict[Path, tuple[list[tuple[str, tuple[str, ...]]], set[str]]] = {pkg_root: ([], set())}
    for plan in sorted(plans.values(), key=lambda x: x.module_parts):
        if len(plan.module_parts) == 1:
            continue
        cur_dir = pkg_root
        for sub in plan.module_parts[1:-1]:
            pkg_dirs.setdefault(cur_dir, ([], set()))[1].add(sub)
            cur_dir = cur_dir / sub
            pkg_dirs.setdefault(cur_dir, ([], set()))
        pkg_dirs.setdefault(cur_dir, ([], set()))[0].append((plan.module_parts[-1], plan.exported_symbols))

    nb_ns_root = notebooks_root(root, notebooks_dir).joinpath(*clean_ns.split("."))
    for pdir, (mod_syms, subpkgs) in sorted(pkg_dirs.items()):
        rel_sub = pdir.relative_to(pkg_root)
        custom_init_nb = nb_ns_root / rel_sub / "__init__.ipynb" if rel_sub.parts else nb_ns_root / "__init__.ipynb"
        init_path = pdir / "__init__.py"
        exported_in_dir: set[str] = set()

        if custom_init_nb.is_file():
            init_nb = read_notebook(custom_init_nb)
            init_doc = _first_markdown_doc(init_nb)
            i_futs, i_blks, _ = _extract_raw_blocks(init_nb, None)
            pkg_parts = (pkg_name, *rel_sub.parts, "__init__")
            init_plan = _NotebookPlan(
                call_name=".".join(pkg_parts),
                rel_nb_path=custom_init_nb.resolve().relative_to(root).as_posix(),
                nb_path=custom_init_nb,
                module_parts=pkg_parts,
                exported_symbols=(),
                is_symbol_module=True,
                is_namespace_bundle=False,
                docstring=init_doc,
                parsed_inputs=None,
                return_type=None,
            )
            i_aliases = _build_symbol_aliases(init_plan.call_name, init_plan, plans)
            i_imports: dict[str, list[tuple[str, str | None]]] = {}
            i_mod_imports: dict[str, list[tuple[str, str | None]]] = {}
            i_ns_blks = _rewrite_namespace_imports(
                i_blks,
                caller_nb_path=custom_init_nb,
                caller_call_name=init_plan.call_name,
                namespace=clean_ns,
                plans=plans,
                root_dir=root,
                notebooks_dir=notebooks_dir,
                direct_imports=i_imports,
                module_imports=i_mod_imports,
            )
            i_rw: list[str] = []
            for blk in i_ns_blks:
                blk_u = _rewrite_unpack_imports(
                    blk,
                    caller_nb_path=custom_init_nb,
                    caller_call_name=init_plan.call_name,
                    namespace=clean_ns,
                    plans=plans,
                    root_dir=root,
                    notebooks_dir=notebooks_dir,
                    direct_imports=i_imports,
                )
                if not blk_u:
                    continue
                i_rw.append(
                    _rewrite_dollar_to_python(
                        blk_u,
                        caller_nb_path=custom_init_nb,
                        caller_call_name=init_plan.call_name,
                        namespace=clean_ns,
                        plans=plans,
                        root_dir=root,
                        notebooks_dir=notebooks_dir,
                        symbol_aliases=i_aliases,
                        direct_imports=i_imports,
                    )
                )
            i_imported_idents = {
                (alias or sym) for pairs in i_imports.values() for sym, alias in pairs
            } | {
                (alias or sym) for pairs in i_mod_imports.values() for sym, alias in pairs
            }
            i_rw = [c_b for b in i_rw if (c_b := _strip_self_assign_noop(b, i_imported_idents))]
            i_rel_stmts = [
                _relative_import_stmt(pkg_parts, plans[c].module_parts, sorted(i_imports[c]))
                for c in i_imports
                if i_imports.get(c)
            ]
            for c in i_mod_imports:
                if i_mod_imports.get(c):
                    i_rel_stmts.append(
                        _relative_import_stmt(pkg_parts, plans[c].module_parts[:-1], sorted(i_mod_imports[c]))
                    )
            i_rel_imports = sorted(i_rel_stmts)
            i_sections: list[str] = [f"{AUTO_EXPORT_MARKER} from {init_plan.rel_nb_path} — do not edit by hand"]
            if init_doc:
                i_sections.append(_format_docstring(init_doc))
            if i_futs:
                i_sections.append("\n".join(dict.fromkeys(i_futs)))
            if i_rel_imports:
                i_sections.append("\n".join(i_rel_imports))
            if i_rw:
                i_sections.append("\n\n".join(i_rw))
            init_src = "\n\n".join(s for s in i_sections if s).rstrip() + "\n"
            exported_in_dir.update(sym for _, syms in mod_syms for sym in syms)
        else:
            lines = [f"{AUTO_EXPORT_MARKER} — do not edit by hand", ""]
            all_names: list[str] = []
            for mod_stem, syms in sorted(mod_syms):
                lines.append(f"from .{mod_stem} import {', '.join(syms)}")
                all_names.extend(syms)
                exported_in_dir.update(syms)
            for sub in sorted(subpkgs):
                lines.append(f"from . import {sub}")
                all_names.append(sub)
            lines.append("")
            lines.append(f"__all__ = {all_names!r}")
            init_src = "\n".join(lines).rstrip() + "\n"

        compile(init_src, str(init_path), "exec")
        generated_files[init_path] = init_src

        if "main" in exported_in_dir and rel_sub.parts:
            main_path = pdir / "__main__.py"
            main_src = (
                f"{AUTO_EXPORT_MARKER} — do not edit by hand\n\n"
                "from . import main\n\n"
                'if __name__ == "__main__":\n'
                "    raise SystemExit(main())\n"
            )
            compile(main_src, str(main_path), "exec")
            generated_files[main_path] = main_src

    # Safety check: refuse to overwrite hand-written `.py` files lacking `AUTO_EXPORT_MARKER` unless `force=True`
    if not force:
        for fpath in generated_files:
            if fpath.exists() and not _is_auto_exported(fpath):
                raise FileExistsError(
                    f"Refusing to overwrite hand-maintained file {fpath} (pass force=True / --force to overwrite)."
                )

    pruned: list[str] = []
    if pkg_root.is_dir():
        for existing_py in sorted(pkg_root.rglob("*.py")):
            if existing_py.resolve() not in {p.resolve() for p in generated_files} and _is_auto_exported(existing_py):
                pruned.append(existing_py.relative_to(out).as_posix())
                if not dry_run:
                    existing_py.unlink()
                    _prune_empty_parents(existing_py, pkg_root)

    written: list[str] = []
    unchanged: list[str] = []
    for fpath, content in sorted(generated_files.items()):
        rel_str = fpath.relative_to(out).as_posix()
        written.append(rel_str)
        if not dry_run:
            if fpath.is_file() and fpath.read_text(encoding="utf-8") == content:
                unchanged.append(rel_str)
            else:
                fpath.parent.mkdir(parents=True, exist_ok=True)
                fpath.write_text(content, encoding="utf-8", newline="\n")

    pyproject_path = out / "pyproject.toml"
    scaffolded_pyproject = False
    if scaffold_pyproject and not pyproject_path.exists():
        scaffolded_pyproject = True
        if not dry_run:
            pyproject_path.parent.mkdir(parents=True, exist_ok=True)
            pyproject_path.write_text(_minimal_pyproject(pkg_name), encoding="utf-8", newline="\n")

    return {
        "namespace": clean_ns,
        "package": pkg_name,
        "out_dir": str(out),
        "written": written,
        "unchanged": unchanged,
        "pruned": pruned,
        "scaffolded_pyproject": scaffolded_pyproject,
        "modules": {
            cname: {
                "symbol": p.primary_symbol,
                "symbols": list(p.exported_symbols),
                "kind": "symbol" if p.is_symbol_module else "function",
                "callees": sorted(p.referenced_callees),
            }
            for cname, p in sorted(plans.items())
        },
        "dry_run": dry_run,
    }
