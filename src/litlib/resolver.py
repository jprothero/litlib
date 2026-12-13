"""`notebooks/` folder-as-namespace resolver, SolveIt `.ipynb` codec, and nbdev-style compiler."""

from __future__ import annotations

import ast
import datetime as _dt
import fnmatch
import hashlib
import importlib.util
import os
import re
import shutil
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import nbformat
from nbformat import NotebookNode
from nbformat.v4 import new_code_cell, new_markdown_cell, new_notebook

from litlib.transform import (
    _DOTTED_NAME,
    ParsedInputs,
    _skip_string,
    parse_inputs_cell,
    parse_inputs_spec,
    parse_return_line,
    transform_source,
)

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
    return sorted(found)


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
    return sorted(found)


def _cell_is_prompt(cell: NotebookNode) -> bool:
    meta = cell.get("metadata") or {}
    si = meta.get("solveit") or {}
    return si.get("msg_type") == "prompt" or meta.get("msg_type") == "prompt"


def _cell_is_skipped(cell: NotebookNode) -> bool:
    meta = cell.get("metadata") or {}
    si = meta.get("solveit") or {}
    return bool(si.get("skipped") or meta.get("skipped"))


def _cell_is_exported(cell: NotebookNode) -> bool:
    if cell.get("cell_type") != "code":
        return False
    meta = cell.get("metadata") or {}
    si = meta.get("solveit") or {}
    if si.get("exported") or meta.get("exported"):
        return True
    for ln in str(cell.get("source") or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        return bool(_EXPORT_DIRECTIVE.match(s))
    return False


_SOLVEIT_BOOL_FLAGS = (
    "exported",
    "skipped",
    "i_collapsed",
    "o_collapsed",
    "heading_collapsed",
    "pinned",
)


def _build_sparse_solveit_meta(
    *,
    msg_type: str,
    cell_type: str,
    flags: dict[str, Any],
    output: str = "",
) -> dict[str, Any]:
    """Keep only non-default SolveIt metadata (and `output` only on non-code cells such as AI prompts)."""
    si: dict[str, Any] = {}
    default_msg_type = "code" if cell_type == "code" else "note"
    if msg_type and msg_type != default_msg_type:
        si["msg_type"] = msg_type
    for k in _SOLVEIT_BOOL_FLAGS:
        if flags.get(k):
            si[k] = 1
    if cell_type != "code" and output:
        si["output"] = output
    return si


def messages_to_notebook(messages: list[dict[str, Any]], *, inputs_spec: str | None = None) -> NotebookNode:
    """Convert SolveIt `dialoghelper` messages into a git-clean `.ipynb` notebook.

    Strips volatile code-cell outputs, execution counts, and random cell UUIDs while preserving
    notes, SolveIt AI prompt replies, non-default SolveIt flags (`exported`, `skipped`, ...),
    and `metadata.litlib`.
    """
    cells: list[NotebookNode] = []
    for m in messages:
        msg_type = str(m.get("msg_type") or "code")
        content = str(m.get("content") or "")
        output = str(m.get("output") or "")
        # Prune unused empty blank cells (e.g. skipped blank body cell on one-liner `%return x * 2`)
        if not content.strip() and (msg_type == "code" or not output.strip()):
            continue
        cid = f"c{len(cells):03d}"
        if msg_type == "code":
            cell = new_code_cell(content, id=cid)
            cell.execution_count = None
            cell.outputs = []
        else:
            # Both `note` and `prompt` persist cleanly as markdown cells with SolveIt metadata
            cell = new_markdown_cell(content, id=cid)
        si_meta = _build_sparse_solveit_meta(
            msg_type=msg_type,
            cell_type=cell.cell_type,
            flags=m,
            output=output,
        )
        if si_meta:
            cell.metadata["solveit"] = si_meta
        cells.append(cell)
    nb_meta: dict[str, Any] = {"version": 1}
    if inputs_spec is not None:
        nb_meta["inputs"] = inputs_spec
    return new_notebook(cells=cells, metadata={"litlib": nb_meta})


_VOLATILE_CELL_META_KEYS = frozenset({"execution", "collapsed", "scrolled", "ExecuteTime", "jupyter", "transient"})
_VOLATILE_NB_META_KEYS = frozenset({"kernelspec", "language_info", "widgets", "orig_nbformat"})


def clean_notebook(nb: NotebookNode) -> NotebookNode:
    """Normalize an `.ipynb` in `nbdev_clean` style while preserving ALL `litlib` and SolveIt metadata.

    Uses a blocklist (never strips unknown SolveIt/custom metadata keys like `exported`, `solveit_ai`, etc.):
    - Assigns deterministic cell IDs (`c000`, `c001`, ...) so unchanged cells never churn in git diffs.
    - Strips code-cell `outputs`, `execution_count`, and volatile Jupyter runtime metadata (`execution`, `kernelspec`, ...).
    - Preserves `metadata.litlib`, SolveIt native cell/notebook metadata (`exported`, `skipped`, AI prompts, etc.).
    """
    cleaned_cells: list[NotebookNode] = []
    for cell in nb.cells:
        meta = dict(cell.get("metadata") or {})
        si_raw = meta.get("solveit")
        si = dict(si_raw) if isinstance(si_raw, dict) else {}
        output = str(si.get("output") or "")
        src = str(cell.get("source") or "")
        if not src.strip() and (cell.cell_type == "code" or not output.strip()):
            continue

        cid = f"c{len(cleaned_cells):03d}"
        if cell.cell_type == "code":
            new_cell = new_code_cell(src, id=cid)
            new_cell.execution_count = None
            new_cell.outputs = []
        elif cell.cell_type == "raw":
            new_cell = nbformat.v4.new_raw_cell(src, id=cid)
        else:
            new_cell = new_markdown_cell(src, id=cid)

        # Preserve all non-volatile cell metadata (including SolveIt's native `exported`, `skipped`, etc.)
        new_meta: dict[str, Any] = {k: v for k, v in meta.items() if k not in _VOLATILE_CELL_META_KEYS}
        if isinstance(si_raw, dict):
            raw_msg_type = si.get("msg_type") or new_meta.get("msg_type")
            msg_type = str(raw_msg_type) if raw_msg_type else ("code" if cell.cell_type == "code" else "note")
            flags = {k: si.get(k, 0) for k in _SOLVEIT_BOOL_FLAGS}
            si_meta = _build_sparse_solveit_meta(
                msg_type=msg_type,
                cell_type=new_cell.cell_type,
                flags=flags,
                output=output,
            )
            # Preserve any extra custom keys inside `solveit` dict too
            for k, v in si.items():
                if k not in _SOLVEIT_BOOL_FLAGS and k not in ("msg_type", "output"):
                    si_meta[k] = v
            if si_meta:
                new_meta["solveit"] = si_meta
            else:
                new_meta.pop("solveit", None)
        new_cell.metadata = nbformat.from_dict(new_meta)
        cleaned_cells.append(new_cell)

    nb_meta = {k: v for k, v in (nb.get("metadata") or {}).items() if k not in _VOLATILE_NB_META_KEYS}
    return new_notebook(cells=cleaned_cells, metadata=nb_meta)


def _serialize_notebook(nb: NotebookNode) -> str:
    text = nbformat.writes(nb)
    return text if text.endswith("\n") else text + "\n"


def clean_notebook_file(nb_path: Path) -> bool:
    """Clean a single `.ipynb` file in place. Returns `True` iff the file contents changed."""
    nb_path = Path(nb_path)
    before = nb_path.read_text(encoding="utf-8")
    nb = nbformat.reads(before, as_version=4)
    cleaned = clean_notebook(nb)
    after = _serialize_notebook(cleaned)
    if after == before:
        return False
    nb_path.write_text(after, encoding="utf-8", newline="\n")
    return True


def notebook_to_messages(nb: NotebookNode) -> list[dict[str, Any]]:
    """Convert a `.ipynb` notebook back into SolveIt `dialoghelper` message specs for unfolding (`$!`)."""
    msgs: list[dict[str, Any]] = []
    for cell in nb.cells:
        si = (cell.get("metadata") or {}).get("solveit") or {}
        if si.get("msg_type"):
            msg_type = str(si["msg_type"])
        else:
            msg_type = "code" if cell.cell_type == "code" else "note"
        output = str(si.get("output") or "")
        if not output and cell.cell_type == "code" and cell.get("outputs"):
            chunks: list[str] = []
            for o in cell.outputs:
                if o.get("text"):
                    chunks.append(str(o["text"]))
                elif isinstance(o.get("data"), dict) and o["data"].get("text/plain"):
                    chunks.append(str(o["data"]["text/plain"]))
            output = "".join(chunks)
        msgs.append(
            {
                "content": str(cell.source or ""),
                "msg_type": msg_type,
                "output": output,
                "exported": int(bool(si.get("exported", 0))),
                "skipped": int(bool(si.get("skipped", 0))),
                "i_collapsed": int(bool(si.get("i_collapsed", 0))),
                "o_collapsed": int(bool(si.get("o_collapsed", 0))),
                "heading_collapsed": int(bool(si.get("heading_collapsed", 0))),
                "pinned": int(bool(si.get("pinned", 0))),
            }
        )
    return msgs


def read_notebook(nb_path: Path) -> NotebookNode:
    return nbformat.read(str(nb_path), as_version=4)


def write_notebook(nb: NotebookNode, nb_path: Path) -> Path:
    nb_path.parent.mkdir(parents=True, exist_ok=True)
    nb_path.write_text(_serialize_notebook(nb), encoding="utf-8", newline="\n")
    return nb_path


def extract_notebook_signature(nb: NotebookNode) -> tuple[ParsedInputs | None, str | None]:
    """Return `(ParsedInputs | None, return_type | None)` from an explicit inputs cell or notebook metadata."""
    parsed_in: ParsedInputs | None = None
    ret_type: str | None = None
    for cell in nb.cells:
        if cell.cell_type != "code" or _cell_is_prompt(cell):
            continue
        if parsed_in is None:
            pi = parse_inputs_cell(cell.source)
            if pi is not None:
                parsed_in = pi
        for ln in cell.source.splitlines():
            rt = parse_return_line(ln)
            if rt is not None:
                ret_type = rt.return_type
    if parsed_in is None:
        meta = (nb.get("metadata") or {}).get("litlib") or {}
        if "inputs" in meta and meta["inputs"] is not None:
            parsed_in = parse_inputs_spec(str(meta["inputs"]), style="meta")
    return parsed_in, ret_type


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


def _prune_empty_parents(path: Path, stop_at: Path) -> None:
    cur = path.parent.resolve()
    stop = stop_at.resolve()
    while cur != stop and stop in cur.parents:
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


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
