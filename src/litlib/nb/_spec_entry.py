# Auto-exported by litlib from litlib.nb._spec_entry — do not edit by hand

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

def _spec_entry(call_name: str, nb_path: Path | None) -> SimpleNamespace:
    """
    What `spec()` says about one notebook: `title` (`total(ys) -> float`, or `class Frame`), `summary`, `refs` (the notebooks it calls), `signed` (whether Cell 0 has a signature), `stub`, `found` (whether there is a notebook), and `problem`, why it can't be exported (`''` if it can).

    The calls come from the exporter, so one in a string or a comment doesn't count. A notebook that can't be read or exported still gets an entry, with the reason. `title` is `None` only for a notebook with no signature that isn't a class or function either: a page of notes. `nb_path` is `None` for a notebook that is called but doesn't exist.
    """
    symbol = call_name.rsplit('.', 1)[-1]
    entry = SimpleNamespace(title=symbol, summary='', refs=[], signed=False, stub=False, found=nb_path is not None, problem='' if nb_path else 'there is no such notebook')
    if nb_path:
        try:
            messages = read_nb(nb_path)
            sig, doc = _split_cell0(messages)
            is_class = (sig or '').endswith(f"-> type[{symbol}]")
            entry.title = f"class {symbol}" if is_class else f"{symbol}{sig}" if sig else None
            entry.summary = _summary(doc)
            entry.signed = sig is not None
            entry.stub = _is_stub(messages)
            py_src, entry.refs = _render_py(messages, call_name)
            if sig is None:  # it exported, so it defines the class or function itself
                node = next(n for n in ast.parse(py_src).body if getattr(n, 'name', None) == symbol)
                entry.title = f"class {symbol}" if isinstance(node, ast.ClassDef) else f"{symbol}({ast.unparse(node.args)})"
        except Exception as e:  # whatever is wrong with the notebook, the spec shows it instead of failing
            line = (getattr(e, 'text', None) or '').strip()
            entry.problem = f"{getattr(e, 'msg', None) or e}{f' in `{line}`' if line else ''}".removeprefix(f"{call_name}: ")
    return entry

# Imported last, so that notebooks can call each other in any direction
from ._is_stub import _is_stub  # noqa: E402
from ._render_py import _render_py  # noqa: E402
from ._split_cell0 import _split_cell0  # noqa: E402
from ._summary import _summary  # noqa: E402
from .read_nb import read_nb  # noqa: E402

__all__ = ['_spec_entry']
