# Auto-exported by litlib from notebooks/litlib/index/reader.ipynb — do not edit by hand

"""Render any sub-notebook cleanly as Markdown (notes, signature, exported & scratch code) via `read_subnotebook_markdown`."""

from __future__ import annotations

from ..resolver.codec import extract_notebook_signature, notebook_to_messages, read_notebook
from ..resolver.paths import resolve_notebook_path

from pathlib import Path

def read_subnotebook_markdown(
    name: str,
    root_dir: Path | str,
    *,
    notebooks_dir: str = "notebooks",
    current_dialog: Path | str | None = None,
) -> str:
    """Thin dotted-name reader (`&litlib_read`) returning a clean markdown view of a sub-notebook."""
    nb_path, call_name = resolve_notebook_path(
        name, Path(root_dir), notebooks_dir=notebooks_dir, current_dialog=current_dialog
    )
    if not nb_path.is_file():
        return f"Sub-notebook `${call_name}` not found."
    nb = read_notebook(nb_path)
    parsed_in, ret_type = extract_notebook_signature(nb)
    sig = parsed_in.signature_str() if parsed_in else "()"
    if ret_type:
        sig = f"{sig} -> {ret_type}"
    msgs = notebook_to_messages(nb)
    parts = [f"# ${call_name}{sig}"]
    for idx, m in enumerate(msgs):
        mtype = m["msg_type"]
        content = m["content"].rstrip()
        flags = []
        if m.get("exported"):
            flags.append("exported")
        if m.get("skipped"):
            flags.append("skipped")
        flag_str = f" [{', '.join(flags)}]" if flags else ""
        if mtype == "code":
            parts.append(f"```python\n# cell {idx}{flag_str}\n{content}\n```")
        elif mtype == "prompt":
            parts.append(f"> **Prompt (cell {idx}{flag_str}):** {content}")
        else:
            parts.append(content)
    return "\n\n".join(p for p in parts if p)

__all__ = ['read_subnotebook_markdown']
