# Auto-exported by litlib from notebooks/litlib/resolver/move.ipynb — do not edit by hand

"""Token-safe notebook/folder move & rename (`move_notebooks`, `rewrite_call_refs`), preserving valid relative `$.` sibling calls."""

from __future__ import annotations

from ..transform.types import _DOTTED_NAME, _skip_string
from .codec import _cell_is_prompt, _cell_is_skipped, clean_notebook, read_notebook, write_notebook
from .paths import ARCHIVE_DIRNAME, _SKIP_DIRS, _prune_empty_parents, call_name_from_path, notebooks_root, resolve_notebook_path

import os
import shutil
from pathlib import Path
from typing import Any
from nbformat import NotebookNode

def _norm_nb_rel(raw: str, notebooks_dir: str = "notebooks") -> str:
    s = str(raw or "").strip().lstrip("$!").strip("/")
    prefix = f"{notebooks_dir.strip('/')}/"
    if s.startswith(prefix):
        s = s[len(prefix) :]
    if s.endswith(".ipynb"):
        s = s[:-6]
    return s.replace(".", "/").strip("/")

def _iter_all_notebooks_for_rewrite(nb_root: Path) -> list[Path]:
    """Walk all `.ipynb` files under `nb_root` (including `_`-prefixed dialogs, excluding `_archive` & skip dirs)."""
    if not nb_root.exists():
        return []
    out: list[Path] = []
    for cur, dirnames, filenames in os.walk(nb_root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and d != ARCHIVE_DIRNAME)
        for fn in sorted(filenames):
            if fn.endswith(".ipynb"):
                out.append(Path(cur) / fn)
    return out

def _rewrite_prefix_match(prefix: str, prefix_map: dict[str, str]) -> str | None:
    """Rewrite a search namespace prefix (`$old."q"` or `$old.sub."q"`) using longest-match `prefix_map`."""
    best_old: str | None = None
    for old_p in prefix_map:
        if prefix == old_p or prefix.startswith(old_p + "."):
            if best_old is None or len(old_p) > len(best_old):
                best_old = old_p
    if best_old is None:
        return None
    new_p = prefix_map[best_old]
    return new_p if prefix == best_old else f"{new_p}{prefix[len(best_old) :]}"

def rewrite_call_refs(
    text: str,
    rename_map: dict[str, str],
    root_dir: Path | str,
    *,
    notebooks_dir: str = "notebooks",
    current_dialog: Path | str | None = None,
    new_dialog_path: Path | str | None = None,
    prefix_map: dict[str, str] | None = None,
) -> str:
    """Token-safely rewrite `$` / `$!` / `$.` calls and `$prefix."query"` searches outside strings/comments."""
    if (not rename_map and not prefix_map) or "$" not in text:
        return text
    root = Path(root_dir).resolve()
    dest_dialog = new_dialog_path if new_dialog_path is not None else current_dialog

    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"'):
            end = _skip_string(text, i)
            out.append(text[i:end])
            i = end
            continue
        if ch == "#":
            nl = text.find("\n", i)
            end = n if nl == -1 else nl
            out.append(text[i:end])
            i = end
            continue
        if ch != "$":
            out.append(ch)
            i += 1
            continue

        j = i + 1
        # Bare root search `$"..."` — skip string literal intact
        if j < n and text[j] in ("'", '"'):
            end_s = _skip_string(text, j)
            out.append(text[i:end_s])
            i = end_s
            continue

        is_edit = False
        if j < n and text[j] == "!":
            is_edit = True
            j += 1

        dot_start = j
        while j < n and text[j] == ".":
            j += 1
        dots = text[dot_start:j]

        # Relative folder search `$."..."` / `$.."..."` — stays relative to its dialog
        if not is_edit and dots and j < n and text[j] in ("'", '"'):
            end_s = _skip_string(text, j)
            out.append(text[i:end_s])
            i = end_s
            continue

        m = _DOTTED_NAME.match(text, j)
        if not m:
            out.append(ch)
            i += 1
            continue

        raw_ref = dots + m.group(0)
        k = m.end()

        # 1. Prefixed search: `$prefix."query"` (or relative `$.sub."query"`)
        if not is_edit and k + 1 < n and text[k] == "." and text[k + 1] in ("'", '"'):
            end_s = _skip_string(text, k + 1)
            if not dots and prefix_map:
                new_prefix = _rewrite_prefix_match(raw_ref, prefix_map)
                if new_prefix:
                    out.append(f"${new_prefix}{text[k:end_s]}")
                    i = end_s
                    continue
            out.append(text[i:end_s])
            i = end_s
            continue

        # 2. Call: `$name(...)`, `$.name(...)`, `$!name(...)`, `$!.name(...)`
        ws = k
        while ws < n and text[ws] in (" ", "\t"):
            ws += 1
        if ws < n and text[ws] == "(":
            try:
                _, resolved_name = resolve_notebook_path(
                    raw_ref,
                    root,
                    notebooks_dir=notebooks_dir,
                    current_dialog=str(current_dialog) if current_dialog is not None else None,
                )
            except ValueError:
                out.append(text[i : ws + 1])
                i = ws + 1
                continue
            target_after = rename_map.get(resolved_name, resolved_name)
            needs_rewrite = resolved_name in rename_map
            if dots:
                # For explicit relative calls (`$.foo`), keep relative if it STILL resolves to `target_after`
                # from `dest_dialog` (e.g. moving a whole folder together), otherwise rewrite to `$target_after`!
                still_matches = False
                try:
                    _, after_rel_name = resolve_notebook_path(
                        raw_ref,
                        root,
                        notebooks_dir=notebooks_dir,
                        current_dialog=str(dest_dialog) if dest_dialog is not None else None,
                    )
                    still_matches = after_rel_name == target_after
                except ValueError:
                    still_matches = False
                needs_rewrite = not still_matches
            if needs_rewrite:
                dollar_prefix = "$!" if is_edit else "$"
                out.append(f"{dollar_prefix}{target_after}{text[k : ws + 1]}")
            else:
                out.append(text[i : ws + 1])
            i = ws + 1
            continue

        out.append(ch)
        i += 1
    return "".join(out)

