"""CLI for `litlib`: `litlib init`, `litlib archive`, `litlib clean`, `litlib search`, `litlib index`."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from nbformat import NotebookNode
from nbformat.v4 import new_code_cell, new_markdown_cell, new_notebook

from litlib.config import CONFIG_FILENAME, PACKAGE_VERSION, LitlibConfig, load_config, save_config
from litlib.docs import build_docs, sync_spec_file
from litlib.exporter import export_namespace
from litlib.index import NotebookIndex
from litlib.publisher import publish_namespace
from litlib.resolver import (
    archive_notebooks,
    clean_notebook_file,
    iter_notebooks,
    move_notebooks,
    read_notebook,
    restore_notebooks,
    write_notebook,
)


def _cell_hash(source: str) -> str:
    return hashlib.sha256(str(source or "").strip().encode("utf-8")).hexdigest()[:16]


def _litlib_meta(cell: NotebookNode) -> dict[str, Any]:
    return (cell.get("metadata") or {}).get("litlib") or {}


def _is_managed_cell(cell: NotebookNode) -> bool:
    return bool(_litlib_meta(cell).get("managed"))


def _is_user_customized(cell: NotebookNode) -> bool:
    """Return True if a managed cell's text was manually edited by the user after litlib wrote it."""
    meta = _litlib_meta(cell)
    stored = meta.get("sha256")
    if not meta.get("managed") or not stored:
        return False
    return _cell_hash(str(cell.source or "")) != str(stored)


def _managed_role(cell: NotebookNode) -> str | None:
    meta = _litlib_meta(cell)
    return str(meta["role"]) if meta.get("managed") and meta.get("role") else None


def _managed_version(cell: NotebookNode) -> str | None:
    meta = _litlib_meta(cell)
    return str(meta["version"]) if meta.get("managed") and meta.get("version") else None


