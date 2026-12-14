# Auto-exported by litlib from notebooks/litlib/resolver/archive.ipynb — do not edit by hand

"""Archive & restore sub-notebooks into `notebooks/_archive/` with live-caller protection and timestamped collision postfixes."""

from __future__ import annotations

from .codec import _cell_is_prompt, _cell_is_skipped, read_notebook
from .paths import ARCHIVE_DIRNAME, _extract_dollar_call_refs, _prune_empty_parents, call_name_from_path, iter_notebooks, notebooks_root, resolve_notebook_path

import datetime as _dt
import fnmatch
import shutil
from pathlib import Path
from typing import Any

def _matches_archive_patterns(
    rel_posix: str,
    call_name: str,
    patterns: list[str],
    *,
    notebooks_dir: str = "notebooks",
) -> bool:
    """Match a notebook's relative path or dotted call name against path globs or `$` call patterns."""
    rel_no_ext = rel_posix[:-6] if rel_posix.endswith(".ipynb") else rel_posix
    nb_prefix = notebooks_dir.strip("/\\") + "/"
    for raw in patterns:
        pat = str(raw or "").strip().lstrip("$!").replace("\\", "/")
        if not pat:
            continue
        if pat.startswith("./"):
            pat = pat[2:]
        if pat.startswith(nb_prefix):
            pat = pat[len(nb_prefix) :]
        pat = pat.strip("/")
        if not pat:
            continue
        # Support `qa/*`, `qa/**/*.ipynb`, `qa.*`, `qa.clean_pos`, `clean_pos.ipynb`, `clean_pos`
        pat_no_ext = pat[:-6] if pat.endswith(".ipynb") else pat
        if (
            fnmatch.fnmatchcase(rel_posix, pat)
            or fnmatch.fnmatchcase(rel_no_ext, pat_no_ext)
            or fnmatch.fnmatchcase(call_name, pat_no_ext)
            or fnmatch.fnmatchcase(call_name, pat_no_ext.replace("/", "."))
        ):
            return True
    return False

def _find_live_callers(
    targets: set[Path],
    all_live: list[Path],
    root_dir: Path,
    notebooks_dir: str,
) -> dict[str, list[str]]:
    """Return `{target_call_name: [caller_call_name, ...]}` for remaining live notebooks that reference targets."""
    target_by_name = {call_name_from_path(p, root_dir, notebooks_dir): p for p in targets}
    callers: dict[str, list[str]] = {}
    for nb_path in all_live:
        if nb_path in targets:
            continue
        caller_name = call_name_from_path(nb_path, root_dir, notebooks_dir)
        try:
            nb = read_notebook(nb_path)
        except Exception:
            continue
        refs: set[str] = set()
        for cell in nb.cells:
            if cell.cell_type != "code" or _cell_is_prompt(cell) or _cell_is_skipped(cell):
                continue
            for raw_ref in _extract_dollar_call_refs(str(cell.source or "")):
                _, resolved_name = resolve_notebook_path(
                    raw_ref,
                    root_dir,
                    notebooks_dir=notebooks_dir,
                    current_dialog=str(nb_path),
                )
                refs.add(resolved_name)
        for target_name in target_by_name:
            if target_name in refs:
                callers.setdefault(target_name, []).append(caller_name)
    return {k: sorted(v) for k, v in callers.items()}

def _unique_archive_dest(dest: Path) -> Path:
    if not dest.exists():
        return dest
    stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    cand = dest.with_name(f"{dest.stem}_{stamp}{dest.suffix}")
    i = 2
    while cand.exists():
        cand = dest.with_name(f"{dest.stem}_{stamp}_{i}{dest.suffix}")
        i += 1
    return cand

def archive_notebooks(
    root_dir: Path | str,
    patterns: list[str],
    *,
    notebooks_dir: str = "notebooks",
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Move matching live notebooks into `<notebooks_dir>/_archive/`, pruning compiled cache & refreshing index."""
    root = Path(root_dir).resolve()
    nb_root = notebooks_root(root, notebooks_dir)
    archive_root = nb_root / ARCHIVE_DIRNAME
    all_live = iter_notebooks(root, notebooks_dir)

    matched: list[Path] = []
    for p in all_live:
        rel_posix = p.resolve().relative_to(nb_root).as_posix()
        cname = call_name_from_path(p, root, notebooks_dir)
        if _matches_archive_patterns(rel_posix, cname, patterns, notebooks_dir=notebooks_dir):
            matched.append(p)

    live_callers = _find_live_callers(set(matched), all_live, root, notebooks_dir) if matched else {}
    moved: list[dict[str, str]] = []
    blocked: dict[str, list[str]] = {}

    for p in matched:
        rel_posix = p.resolve().relative_to(nb_root).as_posix()
        cname = call_name_from_path(p, root, notebooks_dir)
        if cname in live_callers and not force:
            blocked[cname] = live_callers[cname]
            continue
        dest = _unique_archive_dest(archive_root / rel_posix)
        dest_rel = dest.relative_to(nb_root).as_posix()
        moved.append({"call_name": cname, "src": rel_posix, "dst": dest_rel})
        if not dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(dest))
            _prune_empty_parents(p, nb_root)
            # Prune stale compiled module if present
            compiled_py = root / ".litlib_cache" / "compiled" / f"{cname.replace('.', '/')}.py"
            if compiled_py.is_file():
                compiled_py.unlink()
                _prune_empty_parents(compiled_py, root / ".litlib_cache" / "compiled")

    return {"moved": moved, "blocked": blocked, "dry_run": dry_run}

def restore_notebooks(
    root_dir: Path | str,
    patterns: list[str],
    *,
    notebooks_dir: str = "notebooks",
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Restore matching notebooks from `<notebooks_dir>/_archive/` back into `<notebooks_dir>/`."""
    root = Path(root_dir).resolve()
    nb_root = notebooks_root(root, notebooks_dir)
    archive_root = nb_root / ARCHIVE_DIRNAME
    if not archive_root.is_dir():
        return {"restored": [], "blocked": [], "dry_run": dry_run}

    archived: list[Path] = sorted(
        p for p in archive_root.rglob("*.ipynb") if ".ipynb_checkpoints" not in p.parts
    )
    restored: list[dict[str, str]] = []
    blocked: list[str] = []

    for p in archived:
        rel_from_archive = p.resolve().relative_to(archive_root.resolve()).as_posix()
        cname = ".".join(Path(rel_from_archive).with_suffix("").parts)
        if not _matches_archive_patterns(rel_from_archive, cname, patterns, notebooks_dir=notebooks_dir):
            continue
        dest = nb_root / rel_from_archive
        if dest.exists() and not force:
            blocked.append(rel_from_archive)
            continue
        restored.append({"call_name": cname, "src": f"{ARCHIVE_DIRNAME}/{rel_from_archive}", "dst": rel_from_archive})
        if not dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(dest))
            _prune_empty_parents(p, archive_root)

    return {"restored": restored, "blocked": blocked, "dry_run": dry_run}

__all__ = ['archive_notebooks', 'restore_notebooks']
