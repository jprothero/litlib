# Auto-exported by litlib from notebooks/litlib/exporter/export_namespace.ipynb — do not edit by hand

"""Export `notebooks/<namespace>/**/*.ipynb` into a standalone zero-`litlib` Python package with safe overwrite guards."""

from __future__ import annotations

from ..resolver.codec import extract_notebook_signature, read_notebook
from ..resolver.compiler import _split_hoistable_block
from ..resolver.paths import _prune_empty_parents, call_name_from_path, iter_prefix_notebooks, notebooks_root
from ..transform.rewriter import transform_source
from .codegen import AUTO_EXPORT_MARKER, _NotebookPlan, _build_symbol_aliases, _extract_raw_blocks, _extract_returned_symbols, _first_markdown_doc, _format_docstring, _is_auto_exported, _minimal_pyproject, _relative_import_stmt, _rewrite_dollar_to_python, _rewrite_namespace_imports, _rewrite_unpack_imports, _strip_final_return, _strip_self_assign_noop, _strip_unused_simplenamespace_import

import textwrap
from pathlib import Path
from typing import Any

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

__all__ = ['export_namespace']