def _build_managed_craft_cells(
    cfg: LitlibConfig,
    *,
    has_user_autoreload: bool = False,
    has_user_load_ext: bool = False,
    version: str = PACKAGE_VERSION,
) -> list[NotebookNode]:
    """Build the 2 compact managed cells (`setup` code + `guide` note) for `CRAFT.ipynb`."""
    setup_parts: list[str] = []
    if cfg.autoreload and not has_user_autoreload:
        setup_parts.append("%load_ext autoreload\n%autoreload 2")
    if not has_user_load_ext:
        setup_parts.append("%load_ext litlib")

    cells: list[NotebookNode] = []
    if setup_parts:
        setup_src = (
            "# managed by litlib — configure via .litlib.toml or `litlib init --no-autoreload`\n"
            + "\n\n".join(setup_parts)
        )
        setup_cell = new_code_cell(setup_src)
        setup_cell.metadata["solveit"] = {
            "msg_type": "code",
            "exported": 0,
            "skipped": 1,
            "i_collapsed": 1,
            "o_collapsed": 1,
            "heading_collapsed": 0,
            "pinned": 0,
        }
        setup_cell.metadata["litlib"] = {
            "managed": True,
            "role": "setup",
            "version": version,
            "sha256": _cell_hash(setup_src),
        }
        cells.append(setup_cell)

    guide_text = (
        "### litlib (composable sub-notebooks)\n"
        f"- **Layout & resolution:** Sub-notebooks live under `{cfg.notebooks_dir}/` (path == dotted `$` name, e.g. `{cfg.notebooks_dir}/stats/zscore.ipynb` ↔ `$stats.zscore`). `$foo(...)` and `$pkg.foo(...)` **always** resolve from `{cfg.notebooks_dir}/` root; use explicit relative `$.foo(...)`, `$.sub.foo(...)`, `$..foo(...)`, or `$!.[sub.]foo(...)` for paths relative to the current folder (`$.\"query\"` searches the current folder). `_`-prefixed paths (`_archive/`, `_dev.ipynb`, `_index.ipynb`) stay hidden from bare `$\"...\"` search, but explicit `$_prefix.\"query\"` searches inside that `_` folder.\n"
        "- **Inline `$` cycle:**\n"
        "  - `res = $name(args...)` runs the compiled callable; if missing or its body errors, it unfolds inline in a strictly isolated scope (no leaked parent globals). Call-boundary argument/type errors raise `TypeError` without unfolding.\n"
        "  - `$!name(args...)` unfolds an existing helper inline with its literate history to edit code or update its signature.\n"
        "  - Inside an unfolded frame (`#### ↳` … `#### ↰ end`), edit the existing `%return` cell in place (never add a second `%return`) and finish with `%return [--collapse|--delete] <expr> [-> ReturnType]` (call-site `-> T` is inherited). Cancel with `%revert`; tune settings with `%litlib_config key=val [save=true]`.\n"
        "- **Pure `$` philosophy (functions AND classes):** Everything reusable — functions (`$pkg.fn(x)`) and classes (`MyClass = $pkg.MyClass()` ending in `%return MyClass`) — lives as a `$` sub-notebook (never hand-write `.ipynb` via `write_notebook` or invent non-`$` \"hybrid\" notebooks). Top-level `import`/`class`/`def` are auto-hoisted and modules are hash-cached, so `$pkg.MyClass() is $pkg.MyClass()` is `True` and methods can call `$` helpers.\n"
        "- **Args, types & export:** On new/`$!` calls, positional args must be named vars/attrs; literal kwargs (`factor=2`) infer defaults while non-literal kwargs stay required. Inline call-site types (`$scale(xs: list[float], factor: float = 2.0) -> list[float]`) assert on `$` and update on `$!` (or edit `# inputs:` / `%return ... -> T`). Mark core cells `#| export` (SolveIt Export) so scratch checks stay colocated without compiling.\n"
        "- **Tools, `$_litlib.*` & CLI (stay in `$` space):**\n"
        "  - Built-in `$_litlib.*` commands (same `$` syntax for human & AI; discoverable via `$_litlib.\"\"` or `$_litlib.<Tab>`): `$_litlib.search`, `$_litlib.read`, `$_litlib.extract`, `$_litlib.mv`, `$_litlib.archive`, `$_litlib.clean`, `$_litlib.export`, `$_litlib.docs` (live HTML preview in SolveIt or GitHub Pages/spec), `$_litlib.publish`.\n"
        "  - Ephemeral AI scratchpad: `$?\"prompt\"` unfolds a SolveIt Prompt cell inline (cached by `(context_hash, prompt)` — review & `%return` to approve or `%revert`); `$?!\"prompt\"` reopens the saved scratchpad inline to inspect/iterate/re-run (symmetric with `$!`). Inside `$?` frames, end with a concise 1–2 line summary (it becomes the `$?` cell output), and mark any Note/Code cell Export (`exported=1`) to promote it into the main dialog on `%return`.\n"
        "  - AI helper aliases: `&litlib_search`, `&litlib_read`, `&litlib_extract`, `&litlib_mv`.\n"
        "  - CLI: `litlib init`, `litlib search`, `litlib index`, `litlib clean`, `litlib archive [--restore]`, `litlib mv`, `litlib export`, `litlib docs [--out|--spec|--check]`, `litlib publish`.\n"
        "- **Context & style:** Keep `_dev.ipynb` lean (reserve `_index.ipynb` for clean docs). Put helper-specific AI prompts *inside* unfolded `$` frames so they see project context while building and fold cleanly away on `%return`. Give every helper a 1-line Markdown note and types where helpful."
    )
    guide_cell = new_markdown_cell(guide_text)
    guide_cell.metadata["solveit"] = {
        "msg_type": "note",
        "exported": 0,
        "skipped": 0,
        "i_collapsed": 0,
        "o_collapsed": 0,
        "heading_collapsed": 0,
        "pinned": 1,
    }
    guide_cell.metadata["litlib"] = {
        "managed": True,
        "role": "guide",
        "version": version,
        "sha256": _cell_hash(guide_text),
    }
    cells.append(guide_cell)
    return cells


def build_craft_notebook(cfg: LitlibConfig, *, version: str = PACKAGE_VERSION) -> NotebookNode:
    """Create a fresh SolveIt `CRAFT.ipynb` with managed cells."""
    return new_notebook(
        cells=_build_managed_craft_cells(cfg, version=version),
        metadata={"litlib": {"version": 1, "package_version": version}},
    )


