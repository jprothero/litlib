"""CLI for `litlib_solveit`: `litlib init` (with `CRAFT.ipynb`), `litlib search`, `litlib index`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from litlib_solveit.config import LitlibConfig, save_config
from litlib_solveit.index import NotebookIndex
from litlib_solveit.resolver import messages_to_notebook, write_notebook


def build_craft_notebook(cfg: LitlibConfig) -> Any:
    """Create a SolveIt `CRAFT.ipynb` with opinionated (configurable) defaults."""
    msgs: list[dict[str, Any]] = []

    if cfg.autoreload:
        msgs.append(
            {
                "msg_type": "code",
                "content": "%load_ext autoreload\n%autoreload 2",
                "skipped": 1,
                "i_collapsed": 1,
                "o_collapsed": 1,
            }
        )

    if cfg.pycachy:
        msgs.append(
            {
                "msg_type": "code",
                "content": (
                    "try:\n"
                    "    from cachy import enable_cachy\n"
                    "    enable_cachy()\n"
                    "except ImportError:\n"
                    "    pass"
                ),
                "skipped": 1,
                "i_collapsed": 1,
                "o_collapsed": 1,
            }
        )

    msgs.append(
        {
            "msg_type": "code",
            "content": "%load_ext litlib_solveit",
            "skipped": 1,
            "i_collapsed": 1,
            "o_collapsed": 1,
        }
    )

    msgs.append(
        {
            "msg_type": "note",
            "content": (
                "### litlib_solveit conventions\n"
                f"- Reusable sub-notebooks live under `{cfg.notebooks_dir}/`; folder path equals dotted `$` call name "
                "(e.g. `notebooks/stats/zscore.ipynb` -> `$stats.zscore(xs)`).\n"
                "- Calling `$name(...)` runs the compiled sub-notebook, or unfolds it inline if missing (or on error).\n"
                "- Calling `$!name(...)` unfolds an existing sub-notebook inline with its full literate history for editing.\n"
                "- Inside an inline frame, use `%return <expr>` to save, compile, index, and fold back; `%revert` undoes back to previous state.\n"
                "- Mark core cells with SolveIt's Export flag (`#| export`) to exclude exploratory/test cells from compiled `$` calls.\n"
                "- Use `&litlib_search` (and `&litlib_read` or `view_dlg`) to discover existing sub-notebooks before creating new ones."
            ),
            "pinned": 1,
        }
    )

    return messages_to_notebook(msgs)


def init_workspace(
    target_dir: Path | str = ".",
    *,
    notebooks_dir: str = "notebooks",
    inputs_style: str = "meta",
    on_return: str = "delete",
    focus_mode: str = "off",
    autoreload: bool = True,
    pycachy: bool = True,
    force_craft: bool = False,
) -> dict[str, Any]:
    """Initialize a SolveIt workspace with `notebooks/`, `.litlib.toml`, and `CRAFT.ipynb`."""
    root = Path(target_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    cfg = LitlibConfig(
        notebooks_dir=notebooks_dir,
        inputs_style=inputs_style,  # type: ignore[arg-type]
        on_return=on_return,  # type: ignore[arg-type]
        focus_mode=focus_mode,  # type: ignore[arg-type]
        autoreload=autoreload,
        pycachy=pycachy,
    ).validate()

    nb_dir = root / cfg.notebooks_dir
    nb_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = save_config(cfg, root)

    craft_path = root / "CRAFT.ipynb"
    craft_written = False
    if force_craft or not craft_path.exists():
        write_notebook(build_craft_notebook(cfg), craft_path)
        craft_written = True

    idx = NotebookIndex(root, notebooks_dir=cfg.notebooks_dir)
    n_indexed = idx.refresh()
    return {
        "root": str(root),
        "notebooks_dir": str(nb_dir),
        "config": str(cfg_path),
        "craft_notebook": str(craft_path),
        "craft_written": craft_written,
        "indexed_notebooks": n_indexed,
        "settings": cfg.as_dict(),
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="litlib", description="Minimal literate sub-notebook composition for SolveIt.")
    sub = p.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize notebooks/, .litlib.toml, and CRAFT.ipynb")
    p_init.add_argument("dir", nargs="?", default=".", help="Target workspace directory (default: .)")
    p_init.add_argument("--notebooks-dir", default="notebooks", help="Sub-notebook root folder (default: notebooks)")
    p_init.add_argument("--inputs-style", choices=["meta", "comment", "magic"], default="meta")
    p_init.add_argument("--on-return", choices=["delete", "collapse"], default="delete")
    p_init.add_argument("--focus-mode", choices=["off", "skip", "collapse"], default="off")
    p_init.add_argument("--no-autoreload", action="store_true", help="Omit %autoreload 2 from CRAFT.ipynb")
    p_init.add_argument("--no-pycachy", action="store_true", help="Omit pycachy enable_cachy() from CRAFT.ipynb")
    p_init.add_argument("--force-craft", action="store_true", help="Overwrite existing CRAFT.ipynb")

    p_search = sub.add_parser("search", help="Search sub-notebooks under notebooks/")
    p_search.add_argument("query", help="Search query")
    p_search.add_argument("--prefix", default="", help="Optional folder prefix (e.g. stats)")
    p_search.add_argument("--dir", default=".", help="Workspace directory")
    p_search.add_argument("--top-k", type=int, default=6)

    p_idx = sub.add_parser("index", help="Refresh .litlib_index/index.json")
    p_idx.add_argument("--dir", default=".", help="Workspace directory")
    p_idx.add_argument("--force", action="store_true", help="Force full re-index")

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "init":
        res = init_workspace(
            args.dir,
            notebooks_dir=args.notebooks_dir,
            inputs_style=args.inputs_style,
            on_return=args.on_return,
            focus_mode=args.focus_mode,
            autoreload=not args.no_autoreload,
            pycachy=not args.no_pycachy,
            force_craft=bool(args.force_craft),
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "search":
        from litlib_solveit.config import load_config

        cfg = load_config(args.dir)
        idx = NotebookIndex(args.dir, notebooks_dir=cfg.notebooks_dir)
        res = idx.search(args.query, prefix=args.prefix, top_k=args.top_k)
        print(res.to_markdown())
        return 0

    if args.command == "index":
        from litlib_solveit.config import load_config

        cfg = load_config(args.dir)
        idx = NotebookIndex(args.dir, notebooks_dir=cfg.notebooks_dir)
        n = idx.refresh(force=bool(args.force))
        print(f"Indexed {n} notebook(s) under {cfg.notebooks_dir}/.")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
