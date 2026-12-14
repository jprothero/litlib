# Auto-exported by litlib from notebooks/litlib/resolver/compiler.ipynb — do not edit by hand

"""Hoisting nbdev-style compiler (`compile_notebook`) and content-hash `sys.modules` loader (`load_compiled_entry`)."""

from __future__ import annotations

from ..transform.parsers import parse_inputs_cell, parse_return_line
from ..transform.rewriter import transform_source
from .codec import _cell_is_exported, _cell_is_prompt, _cell_is_skipped, extract_notebook_signature
from .paths import COMPILER_VERSION, CompiledNotebook, _EXPORT_DIRECTIVE, _FUTURE_OR_STAR_IMPORT, call_name_from_path, resolve_notebook_path

import ast
import hashlib
import importlib.util
import sys
import textwrap
from pathlib import Path
from typing import Any
import nbformat
from nbformat import NotebookNode

def _assigned_names_in_stmt(stmt: ast.AST) -> set[str]:
    """Return top-level target variable names bound by an assignment-like statement."""
    names: set[str] = set()
    targets: list[ast.AST] = []
    if isinstance(stmt, ast.Assign):
        targets.extend(stmt.targets)
    elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
        targets.append(stmt.target)
    elif isinstance(stmt, (ast.For, ast.AsyncFor)):
        targets.append(stmt.target)
    elif isinstance(stmt, (ast.With, ast.AsyncWith)):
        for item in stmt.items:
            if item.optional_vars is not None:
                targets.append(item.optional_vars)
    for t in targets:
        for sub in ast.walk(t):
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                names.add(sub.id)
    return names

