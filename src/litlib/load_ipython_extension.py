# Auto-exported by litlib from litlib.load_ipython_extension — do not edit by hand

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

from litlib.callbacks.ArgPullCB import ArgPullCB
from litlib.callbacks.AutoExportCB import AutoExportCB
from litlib.callbacks.DebugUnfoldCB import DebugUnfoldCB
from litlib.callbacks.HITLGateCB import HITLGateCB
from litlib.callbacks.LinearFreshnessCB import LinearFreshnessCB
from litlib.core.Callback import Callback

def load_ipython_extension(ip: Any, root_dir: Path | str | None = None, dh: Any = None, cbs: list | None = None) -> Runtime:
    """
    Wire a `Runtime` into an IPython shell — the entry point behind `%load_ext litlib`.

    Registers `transform_source` as an input transformer, records frame cells through IPython's `pre_run_cell` / `post_run_cell` events, and quietly halts the calling cell when a frame opens. Inside SolveIt, frames are laid out in the dialog through a `Bridge`; elsewhere a one-line banner marks the open frame. Safe to run twice: an earlier runtime's hooks are removed first, so nothing ever fires twice.

    ### Inputs
    - `ip: Any` — the IPython shell (`get_ipython()`).
    - `root_dir: Path | str | None = None` — workspace root; defaults to the nearest folder, from the current directory upward, that contains `notebooks/`.
    - `dh: Any = None` — SolveIt's `dialoghelper.core` (or a stand-in with the same functions); found automatically when it is installed.
    - `cbs: list | None = None` — the callbacks; defaults to `[AutoExportCB(), DebugUnfoldCB(), LinearFreshnessCB(), ArgPullCB(), HITLGateCB()]`, so every `%return` keeps `src/` in step, a failing call opens where it failed, `%arg` can add an input from inside a frame, and in SolveIt a `%return` saves only cells that ran, in order, and only a person — not the AI — opens or closes a frame.

    ### Output
    - `Runtime` — the new runtime, also bound as `__litlib__` in the user namespace.
    """
    if root_dir is None:
        root_dir = _find_root()
    if (old := ip.user_ns.get('__litlib__')) is not None:
        for event in ('pre_run_cell', 'post_run_cell'):
            if (hook := getattr(old, event, None)) in ip.events.callbacks[event]:
                ip.events.unregister(event, hook)
        if (old_transform := getattr(old, 'transform', None)) in ip.input_transformers_cleanup:
            ip.input_transformers_cleanup.remove(old_transform)
    if dh is None and importlib.util.find_spec('dialoghelper') is not None:
        dh = importlib.import_module('dialoghelper.core')
    bridge = Bridge(dh) if dh is not None else None
    cbs = [AutoExportCB(), DebugUnfoldCB(), LinearFreshnessCB(), ArgPullCB(), HITLGateCB()] if cbs is None else cbs
    rt = Runtime(ip, root_dir, bridge, cbs)
    ip.input_transformers_cleanup.append(rt.transform)
    ip.events.register('pre_run_cell', rt.pre_run_cell)
    ip.events.register('post_run_cell', rt.post_run_cell)
    ip.set_custom_exc((rt.Unfold, Callback.CancelEnter, Callback.CancelReturn, NameError), rt.show_exception)
    return rt

# Imported last, so that notebooks can call each other in any direction
from .core.Bridge import Bridge  # noqa: E402
from .core.Runtime import Runtime  # noqa: E402
from .core._find_root import _find_root  # noqa: E402

__all__ = ['load_ipython_extension']
