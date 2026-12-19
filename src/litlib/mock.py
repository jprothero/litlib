# Auto-exported by litlib from litlib.mock — do not edit by hand

from __future__ import annotations

import contextlib
import functools
import inspect
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

def mock(call_name: str, fn: Callable[..., Any], root_dir: Path | str | None = None) -> AbstractContextManager[None]:
    """
    Replace a notebook's function with `fn` for the length of a `with` block, to run a pipeline without one of its slow, random or unfinished parts.

    ```python
    with litlib.mock("ml.total", lambda ys: 100):
        out = $app.run(ys)  # inside app.run, $ml.total(...) gives 100
    ```

    Both ways of calling it are covered: a `$` call, and the plain call that exported code makes. Nothing is written to disk, and the real function is back when the block ends, whether it finished, failed, or opened a frame. To leave a placeholder in place until it is written, use `%return --stub` instead.

    The stand-in accepts exactly the calls the real function accepts, so a mock can't hide a wrong one. Arguments are passed on as given, without filling in defaults: `lambda ys: 100` is enough for `(ys, k=2)` as long as no caller passes `k`.

    It is plain Python and doesn't need IPython. In a test, it also works as a decorator: `@litlib.mock("ml.total", lambda ys: 100)`.

    ### Inputs
    - `call_name: str` — root-absolute dotted name (e.g. `ml.total`) of a function notebook that exported code can call. A class can't be mocked, since a function in its place would break `isinstance`.
    - `fn: Callable[..., Any]` — called in its place, with the same arguments.
    - `root_dir: Path | str | None = None` — workspace root; defaults to the one litlib is running in, or else the nearest folder, from the current directory upward, that contains `notebooks/`.

    ### Output
    - `AbstractContextManager[None]` — the mock is active inside its `with` block.
    """
    root = _workspace_root(root_dir)
    target = resolve_path(call_name, root)
    if not callable(fn):
        raise TypeError(f"mock needs a function to call instead, such as `lambda *args: {fn!r}`")
    if not target.py_path.is_file():
        if not target.nb_path.is_file():
            raise FileNotFoundError(f"can't mock {target.call_name}: there is no such notebook in {root}")
        if target.is_private:
            raise ValueError(f"can't mock {target.call_name}: it is private and not exported, so no exported code calls it")
    @contextlib.contextmanager
    def active() -> Iterator[None]:
        real = _load_symbol(target, root)
        if isinstance(real, type):
            raise TypeError(f"can't mock {target.call_name}: it is a class, and a function in its place would break `isinstance`")
        sig = inspect.signature(real)

        @functools.wraps(real)
        def stand_in(*args: Any, **kwargs: Any) -> Any:
            sig.bind(*args, **kwargs)
            return fn(*args, **kwargs)

        user_ns = _user_ns()
        _swap_refs([(real, stand_in)], user_ns)
        try:
            yield
        finally:
            _swap_refs([(stand_in, real)], user_ns)
    return active()

# Imported last, so that notebooks can call each other in any direction
from .core._load_symbol import _load_symbol  # noqa: E402
from .core._swap_refs import _swap_refs  # noqa: E402
from .core._user_ns import _user_ns  # noqa: E402
from .core._workspace_root import _workspace_root  # noqa: E402
from .core.resolve_path import resolve_path  # noqa: E402

__all__ = ['mock']
