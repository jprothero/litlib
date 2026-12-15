# Auto-exported by litlib from notebooks/litlib/cli/commands.ipynb — do not edit by hand

"""CLI argument parser (`build_parser`) and entrypoint (`main`) for all `litlib` subcommands."""

from __future__ import annotations

from ..config.workspace import load_config
from ..docs.html_site import build_docs
from ..docs.spec import sync_spec_file
from ..exporter.export_namespace import export_namespace
from ..index.NotebookIndex import NotebookIndex
from ..publisher.publish_namespace import publish_namespace
from ..resolver.archive import archive_notebooks, restore_notebooks
from ..resolver.codec import clean_notebook_file
from ..resolver.move import move_notebooks
from ..resolver.paths import iter_notebooks
from .craft import init_workspace

import argparse
import json
from pathlib import Path

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="litlib", description="Minimal literate sub-notebook composition for SolveIt.")
    sub = p.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize or refresh notebooks/, .litlib.toml, and managed CRAFT.ipynb cells")
    p_init.add_argument("dir", nargs="?", default=".", help="Target workspace directory (default: .)")
    p_init.add_argument("--dir", dest="dir_flag", default=None, help=argparse.SUPPRESS)
    p_init.add_argument("--notebooks-dir", default=None, help="Sub-notebook root folder (default: notebooks)")
    p_init.add_argument("--inputs-style", choices=["meta", "comment", "magic"], default=None, help=argparse.SUPPRESS)
    p_init.add_argument("--no-autoreload", action="store_true", help="Omit %%autoreload 2 from CRAFT.ipynb")
    p_init.add_argument("--force-craft", action="store_true", help="Overwrite entire CRAFT.ipynb instead of merging managed cells")
    p_init.add_argument("--remove-craft", action="store_true", help="Remove only litlib managed cells from CRAFT.ipynb")
    p_init.add_argument("--reset-config", action="store_true", help="Reset .litlib.toml back to package defaults")
    p_init.add_argument("--verbose", "--json", dest="verbose", action="store_true", help="Print full JSON details")

    p_search = sub.add_parser("search", help="Search sub-notebooks under notebooks/")
    p_search.add_argument("query", help="Search query")
    p_search.add_argument("--prefix", default="", help="Optional folder prefix (e.g. stats)")
    p_search.add_argument("--dir", default=".", help="Workspace directory")
    p_search.add_argument("--top-k", type=int, default=6, help="Max results to return (default: 6)")

    p_idx = sub.add_parser("index", help="Refresh .litlib_index/index.json")
    p_idx.add_argument("--dir", default=".", help="Workspace directory")
    p_idx.add_argument("--force", action="store_true", help="Force full re-index")

    p_clean = sub.add_parser(
        "clean",
        help="Strip volatile code outputs & metadata from notebooks while keeping AI prompt replies",
    )
    p_clean.add_argument("paths", nargs="*", help="Specific .ipynb files to clean (default: all under notebooks/)")
    p_clean.add_argument("--dir", default=".", help="Workspace directory")

    p_arch = sub.add_parser(
        "archive",
        help="Move matching notebooks into notebooks/_archive/ (or --restore them)",
    )
    p_arch.add_argument("patterns", nargs="+", help="Glob or dotted call patterns (e.g. 'qa/*', 'qa.*', 'old_nb')")
    p_arch.add_argument("--restore", action="store_true", help="Restore matching notebooks from notebooks/_archive/")
    p_arch.add_argument("-n", "--dry-run", action="store_true", help="Preview matching notebooks without moving files")
    p_arch.add_argument("--force", action="store_true", help="Archive even if live callers exist (or overwrite on --restore)")
    p_arch.add_argument("--dir", default=".", help="Workspace directory")

    p_mv = sub.add_parser(
        "mv",
        help="Move/rename a notebook or folder under notebooks/, rewriting $ callers and refreshing the index",
    )
    p_mv.add_argument("src", help="Source notebook or folder (dotted name or path under notebooks/)")
    p_mv.add_argument("dst", help="Destination notebook or folder (dotted name or path under notebooks/)")
    p_mv.add_argument("-n", "--dry-run", action="store_true", help="Preview moves and caller rewrites without writing")
    p_mv.add_argument("--force", action="store_true", help="Overwrite existing destination notebook(s)")
    p_mv.add_argument("--dir", default=".", help="Workspace directory")

    p_exp = sub.add_parser(
        "export",
        help="Export notebooks/<namespace>/ into a standalone zero-litlib Python package",
    )
    p_exp.add_argument("namespace", help="Namespace under notebooks/ (e.g. toy or litlib)")
    p_exp.add_argument("--out", default=None, help="Target output directory (default: workspace root; writes src/<pkg>/*.py)")
    p_exp.add_argument("--force", action="store_true", help="Overwrite even non-auto-exported .py files")
    p_exp.add_argument("-n", "--dry-run", action="store_true", help="Preview files without writing")
    p_exp.add_argument("--no-pyproject", action="store_true", help="Do not scaffold a minimal pyproject.toml")
    p_exp.add_argument("-v", "--verbose", action="store_true", help="List every written/pruned file")
    p_exp.add_argument("--dir", default=".", help="Workspace directory")

    p_docs = sub.add_parser(
        "docs",
        help="Generate fastship (ship.fast.ai) Markdown docs + llms.txt and/or auto-synced agent spec",
    )
    p_docs.add_argument(
        "namespace",
        nargs="?",
        default="*",
        help="Namespace prefix under notebooks/ (default: '*' for all notebooks)",
    )
    p_docs.add_argument("--out", default=None, help="Output directory for fastship Markdown docs tree (e.g. ./ship)")
    p_docs.add_argument("--spec", default=None, help="Path to auto-synced Markdown spec file (e.g. LITLIB_SPEC.md)")
    p_docs.add_argument("--check", action="store_true", help="Exit non-zero if --spec file is out of sync")
    p_docs.add_argument("--build", action="store_true", help="Also build HTML site via fastship (requires `pip install 'litlib[docs]'`)")
    p_docs.add_argument("--preview", action="store_true", help="Run `ship-preview` in --out (requires `pip install 'litlib[docs]'`)")
    p_docs.add_argument("--dir", default=".", help="Workspace directory")

    p_pub = sub.add_parser(
        "publish",
        help="Export package + build docs + optional pytest gate + CI/PyPI/Pages workflows + GitHub repo",
    )
    p_pub.add_argument("namespace", help="Namespace under notebooks/ (e.g. toy or litlib)")
    p_pub.add_argument("--out", default=None, help="Target output directory (default: workspace root)")
    p_pub.add_argument("--no-docs", action="store_true", help="Skip generating static docs under <out>/docs/")
    p_pub.add_argument("--pypi", action="store_true", help="Scaffold CI + PyPI OIDC Trusted Publishing + Pages workflows")
    p_pub.add_argument("--test", action="store_true", help="Run pytest gate against exported src/")
    p_pub.add_argument("--test-path", default=None, help="Optional path to pytest test file/dir")
    p_pub.add_argument("--create-repo", default=None, help="Create and push GitHub repo via gh (e.g. owner/repo)")
    p_pub.add_argument("--private", action="store_true", help="Create private GitHub repo when --create-repo is set")
    p_pub.add_argument("--force", action="store_true", help="Overwrite existing files/workflows")
    p_pub.add_argument("-n", "--dry-run", action="store_true", help="Preview actions without writing or pushing")
    p_pub.add_argument("--dir", default=".", help="Workspace directory")

    return p

