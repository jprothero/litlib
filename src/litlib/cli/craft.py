# Auto-exported by litlib from notebooks/litlib/cli/craft.ipynb — do not edit by hand

"""Workspace initialization (`init_workspace`), managed `CRAFT.ipynb` merge/version sync, and `.gitignore` management."""

from __future__ import annotations

from ..config.LitlibConfig import LitlibConfig
from ..config.constants import CONFIG_FILENAME, PACKAGE_VERSION
from ..config.workspace import load_config, save_config
from ..index.NotebookIndex import NotebookIndex
from ..resolver.codec import read_notebook, write_notebook

import hashlib
from pathlib import Path
from typing import Any
from nbformat import NotebookNode
from nbformat.v4 import new_code_cell, new_markdown_cell, new_notebook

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
        "  - Inside an unfolded frame (`#### ↳` … `#### ↰ end`), you are in an isolated scope; pull in a parent variable mid-frame with `%arg name[: Type][= default]` (binds live RAM, updates the signature, strips `%arg` on save, and updates the caller cell on `%return`). When editing an existing helper, cells below your prompt (including `%return` and `#### ↰ end`) may not be visible yet — use `find_msgs` or `&litlib_read('<name>')` to inspect below (or place a Prompt cell right above `#### ↰ end` to see the whole frame), keep all edits above `#### ↰ end`, edit any existing `%return` cell in place (never add a second `%return`), and finish with `%return [--collapse|--delete] <expr> [-> ReturnType]` (call-site `-> T` is inherited). Cancel with `%revert`; tune settings with `%litlib_config key=val [save=true]`.\n"
        "- **Pure `$` philosophy (functions, classes & named bundles):** Everything reusable — functions (`$pkg.fn(x)`), classes (`MyClass = $pkg.MyClass()` ending in `%return MyClass`), and multi-symbol modules (`%return SimpleNamespace(a=a, b=b)` consumed via `a = $.mod().a` or `_m = $.mod(); a = _m.a`) — lives as a `$` sub-notebook (never hand-write `.ipynb` via `write_notebook` or invent non-`$` \"hybrid\" notebooks). Top-level `import`/`class`/`def` are auto-hoisted and modules are hash-cached, so `$pkg.MyClass() is $pkg.MyClass()` is `True` and methods can call `$` helpers.\n"
        "- **Args, types & export:** On new/`$!` calls, positional args must be named vars/attrs; literal kwargs (`factor=2`) infer defaults while non-literal kwargs stay required. Inline call-site types (`$scale(xs: list[float], factor: float = 2.0) -> list[float]`) assert on `$` and update on `$!` (or edit `# inputs:` / `%return ... -> T`). Mark core cells `#| export` (SolveIt Export) so scratch checks stay colocated without compiling.\n"
        "- **Tools, `$_litlib.*` & CLI (stay in `$` space):**\n"
        "  - Built-in `$_litlib.*` commands (same `$` syntax for human & AI; discoverable via `$_litlib.\"\"` or `$_litlib.<Tab>`): `$_litlib.search`, `$_litlib.read`, `$_litlib.extract`, `$_litlib.mv`, `$_litlib.archive`, `$_litlib.clean`, `$_litlib.export`, `$_litlib.docs` (`fastship` Markdown docs, SolveIt preview, or auto-synced spec), `$_litlib.publish`.\n"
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

__all__ = ['_cell_hash', 'build_craft_notebook', 'merge_craft_notebook', 'sync_craft_on_load', 'ensure_gitignore', 'init_workspace']
