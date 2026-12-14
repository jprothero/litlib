# Auto-exported by litlib from notebooks/litlib/resolver/paths.ipynb — do not edit by hand

"""Folder-as-namespace path resolution (`$`, `$.`, `$..`), public/prefix notebook walking, and token-safe `$` call extraction."""

from __future__ import annotations

from ..transform.types import ParsedInputs, _DOTTED_NAME, _skip_string

import os
import re
from dataclasses import dataclass
from pathlib import Path

_SKIP_DIRS = frozenset(
    {
        ".git",
        ".ipynb_checkpoints",
        ".venv",
        "venv",
        "__pycache__",
        ".litlib_cache",
        ".litlib_index",
        ".pytest_cache",
        "node_modules",
        "build",
        "dist",
    }
)

_EXPORT_DIRECTIVE = re.compile(r"^[ \t]*#\|?[ \t]*export(?:s|i)?\b")

_FUTURE_OR_STAR_IMPORT = re.compile(r"^[ \t]*from[ \t]+(?:__future__[ \t]+import\b|\S+[ \t]+import[ \t]+\*)")

ARCHIVE_DIRNAME = "_archive"

COMPILER_VERSION = 4

def _extract_dollar_call_refs(text: str) -> list[str]:
    """Return raw `$name`, `$.name`, `$!name`, `$!.name` call references outside Python strings and `#` comments."""
    if "$" not in text:
        return []
    refs: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"'):
            i = _skip_string(text, i)
            continue
        if ch == "#":
            nl = text.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if ch != "$":
            i += 1
            continue
        j = i + 1
        if j < n and text[j] == "!":
            j += 1
        dot_start = j
        while j < n and text[j] == ".":
            j += 1
        dots = text[dot_start:j]
        m = _DOTTED_NAME.match(text, j)
        if m:
            ws = m.end()
            while ws < n and text[ws] in (" ", "\t"):
                ws += 1
            if ws < n and text[ws] == "(":
                refs.append(dots + m.group(0))
                i = ws + 1
                continue
        i += 1
    return refs

@dataclass(frozen=True)
class CompiledNotebook:
    """Result of compiling a `.ipynb` sub-notebook into an importable Python module."""

    call_name: str
    nb_path: Path
    py_path: Path
    inputs: ParsedInputs | None
    return_type: str | None
    used_exported_filter: bool
    source_hash: str

def normalize_call_name(raw: str) -> str:
    """Normalize `$stats.zscore` / `stats/zscore.ipynb` -> `stats.zscore`."""
    s = str(raw or "").strip().lstrip("$!").strip().replace("\\", "/")
    if s.endswith(".ipynb"):
        s = s[:-6]
    parts = [p for p in re.split(r"[./]+", s) if p and p != "."]
    return ".".join(parts)

def notebooks_root(root_dir: Path, notebooks_dir: str = "notebooks") -> Path:
    return (Path(root_dir).resolve() / notebooks_dir).resolve()

def call_name_from_path(nb_path: Path, root_dir: Path, notebooks_dir: str = "notebooks") -> str:
    """Derive dotted `$` call name from a path under `notebooks/`."""
    nb_root = notebooks_root(root_dir, notebooks_dir)
    resolved = nb_path.resolve()
    try:
        rel = resolved.relative_to(nb_root)
    except ValueError:
        rel = resolved.relative_to(Path(root_dir).resolve())
    return ".".join(rel.with_suffix("").parts)

def _relative_base_dir(
    n_dots: int,
    root_dir: Path,
    *,
    notebooks_dir: str = "notebooks",
    current_dialog: Path | str | None = None,
) -> Path:
    """Resolve leading dot count (`.` = current dir, `..` = parent dir) inside `<notebooks_dir>/`."""
    nb_root = notebooks_root(root_dir, notebooks_dir)
    base_dir = nb_root
    if current_dialog:
        cp = Path(current_dialog)
        if not cp.is_absolute():
            cp = (Path(root_dir).resolve() / cp).resolve()
        else:
            cp = cp.resolve()
        try:
            cp.relative_to(nb_root)
            base_dir = cp.parent
        except ValueError:
            base_dir = nb_root
    for _ in range(max(0, n_dots - 1)):
        if base_dir == nb_root:
            raise ValueError(f"Relative path with {'.' * n_dots!r} escapes above {notebooks_dir}/ root")
        base_dir = base_dir.parent
    return base_dir

def resolve_relative_prefix(
    prefix: str,
    root_dir: Path | str,
    *,
    notebooks_dir: str = "notebooks",
    current_dialog: Path | str | None = None,
) -> str:
    """Resolve an optional relative search/completion prefix (`.`, `..`, `.sub`) to a canonical dotted prefix."""
    s = str(prefix or "").strip().lstrip("$!").strip()
    if not s or not s.startswith("."):
        return s.strip(".")
    n_dots = len(s) - len(s.lstrip("."))
    rest = normalize_call_name(s[n_dots:])
    root = Path(root_dir).resolve()
    nb_root = notebooks_root(root, notebooks_dir)
    target_dir = _relative_base_dir(n_dots, root, notebooks_dir=notebooks_dir, current_dialog=current_dialog)
    if rest:
        target_dir = target_dir.joinpath(*rest.split("."))
    rel = target_dir.resolve().relative_to(nb_root)
    return ".".join(rel.parts)

