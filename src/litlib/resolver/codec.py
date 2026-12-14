# Auto-exported by litlib from notebooks/litlib/resolver/codec.ipynb — do not edit by hand

"""Git-clean SolveIt `.ipynb` codec (`messages_to_notebook`, `clean_notebook`, `notebook_to_messages`, `extract_notebook_signature`)."""

from __future__ import annotations

from ..transform.parsers import parse_inputs_cell, parse_inputs_spec, parse_return_line
from ..transform.types import ParsedInputs
from .paths import _EXPORT_DIRECTIVE

from pathlib import Path
from typing import Any
import nbformat
from nbformat import NotebookNode
from nbformat.v4 import new_code_cell, new_markdown_cell, new_notebook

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

__all__ = ['_cell_is_prompt', '_cell_is_skipped', '_cell_is_exported', 'messages_to_notebook', 'clean_notebook', 'clean_notebook_file', 'notebook_to_messages', 'read_notebook', 'write_notebook', 'extract_notebook_signature']