def move_notebooks(
    root_dir: Path | str,
    src: str,
    dst: str,
    *,
    notebooks_dir: str = "notebooks",
    dry_run: bool = False,
    force: bool = False,
    skip_paths: set[Path] | None = None,
) -> dict[str, Any]:
    """Move/rename a notebook or folder under `<notebooks_dir>/`, rewriting `$` callers and pruning cache."""
    root = Path(root_dir).resolve()
    nb_root = notebooks_root(root, notebooks_dir)
    src_rel = _norm_nb_rel(src, notebooks_dir)
    dst_rel = _norm_nb_rel(dst, notebooks_dir)
    if not src_rel or not dst_rel:
        raise ValueError("Both source and destination must be non-empty.")

    src_dir = nb_root / src_rel
    src_file = nb_root / f"{src_rel}.ipynb"
    dst_dir = nb_root / dst_rel
    dst_file = nb_root / f"{dst_rel}.ipynb"

    pairs: list[tuple[Path, Path]] = []
    if src_dir.is_dir():
        for cur, dirnames, filenames in os.walk(src_dir):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
            for fn in sorted(filenames):
                if fn.endswith(".ipynb"):
                    p = Path(cur) / fn
                    pairs.append((p, dst_dir / p.relative_to(src_dir)))
    elif src_file.is_file():
        target = (dst_dir / src_file.name) if dst_dir.is_dir() else dst_file
        pairs.append((src_file, target))
    else:
        raise FileNotFoundError(f"Source not found under {notebooks_dir}/: {src}")

    moved: list[dict[str, str]] = []
    blocked: list[str] = []
    rename_map: dict[str, str] = {}
    path_map: dict[Path, Path] = {}

    for p_src, p_dst in pairs:
        if p_src.resolve() == p_dst.resolve():
            continue
        dst_posix = p_dst.resolve().relative_to(nb_root).as_posix()
        if p_dst.exists() and not force:
            blocked.append(dst_posix)
            continue
        old_name = call_name_from_path(p_src, root, notebooks_dir)
        new_name = call_name_from_path(p_dst, root, notebooks_dir)
        src_posix = p_src.resolve().relative_to(nb_root).as_posix()
        moved.append({"old_call_name": old_name, "new_call_name": new_name, "src": src_posix, "dst": dst_posix})
        rename_map[old_name] = new_name
        path_map[p_src.resolve()] = p_dst.resolve()

    prefix_map: dict[str, str] = {}
    if src_dir.is_dir() and rename_map:
        src_prefix = src_rel.replace("/", ".")
        dst_prefix = dst_rel.replace("/", ".")
        if src_prefix != dst_prefix:
            prefix_map[src_prefix] = dst_prefix

    updated_callers: list[str] = []
    caller_updates: list[tuple[Path, NotebookNode]] = []
    skip_set = {Path(p).resolve() for p in (skip_paths or ())}
    if rename_map or prefix_map:
        for nb_path in _iter_all_notebooks_for_rewrite(nb_root):
            if nb_path.resolve() in skip_set:
                continue
            try:
                nb = read_notebook(nb_path)
            except Exception:
                continue
            final_path = path_map.get(nb_path.resolve(), nb_path.resolve())
            changed = False
            for cell in nb.cells:
                if cell.cell_type != "code" or _cell_is_prompt(cell) or _cell_is_skipped(cell):
                    continue
                src_text = str(cell.source or "")
                new_text = rewrite_call_refs(
                    src_text,
                    rename_map,
                    root,
                    notebooks_dir=notebooks_dir,
                    current_dialog=nb_path,
                    new_dialog_path=final_path,
                    prefix_map=prefix_map,
                )
                if new_text != src_text:
                    cell.source = new_text
                    changed = True
            if changed:
                updated_callers.append(final_path.relative_to(nb_root).as_posix())
                caller_updates.append((final_path, nb))

    if not dry_run:
        for p_src, p_dst in path_map.items():
            old_name = call_name_from_path(p_src, root, notebooks_dir)
            p_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p_src), str(p_dst))
            _prune_empty_parents(p_src, nb_root)
            compiled_py = root / ".litlib_cache" / "compiled" / f"{old_name.replace('.', '/')}.py"
            if compiled_py.is_file():
                compiled_py.unlink()
                _prune_empty_parents(compiled_py, root / ".litlib_cache" / "compiled")
        for final_path, nb in caller_updates:
            write_notebook(clean_notebook(nb), final_path)

    return {
        "moved": moved,
        "updated_callers": sorted(updated_callers),
        "blocked": blocked,
        "dry_run": dry_run,
        "rename_map": rename_map,
        "prefix_map": prefix_map,
    }

__all__ = ['rewrite_call_refs', 'move_notebooks']
