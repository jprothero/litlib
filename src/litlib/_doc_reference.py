# Auto-exported by litlib from litlib._doc_reference — do not edit by hand

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

def _doc_reference(call_name: str, entries: dict[str, Any], root: Path) -> str:
    """The page of one public notebook: how to import it, its signature, the text of Cell 0, what it calls and what calls it, and all its other cells folded away below. Other public notebooks are linked, private ones only named."""
    package, _, symbol = call_name.rpartition('.')
    entry = entries[call_name]
    messages = read_nb(root.joinpath('notebooks', *call_name.split('.')).with_suffix('.ipynb'))
    _, doc = _split_cell0(messages)
    usage = f"from {package} import {symbol}" + ('' if entry.title.startswith('class ') else f"\n\n{entry.title}")
    parts = [f"```python\n{usage}\n```", "**This is a stub:** it returns a placeholder for now." if entry.stub else '', doc]
    callers = [name for name, other in sorted(entries.items()) if call_name in other.refs]
    for label, names in (('Calls', entry.refs), ('Called by', callers)):
        links = []
        for name in names:
            private = any(part.startswith('_') for part in name.split('.'))
            path = os.path.relpath(name.replace('.', '/'), package.replace('.', '/')).replace(os.sep, '/')
            links.append(f"`{name}`" if private or name not in entries or not entries[name].found else f"[`{name}`]({path}.md)")
        if links:
            parts.append(f"**{label}:** {', '.join(links)}")
    has_cell0 = messages and messages[0].get('msg_type') == 'note'
    source = _nb_markdown(messages[1:] if has_cell0 else messages)
    nb = f"notebooks/{call_name.replace('.', '/')}.ipynb"
    parts.append(f"<details>\n<summary>Source: {nb}</summary>\n\n{source}\n\n</details>")
    page = _doc_page(nb, symbol, '\n\n'.join(part for part in parts if part), entry.summary)
    return page

# Imported last, so that notebooks can call each other in any direction
from ._doc_page import _doc_page  # noqa: E402
from .nb._nb_markdown import _nb_markdown  # noqa: E402
from .nb._split_cell0 import _split_cell0  # noqa: E402
from .nb.read_nb import read_nb  # noqa: E402

__all__ = ['_doc_reference']