def merge_craft_notebook(
    craft_path: Path,
    cfg: LitlibConfig,
    *,
    force_overwrite: bool = False,
    remove_managed: bool = False,
    version: str = PACKAGE_VERSION,
) -> dict[str, Any]:
    """Idempotently create, update, or remove ONLY `litlib` managed cells in `CRAFT.ipynb`.

    User cells in an existing `CRAFT.ipynb` are always preserved untouched (unless `force_overwrite=True`).
    """
    if remove_managed:
        if not craft_path.is_file():
            return {"action": "none", "removed": 0}
        nb = read_notebook(craft_path)
        kept = [c for c in nb.cells if not _is_managed_cell(c)]
        removed = len(nb.cells) - len(kept)
        if removed:
            nb.cells = kept
            write_notebook(nb, craft_path)
        return {"action": "removed", "removed": removed}

    if force_overwrite or not craft_path.is_file():
        nb = build_craft_notebook(cfg, version=version)
        write_notebook(nb, craft_path)
        return {"action": "created" if not force_overwrite else "overwritten", "managed_cells": len(nb.cells)}

    nb = read_notebook(craft_path)
    user_cells = [c for c in nb.cells if not _is_managed_cell(c)]
    user_code_src = "\n".join(str(c.source or "") for c in user_cells if c.cell_type == "code")
    new_managed = _build_managed_craft_cells(
        cfg,
        has_user_autoreload=("%autoreload" in user_code_src),
        has_user_load_ext=("%load_ext litlib" in user_code_src),
        version=version,
    )
    managed_by_role = {_managed_role(c): c for c in new_managed}

    # Replace unedited managed cells in-place; preserve hand-edited managed cells untouched!
    had_managed = any(_is_managed_cell(c) for c in nb.cells)
    updated_cells: list[NotebookNode] = []
    seen_roles: set[str] = set()
    customized_roles: list[str] = []
    for c in nb.cells:
        role = _managed_role(c)
        if role is not None:
            if _is_user_customized(c):
                updated_cells.append(c)
                seen_roles.add(role)
                customized_roles.append(role)
            elif role in managed_by_role and role not in seen_roles:
                updated_cells.append(managed_by_role[role])
                seen_roles.add(role)
        else:
            updated_cells.append(c)

    if "setup" in managed_by_role and "setup" not in seen_roles:
        updated_cells.insert(0, managed_by_role["setup"])
    if "guide" in managed_by_role and "guide" not in seen_roles:
        updated_cells.append(managed_by_role["guide"])

    nb.cells = updated_cells
    nb.metadata.setdefault("litlib", {})
    nb.metadata["litlib"]["package_version"] = version

    # Only rewrite `CRAFT.ipynb` and report "updated" when something actually changed!
    def _cell_fp(cells: list[NotebookNode]) -> list[tuple[str, str, dict[str, Any]]]:
        return [(str(c.cell_type), str(c.source or ""), dict(c.metadata or {})) for c in cells]

    orig_nb = read_notebook(craft_path)
    changed = _cell_fp(orig_nb.cells) != _cell_fp(nb.cells) or (orig_nb.metadata != nb.metadata)
    if changed:
        write_notebook(nb, craft_path)
        action = "updated" if had_managed else "merged"
    else:
        action = "unchanged"
    return {
        "action": action,
        "changed": changed,
        "user_cells_preserved": len(user_cells),
        "customized_preserved": customized_roles,
        "managed_cells": len(new_managed),
    }


def sync_craft_on_load(root_dir: Path, cfg: LitlibConfig, *, version: str = PACKAGE_VERSION) -> str:
    """Called quietly on `%load_ext litlib`.

    - If workspace has unedited managed `CRAFT.ipynb` cells from an older package version: auto-update
      ONLY those cells in-place (preserving user cells AND hand-edited managed cells) and return `"synced"`.
    - If workspace has NOT run `litlib init` yet (no `.litlib.toml`): return `"needs_init"`.
    - Otherwise: return `"ok"`.
    """
    cfg_file = root_dir / CONFIG_FILENAME
    craft_path = root_dir / "CRAFT.ipynb"
    if not cfg_file.is_file():
        return "needs_init"
    if not craft_path.is_file():
        return "ok"
    try:
        nb = read_notebook(craft_path)
    except Exception:
        return "ok"
    managed = [c for c in nb.cells if _is_managed_cell(c) and not _is_user_customized(c)]
    if not managed:
        return "ok"
    if all(_managed_version(c) == version for c in managed):
        return "ok"
    merge_craft_notebook(craft_path, cfg, version=version)
    return "synced"


