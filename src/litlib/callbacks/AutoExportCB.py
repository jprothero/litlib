# Auto-exported by litlib from litlib.callbacks.AutoExportCB — do not edit by hand

from __future__ import annotations

import re
from typing import Any

from litlib.core.Callback import Callback

class AutoExportCB(Callback):
    """
    Keeps `src/` in step with the notebooks: each `%return` exports the notebook's Python and reloads what changed, so `$` calls and plain imports run the new code straight away.

    A public notebook is always exported. A private `_` notebook is exported only once a public notebook has pulled it into `src/`; until then it runs in memory.

    The work is split across two hooks so that `%return` stays safe to retry. `before_return` renders the notebook without writing anything, and cancels the return if that fails (a bad signature, say), leaving the frame open to fix. It also cancels when the rendered module reads a name nothing in the notebook defines — typically a variable from a cell that was deleted after it ran, which the live namespace still has but the module never will. That is a real bug in the exported code, so `%return --force` does not skip it. Both checks apply to every notebook, private ones included, though a private notebook that does not render yet only fails once something runs it. `after_return` runs once the frame has closed and the parent's namespace is back: it writes `src/`, reloads the changed modules, and swaps stale references in that namespace.

    ### Output
    - `type[AutoExportCB]` — the `AutoExportCB` class.
    """
    def _exported(self, rt: Any, frame: Any) -> bool:
        target = resolve_path(frame.call_name, rt.root)
        return not target.is_private or target.py_path.is_file()

    def before_return(self, rt: Any, frame: Any) -> None:
        try:
            py_src, _ = _render_py(frame.messages, frame.call_name)
        except Exception as exc:
            if self._exported(rt, frame):
                raise Callback.CancelReturn(f"`%return` cancelled: {frame.call_name} can't be exported ({exc})") from exc
            return
        if names := _undefined_names(py_src):
            code = [m.get('content') or '' for m in frame.messages if (m.get('msg_type') or 'code') == 'code']
            n = next((n for n, text in enumerate(code, 1) if re.search(rf"\b{re.escape(names[0])}\b", text)), None)
            where = f"cell {n} uses" if n else "it uses"
            missing = ', '.join(f"`{name}`" for name in names)
            raise Callback.CancelReturn(f"`%return` cancelled: {where} {missing}, which nothing in {frame.call_name} defines (a variable from a deleted cell?)")

    def after_return(self, rt: Any, frame: Any) -> None:
        if self._exported(rt, frame):
            changed = export_nb(frame.call_name, rt.root)
            _refresh_modules(changed, rt.root / 'src', rt.ip.user_ns)

# Imported last, so that notebooks can call each other in any direction
from ..core._refresh_modules import _refresh_modules  # noqa: E402
from ..core.resolve_path import resolve_path  # noqa: E402
from ..nb._render_py import _render_py  # noqa: E402
from ..nb._undefined_names import _undefined_names  # noqa: E402
from ..nb.export_nb import export_nb  # noqa: E402

__all__ = ['AutoExportCB']
