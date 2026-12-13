"""Pure-`$` standalone package exporter (`litlib export <namespace> --out <dir>`).

Generates clean, zero-`litlib`-dependency Python packages from `notebooks/<namespace>/**/*.ipynb`:
- Function `$` notebooks -> top-level `def <name>(<params>) -> <ret>:` with hoisted imports/helpers.
- Class / symbol `$` notebooks (0-arg, `%return <HoistedSymbol>`) -> top-level `class <Symbol>:` (no wrapper).
- Internal `$` / `$.` / `$..` calls -> idiomatic relative Python imports (`from .scale import scale`).
- Safe target-repo overwrites: stamps generated `.py` files with `AUTO_EXPORT_MARKER` and never clobbers
  hand-maintained files (`README.md`, `LICENSE`, `.github/`, existing `pyproject.toml`, or unstamped `.py`).
"""

from __future__ import annotations

import ast
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from litlib.resolver import (
    _EXPORT_DIRECTIVE,
    _FUTURE_OR_STAR_IMPORT,
    _cell_is_exported,
    _cell_is_prompt,
    _cell_is_skipped,
    _prune_empty_parents,
    _split_hoistable_block,
    call_name_from_path,
    extract_notebook_signature,
    iter_prefix_notebooks,
    notebook_to_messages,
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
)

AUTO_EXPORT_MARKER = "# Auto-exported by litlib"


@dataclass
class _NotebookPlan:
    call_name: str
    rel_nb_path: str
    nb_path: Path
    module_parts: tuple[str, ...]  # e.g. ("toy", "scale") or ("toy", "sub", "deep")
    primary_symbol: str  # e.g. "scale" or "RunningStats"
    is_symbol_module: bool  # True for 0-arg `%return <HoistedSymbol>` notebooks
    docstring: str
    parsed_inputs: ParsedInputs | None
    return_type: str | None
    future_imports: list[str] = field(default_factory=list)
    hoisted_blocks: list[str] = field(default_factory=list)
    body_blocks: list[str] = field(default_factory=list)
    referenced_callees: set[str] = field(default_factory=set)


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


def _relative_import_stmt(caller_mod_parts: tuple[str, ...], callee_mod_parts: tuple[str, ...], symbol: str, alias: str | None = None) -> str:
    """Build a PEP 328 relative import from `caller_mod_parts` to `callee_mod_parts.symbol`."""
    caller_pkg = caller_mod_parts[:-1]
    common = 0
    for a, b in zip(caller_pkg, callee_mod_parts, strict=False):
        if a == b:
            common += 1
        else:
            break
    dots = "." * (len(caller_pkg) - common + 1)
    tail = ".".join(callee_mod_parts[common:])
    as_part = f" as {alias}" if (alias and alias != symbol) else ""
    return f"from {dots}{tail} import {symbol}{as_part}"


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
    used_callees: set[str],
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
        # Ignore bare `$"..."` / `$?"..."` (leave untouched if somehow present)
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
                used_callees.add(target_name)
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
                    used_callees=used_callees,
                ).strip()

                # Skip optional trailing `-> ReturnType` right after `$fn(...)`
                next_idx = close_idx + 1
                ret_ws = next_idx
                while ret_ws < n and code[ret_ws] in (" ", "\t"):
                    ret_ws += 1
                if code[ret_ws : ret_ws + 2] == "->":
                    scanned_rt, rt_end = _scan_call_return_type(code, ret_ws + 2)
                    if scanned_rt:
                        next_idx = rt_end

                # Pure-`$` 0-arg symbol notebook (`RunningStats = $toy.RunningStats()`): emit `RunningStats` directly!
                if callee.is_symbol_module and not inner_rw:
                    out.append(py_ident)
                else:
                    out.append(f"{py_ident}({inner_rw})")
                i = next_idx
                continue

        out.append(ch)
        i += 1
    return "".join(out)


def _extract_single_returned_name(body_blocks: list[str]) -> str | None:
    """If `body_blocks` is solely `return <Ident>` (or `return (<Ident>)`), return `<Ident>`, else `None`."""
    joined = "\n".join(body_blocks).strip()
    if not joined:
        return None
    try:
        tree = ast.parse(joined)
    except SyntaxError:
        return None
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.Return):
        return None
    val = tree.body[0].value
    if isinstance(val, ast.Name):
        return val.id
    return None