def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "init":
        res = init_workspace(
            args.dir_flag or args.dir,
            notebooks_dir=args.notebooks_dir,
            inputs_style=args.inputs_style,
            autoreload=False if args.no_autoreload else None,
            force_craft=bool(args.force_craft),
            remove_craft=bool(args.remove_craft),
            reset_config=bool(args.reset_config),
        )
        if args.verbose:
            print(json.dumps(res, indent=2))
        elif args.remove_craft:
            n_rem = res["craft"].get("removed", 0)
            print(f"litlib: removed {n_rem} managed cell(s) from CRAFT.ipynb")
        else:
            craft = res["craft"]
            s = res["settings"]
            n_nb = res["indexed_notebooks"]
            nb_lbl = f"{n_nb} existing notebook(s) indexed" if n_nb else "0 existing notebooks"
            lines = [f"litlib ready (using ./{s['notebooks_dir']} — {nb_lbl})"]
            action = craft["action"]
            if action != "unchanged":
                verb = {"created": "Created", "overwritten": "Overwrote", "merged": "Merged into", "updated": "Updated"}.get(
                    action, action.capitalize()
                )
                extra: list[str] = []
                if craft.get("user_cells_preserved"):
                    extra.append(f"{craft['user_cells_preserved']} user cell(s) preserved")
                if craft.get("customized_preserved"):
                    extra.append(f"kept customized: {', '.join(craft['customized_preserved'])}")
                suffix = f" ({'; '.join(extra)})" if extra else ""
                lines.append(f"  {verb} CRAFT.ipynb{suffix}")
            gi = res.get("gitignore") or {}
            if gi.get("changed"):
                if gi["action"] == "created":
                    lines.append(f"  Created .gitignore ({', '.join(gi['added'])})")
                else:
                    lines.append(f"  Updated .gitignore (added {', '.join(gi['added'])})")
            print("\n".join(lines))
        return 0

    if args.command == "search":
        cfg = load_config(args.dir)
        idx = NotebookIndex(args.dir, notebooks_dir=cfg.notebooks_dir)
        res = idx.search(args.query, prefix=args.prefix, top_k=args.top_k)
        print(res.to_markdown())
        return 0

    if args.command == "index":
        cfg = load_config(args.dir)
        idx = NotebookIndex(args.dir, notebooks_dir=cfg.notebooks_dir)
        n = idx.refresh(force=bool(args.force))
        print(f"Indexed {n} notebook(s) under {cfg.notebooks_dir}/.")
        return 0

    if args.command == "clean":
        cfg = load_config(args.dir)
        root = Path(args.dir).resolve()
        targets = [Path(p).resolve() for p in args.paths] if args.paths else iter_notebooks(root, cfg.notebooks_dir)
        cleaned = sum(1 for p in targets if p.is_file() and clean_notebook_file(p))
        print(f"Cleaned {cleaned} of {len(targets)} notebook(s).")
        return 0

    if args.command == "archive":
        cfg = load_config(args.dir)
        root = Path(args.dir).resolve()
        if args.restore:
            res = restore_notebooks(
                root,
                args.patterns,
                notebooks_dir=cfg.notebooks_dir,
                dry_run=bool(args.dry_run),
                force=bool(args.force),
            )
            items = res["restored"]
            verb = "Would restore" if args.dry_run else "Restored"
            for item in items:
                print(f"  {item['src']} -> {item['dst']}")
            for b in res["blocked"]:
                print(f"  Skipped {b} (already exists; pass --force to overwrite)")
            if not args.dry_run and items:
                NotebookIndex(root, notebooks_dir=cfg.notebooks_dir).refresh()
            print(f"{verb} {len(items)} notebook(s).")
            return 0

        res = archive_notebooks(
            root,
            args.patterns,
            notebooks_dir=cfg.notebooks_dir,
            dry_run=bool(args.dry_run),
            force=bool(args.force),
        )
        items = res["moved"]
        verb = "Would archive" if args.dry_run else "Archived"
        for item in items:
            print(f"  {item['src']} -> {item['dst']}")
        for cname, callers in res["blocked"].items():
            print(f"  Skipped ${cname} (referenced by: {', '.join(callers)}; pass --force to archive anyway)")
        if not args.dry_run and items:
            NotebookIndex(root, notebooks_dir=cfg.notebooks_dir).refresh()
        print(f"{verb} {len(items)} notebook(s).")
        return 0

    if args.command == "mv":
        cfg = load_config(args.dir)
        root = Path(args.dir).resolve()
        res = move_notebooks(
            root,
            args.src,
            args.dst,
            notebooks_dir=cfg.notebooks_dir,
            dry_run=bool(args.dry_run),
            force=bool(args.force),
        )
        items = res["moved"]
        verb = "Would move" if args.dry_run else "Moved"
        for item in items:
            print(f"  {item['src']} -> {item['dst']} (${item['old_call_name']} -> ${item['new_call_name']})")
        for c in res["updated_callers"]:
            c_verb = "Would update" if args.dry_run else "Updated"
            print(f"  {c_verb} caller: {c}")
        for b in res["blocked"]:
            print(f"  Skipped {b} (already exists; pass --force to overwrite)")
        if not args.dry_run and items:
            NotebookIndex(root, notebooks_dir=cfg.notebooks_dir).refresh()
        print(f"{verb} {len(items)} notebook(s).")
        return 0

    if args.command == "export":
        cfg = load_config(args.dir)
        root = Path(args.dir).resolve()
        res = export_namespace(
            root,
            args.namespace,
            args.out or root,
            notebooks_dir=cfg.notebooks_dir,
            force=bool(args.force),
            dry_run=bool(args.dry_run),
            scaffold_pyproject=not bool(args.no_pyproject),
        )
        verb = "Would export" if args.dry_run else "Exported"
        n_w = len(res["written"])
        print(f"{verb} `{res['package']}` -> {res['out_dir']}/src/{res['package']}/ ({n_w} file{'s' if n_w != 1 else ''})")
        if args.verbose or args.dry_run:
            for f in res["written"]:
                print(f"  + {f}")
            for f in res["pruned"]:
                print(f"  - {f} (pruned stale)")
        return 0

    if args.command == "docs":
        cfg = load_config(args.dir)
        root = Path(args.dir).resolve()
        if not args.out and not args.spec:
            print("litlib docs: specify --out <dir> and/or --spec <file.md>")
            return 2
        spec_in_sync = True
        if args.out:
            res = build_docs(
                root,
                args.namespace,
                args.out,
                notebooks_dir=cfg.notebooks_dir,
                spec_out=args.spec,
                check_spec=bool(args.check),
                build_site=bool(args.build),
            )
            print(f"Wrote {res['pages']} fastship Markdown page(s) + llms.txt for `{res['namespace']}` -> {res['out_dir']}")
            if res["fastship_site_dir"]:
                print(f"  Built fastship HTML site -> {res['fastship_site_dir']}")
            elif res["fastship_missing"]:
                print("  fastship not installed; run `pip install \"litlib[docs]\"` then `ship-docs` / `ship-preview` in that folder.")
            if res["spec"] is not None:
                spec_in_sync = bool(res["spec"]["in_sync"])
                status = "in sync" if spec_in_sync else ("DRIFTED" if args.check else "updated")
                print(f"  Spec {res['spec']['spec_path']}: {status}")
            if args.preview:
                import shutil
                import subprocess

                if shutil.which("ship-preview") is None:
                    print('  ship-preview not found; run `pip install "litlib[docs]"` first.')
                    return 1
                subprocess.run(["ship-preview"], cwd=str(Path(args.out).resolve()), check=False)
        elif args.spec:
            sres = sync_spec_file(
                root,
                args.namespace,
                args.spec,
                notebooks_dir=cfg.notebooks_dir,
                check=bool(args.check),
            )
            spec_in_sync = bool(sres["in_sync"])
            status = "in sync" if spec_in_sync else ("DRIFTED" if args.check else "updated")
            print(f"Spec {sres['spec_path']}: {status}")
        return 0 if (not args.check or spec_in_sync) else 1

    if args.command == "publish":
        cfg = load_config(args.dir)
        root = Path(args.dir).resolve()
        res = publish_namespace(
            root,
            args.namespace,
            args.out or root,
            notebooks_dir=cfg.notebooks_dir,
            with_docs=not bool(args.no_docs),
            pypi=bool(args.pypi),
            run_tests=bool(args.test),
            test_path=args.test_path,
            create_repo=args.create_repo,
            private=bool(args.private),
            force=bool(args.force),
            dry_run=bool(args.dry_run),
        )
        verb = "Would publish" if args.dry_run else "Published"
        print(f"{verb} `{res['package']}` -> {res['out_dir']} ({len(res['export']['written'])} exported files)")
        if res["docs"]:
            print(f"  Docs: {res['docs']['pages']} page(s) -> {res['docs']['out_dir']}")
        if res["workflows_written"]:
            print(f"  Workflows: {', '.join(res['workflows_written'])}")
        if res["pypi_pending_publisher"]:
            pp = res["pypi_pending_publisher"]
            print("  PyPI Pending Publisher fields:")
            for k, v in pp.items():
                print(f"    {k}: {v}")
        return 0

    return 1

__all__ = ['build_parser', 'main']