def resolve_notebook_path(
    raw_name: str,
    root_dir: Path,
    *,
    notebooks_dir: str = "notebooks",
    current_dialog: Path | str | None = None,
) -> tuple[Path, str]:
    """Resolve `$name` / `$A.B` / `$.name` / `$.sub.B` / `$..name` to `(absolute_path, canonical_call_name)`.

    Rules:
    - Non-relative (`$foo`, `$A.B`) -> ALWAYS resolves from `<notebooks_dir>/` root.
    - Explicit relative (`$.foo`, `$.sub.foo`, `$..foo`) -> resolves relative to `current_dialog`'s folder
      inside `<notebooks_dir>/` (or `<notebooks_dir>/` root if outside `<notebooks_dir>/`).
    """
    s = str(raw_name or "").strip().lstrip("$!").strip().replace("\\", "/")
    if not s:
        raise ValueError(f"Invalid notebook call name: {raw_name!r}")
    nb_root = notebooks_root(root_dir, notebooks_dir)

    if s.startswith("."):
        n_dots = len(s) - len(s.lstrip("."))
        rest = normalize_call_name(s[n_dots:])
        if not rest:
            raise ValueError(f"Invalid relative notebook call name: {raw_name!r}")
        base_dir = _relative_base_dir(n_dots, root_dir, notebooks_dir=notebooks_dir, current_dialog=current_dialog)
        parts = rest.split(".")
        target = base_dir.joinpath(*parts[:-1], f"{parts[-1]}.ipynb").resolve()
        return target, call_name_from_path(target, root_dir, notebooks_dir)

    clean = normalize_call_name(s)
    if not clean:
        raise ValueError(f"Invalid notebook call name: {raw_name!r}")
    parts = clean.split(".")
    target = nb_root.joinpath(*parts[:-1], f"{parts[-1]}.ipynb").resolve()
    return target, clean

def iter_notebooks(root_dir: Path, notebooks_dir: str = "notebooks") -> list[Path]:
    """Walk `<notebooks_dir>` returning public `.ipynb` files (skipping `.` and `_`-prefixed folders/files)."""
    nb_root = notebooks_root(root_dir, notebooks_dir)
    if not nb_root.is_dir():
        return []
    found: list[Path] = []
    seen_dirs: set[Path] = set()
    for dirpath, dirnames, filenames in os.walk(nb_root, followlinks=True):
        real_dir = Path(dirpath).resolve()
        if real_dir in seen_dirs:
            dirnames[:] = []
            continue
        seen_dirs.add(real_dir)
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith((".", "_")))
        base = Path(dirpath)
        for fname in sorted(filenames):
            if fname.endswith(".ipynb") and fname != "CRAFT.ipynb" and not fname.startswith((".", "_")):
                found.append(base / fname)
    return sorted(found, key=lambda p: (p.as_posix().lower(), p.as_posix()))

def iter_prefix_notebooks(root_dir: Path, prefix: str, notebooks_dir: str = "notebooks") -> list[Path]:
    """Walk an explicitly addressed subtree `<notebooks_dir>/<prefix>/` (allowing `_`-prefixed ancestor folders).

    Files and nested folders starting with `.` or `_` *inside* the target prefix remain private (e.g. `_dev.ipynb`).
    """
    nb_root = notebooks_root(root_dir, notebooks_dir)
    parts = [p for p in prefix.strip().strip(".").split(".") if p]
    if not parts:
        return iter_notebooks(root_dir, notebooks_dir)
    target = nb_root.joinpath(*parts)
    if target.is_file():
        return [target]
    nb_file = target.with_suffix(".ipynb")
    if nb_file.is_file() and not target.is_dir():
        return [nb_file]
    if not target.is_dir():
        return []
    found: list[Path] = []
    seen_dirs: set[Path] = set()
    for dirpath, dirnames, filenames in os.walk(target, followlinks=True):
        real_dir = Path(dirpath).resolve()
        if real_dir in seen_dirs:
            dirnames[:] = []
            continue
        seen_dirs.add(real_dir)
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith((".", "_")))
        base = Path(dirpath)
        for fname in sorted(filenames):
            if fname.endswith(".ipynb") and fname != "CRAFT.ipynb" and not fname.startswith((".", "_")):
                found.append(base / fname)
    return sorted(found, key=lambda p: (p.as_posix().lower(), p.as_posix()))

def _prune_empty_parents(path: Path, stop_at: Path) -> None:
    cur = path.parent.resolve()
    stop = stop_at.resolve()
    while cur != stop and stop in cur.parents:
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent

__all__ = ['_SKIP_DIRS', '_EXPORT_DIRECTIVE', '_FUTURE_OR_STAR_IMPORT', 'ARCHIVE_DIRNAME', 'COMPILER_VERSION', '_extract_dollar_call_refs', 'CompiledNotebook', 'normalize_call_name', 'notebooks_root', 'call_name_from_path', 'resolve_relative_prefix', 'resolve_notebook_path', 'iter_notebooks', 'iter_prefix_notebooks', '_prune_empty_parents']