def ensure_gitignore(root: Path, cfg: LitlibConfig) -> dict[str, Any]:
    """Ensure litlib cache/index/generated artifacts are ignored in `.gitignore`, appending only missing entries."""
    del cfg
    gi_path = root / ".gitignore"
    required = [".litlib_cache/", ".litlib_index/", "CRAFT.ipynb"]

    if not gi_path.is_file():
        gi_path.write_text("# litlib\n" + "\n".join(required) + "\n", encoding="utf-8")
        return {"action": "created", "changed": True, "added": required}

    raw = gi_path.read_text(encoding="utf-8")
    existing_norm = {
        ln.strip().lstrip("/").rstrip("/")
        for ln in raw.splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    }
    missing = [entry for entry in required if entry.rstrip("/") not in existing_norm]
    if not missing:
        return {"action": "unchanged", "changed": False, "added": []}

    sep = "" if (not raw or raw.endswith("\n")) else "\n"
    lead_blank = "\n" if raw.strip() else ""
    addition = f"{sep}{lead_blank}# litlib\n" + "\n".join(missing) + "\n"
    gi_path.write_text(raw + addition, encoding="utf-8")
    return {"action": "updated", "changed": True, "added": missing}


def init_workspace(
    target_dir: Path | str = ".",
    *,
    notebooks_dir: str | None = None,
    inputs_style: str | None = None,
    autoreload: bool | None = None,
    force_craft: bool = False,
    remove_craft: bool = False,
    reset_config: bool = False,
) -> dict[str, Any]:
    """Initialize (or refresh) a SolveIt workspace with `notebooks/`, `.litlib.toml`, and managed `CRAFT.ipynb`."""
    root = Path(target_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)

    # Preserve existing `.litlib.toml` customizations unless explicitly overridden or `--reset-config` is passed
    cfg = LitlibConfig() if (reset_config or not (root / CONFIG_FILENAME).is_file()) else load_config(root)
    if notebooks_dir is not None:
        cfg.notebooks_dir = notebooks_dir
    if inputs_style is not None:
        cfg.inputs_style = inputs_style  # type: ignore[assignment]
    if autoreload is not None:
        cfg.autoreload = autoreload
    cfg.validate()

    craft_path = root / "CRAFT.ipynb"
    if remove_craft:
        craft_res = merge_craft_notebook(craft_path, cfg, remove_managed=True)
        return {"root": str(root), "craft_notebook": str(craft_path), "craft": craft_res}

    nb_dir = root / cfg.notebooks_dir
    nb_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = save_config(cfg, root)
    craft_res = merge_craft_notebook(craft_path, cfg, force_overwrite=force_craft)
    gitignore_res = ensure_gitignore(root, cfg)

    idx = NotebookIndex(root, notebooks_dir=cfg.notebooks_dir)
    n_indexed = idx.refresh()
    return {
        "root": str(root),
        "notebooks_dir": str(nb_dir),
        "config": str(cfg_path),
        "craft_notebook": str(craft_path),
        "craft_written": bool(craft_res.get("changed", craft_res["action"] in ("created", "overwritten"))),
        "craft": craft_res,
        "gitignore": gitignore_res,
        "indexed_notebooks": n_indexed,
        "settings": cfg.as_dict(),
    }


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
    p_exp.add_argument("--out", required=True, help="Target output directory (writes src/<pkg>/*.py)")
    p_exp.add_argument("--force", action="store_true", help="Overwrite even non-auto-exported .py files")
    p_exp.add_argument("-n", "--dry-run", action="store_true", help="Preview files without writing")
    p_exp.add_argument("--no-pyproject", action="store_true", help="Do not scaffold a minimal pyproject.toml")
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
    p_pub.add_argument("--out", required=True, help="Target output directory")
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
            args.out,
            notebooks_dir=cfg.notebooks_dir,
            force=bool(args.force),
            dry_run=bool(args.dry_run),
            scaffold_pyproject=not bool(args.no_pyproject),
        )
        verb = "Would export" if args.dry_run else "Exported"
        print(f"{verb} {len(res['written'])} file(s) for `{res['package']}` -> {res['out_dir']}")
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
            args.out,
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


if __name__ == "__main__":
    raise SystemExit(main())