def _referenced_free_vars(node: ast.AST) -> set[str]:
    """Return `ast.Name` identifiers loaded inside a `def`/`class` that aren't bound locally within it."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        local_bound: set[str] = set()
        for arg in (
            *node.args.posonlyargs,
            *node.args.args,
            *node.args.kwonlyargs,
            *([node.args.vararg] if node.args.vararg else []),
            *([node.args.kwarg] if node.args.kwarg else []),
        ):
            local_bound.add(arg.arg)
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                local_bound.add(sub.id)
            elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and sub is not node:
                local_bound.add(sub.name)
            elif isinstance(sub, (ast.Import, ast.ImportFrom)):
                for alias in sub.names:
                    local_bound.add(alias.asname or alias.name.split(".", 1)[0])
        loaded = {
            sub.id for sub in ast.walk(node) if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load)
        }
        return loaded - local_bound

    if isinstance(node, ast.ClassDef):
        free: set[str] = set()
        for expr in (*node.decorator_list, *node.bases, *(kw.value for kw in node.keywords)):
            free.update(sub.id for sub in ast.walk(expr) if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load))
        class_bound: set[str] = {node.name}
        for stmt in node.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                class_bound.add(stmt.name)
                free.update(_referenced_free_vars(stmt))
            else:
                class_bound.update(_assigned_names_in_stmt(stmt))
                free.update(
                    sub.id for sub in ast.walk(stmt) if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load)
                )
        return free - class_bound

    return set()

def _extract_stmt_source(block_src: str, stmt: ast.stmt) -> str:
    """Slice the exact source lines for a top-level statement (including decorators)."""
    lines = block_src.splitlines()
    start = getattr(stmt, "lineno", 1)
    decs = getattr(stmt, "decorator_list", None) or []
    if decs:
        start = min(start, *(getattr(d, "lineno", start) for d in decs))
    end = getattr(stmt, "end_lineno", start) or start
    return "\n".join(lines[start - 1 : end]).strip()

def _split_hoistable_block(
    block_rw: str,
    forbidden_names: set[str],
) -> tuple[list[str], list[str], list[str], set[str]]:
    """Split a rewritten code block into `(future_imports, hoisted_defs_and_imports, body_stmts, newly_bound_locals)`.

    Hoists top-level `import` / `from ... import ...`, `class`, and `def` statements that do not close over
    notebook input parameters or local variables so compiled classes preserve identity (`isinstance`, type hints)
    and imports/helpers execute once per module load instead of every call.
    """
    try:
        tree = ast.parse(block_rw)
    except SyntaxError:
        return [], [], [block_rw], set()

    futures: list[str] = []
    hoisted: list[str] = []
    body: list[str] = []
    local_bound: set[str] = set()

    for stmt in tree.body:
        src = _extract_stmt_source(block_rw, stmt)
        if not src:
            continue
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__":
            futures.append(src)
            continue
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            hoisted.append(src)
            continue
        if isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if not (_referenced_free_vars(stmt) & (forbidden_names | local_bound)):
                hoisted.append(src)
                continue
            local_bound.add(stmt.name)
            body.append(src)
            continue
        local_bound.update(_assigned_names_in_stmt(stmt))
        body.append(src)

    return futures, hoisted, body, local_bound

def compile_notebook(
    nb_path: Path,
    root_dir: Path,
    *,
    notebooks_dir: str = "notebooks",
    force: bool = False,
) -> CompiledNotebook:
    """Compile a literate `.ipynb` sub-notebook into `.litlib_cache/compiled/<rel>.py`.

    nbdev-style rule:
    - If ANY code cell is marked `exported=1` (or `#| export`), only exported cells
      (plus the inputs signature & `%return` cell) are compiled into the callable.
    - Otherwise, all non-skipped code cells (never `note` or `prompt` cells) are compiled.
    """
    raw_bytes = nb_path.read_bytes()
    src_hash = hashlib.sha256(raw_bytes).hexdigest()[:16]
    call_name = call_name_from_path(nb_path, root_dir, notebooks_dir)
    rel_slug = call_name.replace(".", "/")
    py_path = Path(root_dir).resolve() / ".litlib_cache" / "compiled" / f"{rel_slug}.py"
    hash_marker = f"# litlib-source-hash: v{COMPILER_VERSION}:{src_hash}"

    nb = nbformat.reads(raw_bytes.decode("utf-8"), as_version=4)
    parsed_in, ret_type = extract_notebook_signature(nb)

    code_cells: list[tuple[int, NotebookNode]] = [
        (idx, c)
        for idx, c in enumerate(nb.cells)
        if c.cell_type == "code" and not _cell_is_prompt(c) and not _cell_is_skipped(c)
    ]
    any_exported = any(_cell_is_exported(c) for _, c in code_cells)

    if not force and py_path.is_file():
        head = py_path.read_text(encoding="utf-8", errors="replace").splitlines()[:3]
        if hash_marker in head:
            return CompiledNotebook(
                call_name=call_name,
                nb_path=nb_path,
                py_path=py_path,
                inputs=parsed_in,
                return_type=ret_type,
                used_exported_filter=any_exported,
                source_hash=src_hash,
            )

    # Identify inputs cell and last return cell
    inputs_idx: int | None = None
    return_idx: int | None = None
    for idx, c in code_cells:
        if inputs_idx is None and parse_inputs_cell(c.source) is not None:
            inputs_idx = idx
        for ln in c.source.splitlines():
            if parse_return_line(ln) is not None:
                return_idx = idx

    future_imports: list[str] = []
    hoisted_blocks: list[str] = []
    body_blocks: list[str] = []
    forbidden_names: set[str] = {p.name for p in (parsed_in.params if parsed_in else ())}

    def _resolve_for_compile(raw_ref: str) -> str:
        if raw_ref.startswith("."):
            return resolve_notebook_path(raw_ref, root_dir, notebooks_dir=notebooks_dir, current_dialog=nb_path)[1]
        return raw_ref

    for idx, c in code_cells:
        is_in = idx == inputs_idx
        is_ret = idx == return_idx
        if any_exported and not (_cell_is_exported(c) or is_in or is_ret):
            continue

        lines = c.source.splitlines()
        cleaned: list[str] = []
        for lno, ln in enumerate(lines):
            # Drop `#| export` header line
            if lno == 0 and _EXPORT_DIRECTIVE.match(ln):
                continue
            # Drop `%inputs` / `%%inputs` / `# inputs:` declaration (moved to function signature)
            if is_in and lno == 0 and parse_inputs_cell(c.source) is not None:
                if ln.strip().startswith("%%inputs"):
                    # Entire %%inputs cell is just parameter specs
                    cleaned = []
                    break
                continue
            # Hoist `from __future__ import ...` or `from mod import *` to module top-level
            if _FUTURE_OR_STAR_IMPORT.match(ln):
                s_ln = ln.strip()
                if s_ln.startswith("from __future__"):
                    future_imports.append(s_ln)
                else:
                    hoisted_blocks.append(s_ln)
                continue
            # Rewrite `%return expr` into native Python `return (expr)`
            ret = parse_return_line(ln)
            if ret is not None:
                expr_rw = transform_source(ret.expr, strip_edit=True, resolve_name=_resolve_for_compile).strip()
                indent = ln[: len(ln) - len(ln.lstrip())]
                cleaned.append(f"{indent}return ({expr_rw})")
                continue
            cleaned.append(ln)

        block_raw = "\n".join(cleaned).strip()
        if not block_raw:
            continue
        block_rw = transform_source(block_raw, strip_edit=True, resolve_name=_resolve_for_compile)
        futs, hoists, b_stmts, newly_bound = _split_hoistable_block(block_rw, forbidden_names)
        future_imports.extend(futs)
        if hoists:
            hoisted_blocks.append(f"# --- cell {idx} (hoisted) ---\n" + "\n\n".join(hoists))
        if b_stmts:
            body_blocks.append(f"# --- cell {idx} ---\n" + "\n".join(b_stmts))
        forbidden_names.update(newly_bound)

    params_list = [p.format_param() for p in (parsed_in.params if parsed_in else ())]
    params_sig = ", ".join(params_list)
    if params_sig:
        full_sig = f"{params_sig}, *, __litlib__=None"
    else:
        full_sig = "*, __litlib__=None"

    entry_prefix = 'if __litlib__ is not None:\n    globals()["__litlib__"] = __litlib__'
    body_code = f"{entry_prefix}\n\n" + ("\n\n".join(body_blocks) if body_blocks else "return None")
    indented_body = textwrap.indent(body_code, "    ")

    header_lines = [
        f"# Auto-compiled by litlib from {call_name}.ipynb",
        hash_marker,
    ]
    if future_imports:
        header_lines.extend(dict.fromkeys(future_imports))
    header_lines.append("")
    header_lines.append("__litlib__ = None")
    if hoisted_blocks:
        header_lines.append("")
        header_lines.append("\n\n".join(hoisted_blocks))
    header_lines.append("")
    header_lines.append(f"def _litlib_entry({full_sig}):")
    header_lines.append(indented_body)
    header_lines.append("")
    py_source = "\n".join(header_lines)

    # Validate syntax BEFORE writing to cache so broken code is never cached!
    compile(py_source, str(py_path), "exec")
    py_path.parent.mkdir(parents=True, exist_ok=True)
    py_path.write_text(py_source, encoding="utf-8")

    return CompiledNotebook(
        call_name=call_name,
        nb_path=nb_path,
        py_path=py_path,
        inputs=parsed_in,
        return_type=ret_type,
        used_exported_filter=any_exported,
        source_hash=src_hash,
    )

def load_compiled_entry(compiled: CompiledNotebook, *, runtime: Any = None) -> Any:
    """Import `_litlib_entry` cleanly from a compiled `.py` file (cached in `sys.modules` by content hash).

    Caching by `(call_name, source_hash)` preserves class/function object identity across calls (so
    `$pkg.MyClass() is $pkg.MyClass()` and `isinstance` work cleanly) while invalidating on any edit.
    """
    mod_prefix = f"_litlib_compiled_{compiled.call_name.replace('.', '_')}_"
    mod_name = f"{mod_prefix}{compiled.source_hash}"
    mod = sys.modules.get(mod_name)
    if mod is None:
        # Evict any older compiled versions of this same notebook before loading the new hash
        for old_name in [k for k in sys.modules if k.startswith(mod_prefix)]:
            sys.modules.pop(old_name, None)
        spec = importlib.util.spec_from_file_location(mod_name, str(compiled.py_path))
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not load compiled module at {compiled.py_path}")
        mod = importlib.util.module_from_spec(spec)
        if runtime is not None:
            mod.__litlib__ = runtime  # type: ignore[attr-defined]
        sys.modules[mod_name] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception:
            sys.modules.pop(mod_name, None)
            raise
    if runtime is not None:
        mod.__litlib__ = runtime  # type: ignore[attr-defined]
    return mod._litlib_entry

__all__ = ['_assigned_names_in_stmt', '_split_hoistable_block', 'compile_notebook', 'load_compiled_entry']