def _hoisted_defined_names(hoisted_blocks: list[str]) -> set[str]:
    names: set[str] = set()
    for blk in hoisted_blocks:
        try:
            tree = ast.parse(blk)
        except SyntaxError:
            continue
        for stmt in tree.body:
            if isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                names.add(stmt.name)
    return names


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
    """Return `(future_imports, raw_code_blocks, return_exprs_already_rewritten_blocks)` for export."""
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

    # Pass 1: inspect every notebook to classify symbol modules (`class RunningStats`) vs function modules (`def scale`)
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

        # Preliminary classification using dummy placeholder for `$` calls so AST parses cleanly
        forbidden = set(param_names)
        prelim_hoisted: list[str] = []
        prelim_body: list[str] = []
        for blk in raw_blks:
            # Replace `$...(...)` with dummy `_call(...)` only for structural hoist classification
            from litlib.transform import transform_source

            blk_ast_safe = transform_source(blk, strip_edit=True)
            _, h_stmts, b_stmts, newly = _split_hoistable_block(blk_ast_safe, forbidden)
            prelim_hoisted.extend(h_stmts)
            prelim_body.extend(b_stmts)
            forbidden.update(newly)

        hoisted_defs = _hoisted_defined_names(prelim_hoisted)
        ret_sym = _extract_single_returned_name(prelim_body)
        is_symbol_mod = (
            (not parsed_in or not parsed_in.params)
            and ret_sym is not None
            and ret_sym in hoisted_defs
        )

        # Derive package-relative module parts (rooted at `pkg_name`)
        if cname == clean_ns:
            mod_parts = (pkg_name,)
        else:
            suffix_parts = cname[len(clean_ns) + 1 :].split(".")
            mod_parts = (pkg_name, *suffix_parts)

        primary = ret_sym if (is_symbol_mod and ret_sym) else mod_parts[-1]
        plans[cname] = _NotebookPlan(
            call_name=cname,
            rel_nb_path=rel_nb,
            nb_path=p,
            module_parts=mod_parts,
            primary_symbol=primary,
            is_symbol_module=is_symbol_mod,
            docstring=doc,
            parsed_inputs=parsed_in,
            return_type=ret_type,
        )

    # Pass 2: rewrite `$` calls into standalone Python + relative imports and build module sources
    generated_files: dict[Path, str] = {}
    pkg_root = out / "src" / pkg_name

    # Build disambiguated local alias map for callees per caller
    for cname, plan in sorted(plans.items()):
        futs, raw_blks, param_names = raw_blocks_by_nb[cname]
        # Disambiguate callee symbols if two different modules share the same primary symbol name
        sym_counts: dict[str, int] = {}
        for other in plans.values():
            sym_counts[other.primary_symbol] = sym_counts.get(other.primary_symbol, 0) + 1
        aliases: dict[str, str] = {}
        for ocname, other in plans.items():
            sym = other.primary_symbol
            if sym_counts[sym] > 1 or (ocname != cname and sym == plan.primary_symbol):
                aliases[ocname] = "_".join(other.module_parts[1:] or other.module_parts)
            else:
                aliases[ocname] = sym

        used_callees: set[str] = set()
        rewritten_blks: list[str] = []
        for blk in raw_blks:
            rw = _rewrite_dollar_to_python(
                blk,
                caller_nb_path=plan.nb_path,
                caller_call_name=cname,
                namespace=clean_ns,
                plans=plans,
                root_dir=root,
                notebooks_dir=notebooks_dir,
                symbol_aliases=aliases,
                used_callees=used_callees,
            )
            rewritten_blks.append(rw)

        imported_ident_set = {aliases[c] for c in used_callees if c != cname}
        forbidden = set(param_names)
        all_futures = list(futs)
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

        plan.referenced_callees = used_callees - {cname}
        rel_imports = sorted(
            _relative_import_stmt(plan.module_parts, plans[c].module_parts, plans[c].primary_symbol, aliases[c])
            for c in plan.referenced_callees
        )

        # Assemble clean standalone `.py` file
        header = f"{AUTO_EXPORT_MARKER} from {plan.rel_nb_path} — do not edit by hand"
        sections: list[str] = [header]
        if plan.is_symbol_module and plan.docstring:
            sections.append(_format_docstring(plan.docstring))
        dedup_futures = list(dict.fromkeys(all_futures))
        if dedup_futures:
            sections.append("\n".join(dedup_futures))
        if rel_imports:
            sections.append("\n".join(rel_imports))
        if hoisted_blocks:
            sections.append("\n\n".join(hoisted_blocks))

        if not plan.is_symbol_module:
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

        sections.append(f'__all__ = ["{plan.primary_symbol}"]')
        py_src = "\n\n".join(s for s in sections if s).rstrip() + "\n"

        rel_py = Path(*plan.module_parts[1:]).with_suffix(".py") if len(plan.module_parts) > 1 else Path(f"{pkg_name}.py")
        target_py = pkg_root / rel_py
        # Validate syntax BEFORE touching disk!
        compile(py_src, str(target_py), "exec")
        generated_files[target_py] = py_src

    # Pass 3: generate `__init__.py` for `pkg_root` and every exported subpackage directory
    pkg_dirs: dict[Path, tuple[list[tuple[str, str]], set[str]]] = {pkg_root: ([], set())}
    for plan in sorted(plans.values(), key=lambda x: x.module_parts):
        if len(plan.module_parts) == 1:
            continue
        cur_dir = pkg_root
        for sub in plan.module_parts[1:-1]:
            pkg_dirs.setdefault(cur_dir, ([], set()))[1].add(sub)
            cur_dir = cur_dir / sub
            pkg_dirs.setdefault(cur_dir, ([], set()))
        pkg_dirs.setdefault(cur_dir, ([], set()))[0].append((plan.module_parts[-1], plan.primary_symbol))

    for pdir, (mod_syms, subpkgs) in sorted(pkg_dirs.items()):
        init_path = pdir / "__init__.py"
        lines = [f"{AUTO_EXPORT_MARKER} — do not edit by hand", ""]
        all_names: list[str] = []
        for mod_stem, sym in sorted(mod_syms):
            lines.append(f"from .{mod_stem} import {sym}")
            all_names.append(sym)
        for sub in sorted(subpkgs):
            lines.append(f"from . import {sub}")
            all_names.append(sub)
        lines.append("")
        lines.append(f"__all__ = {all_names!r}")
        init_src = "\n".join(lines).rstrip() + "\n"
        compile(init_src, str(init_path), "exec")
        generated_files[init_path] = init_src

    # Safety check: refuse to overwrite hand-written `.py` files lacking `AUTO_EXPORT_MARKER` unless `force=True`
    if not force:
        for fpath in generated_files:
            if fpath.exists() and not _is_auto_exported(fpath):
                raise FileExistsError(
                    f"Refusing to overwrite hand-maintained file {fpath} (pass force=True / --force to overwrite)."
                )

    # Identify stale auto-exported `.py` files under `pkg_root` to prune cleanly
    pruned: list[str] = []
    if pkg_root.is_dir():
        for existing_py in sorted(pkg_root.rglob("*.py")):
            if existing_py.resolve() not in {p.resolve() for p in generated_files} and _is_auto_exported(existing_py):
                pruned.append(existing_py.relative_to(out).as_posix())
                if not dry_run:
                    existing_py.unlink()
                    _prune_empty_parents(existing_py, pkg_root)

    written: list[str] = []
    for fpath, content in sorted(generated_files.items()):
        written.append(fpath.relative_to(out).as_posix())
        if not dry_run:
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
        "pruned": pruned,
        "scaffolded_pyproject": scaffolded_pyproject,
        "modules": {
            cname: {
                "symbol": p.primary_symbol,
                "kind": "symbol" if p.is_symbol_module else "function",
                "callees": sorted(p.referenced_callees),
            }
            for cname, p in sorted(plans.items())
        },
        "dry_run": dry_run,
    }
