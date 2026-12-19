# Auto-exported by litlib from litlib.core.ScopeStack — do not edit by hand

from __future__ import annotations

import re
from typing import Any

class ScopeStack:
    """
    Strict, in-place isolation of IPython's `user_ns` for nested inline frames.

    When `$ml.softmax(logits)` unfolds, the frame must see only its inputs — never the parent's variables — so the helper it builds stays pure and reusable. `ScopeStack` hides the parent's names on `push`, seeds the inputs, and restores the parent exactly on `pop`. The saved parent namespaces live here, on the stack, never on `Frame`.

    It edits `user_ns` in place and never swaps in a new dict, because IPython and SolveIt both hold references to that very dict object.

    ### Fields
    - `ns: dict[str, Any]` — the live namespace being isolated (IPython's `user_ns`).
    - `shared: frozenset[str]` — names visible in every frame: everything in `ns` when the stack was created (`get_ipython`, `In`, `__litlib__`, SolveIt's tools, …). IPython's history names (`_`, `__`, `___`, `_i`, `_ii`, `_iii`, `_i7`, `_7`), some created only after the first cells run, are shared too.

    ### Output
    - `type[ScopeStack]` — the `ScopeStack` class.
    """
    _HISTORY_RE = re.compile(r"_i?\d+|_{1,3}|_i{1,3}")

    def __init__(self, ns: dict[str, Any]) -> None:
        self.ns = ns
        self.shared = frozenset(ns)
        self._saved: list[dict[str, Any]] = []

    def __len__(self) -> int:
        return len(self._saved)

    def _owned(self) -> list[str]:
        return [k for k in self.ns if k not in self.shared and not self._HISTORY_RE.fullmatch(k)]

    def push(self, inputs: dict[str, Any]) -> None:
        self._saved.append({k: self.ns.pop(k) for k in self._owned()})
        self.ns.update(inputs)

    def pop(self) -> None:
        parent = self._saved.pop()
        for k in self._owned():
            del self.ns[k]
        self.ns.update(parent)

    def outer(self, name: str) -> tuple[bool, Any]:
        parent = self._saved[-1] if self._saved else {}
        return (name in parent, parent.get(name))

    def reset(self, inputs: dict[str, Any]) -> None:
        for k in self._owned():
            del self.ns[k]
        self.ns.update(inputs)

    def hint(self, exc: BaseException) -> str | None:
        name = getattr(exc, 'name', None)
        if not name or name in self.ns or not any(name in saved for saved in self._saved):
            return None
        return f"`{name}` is defined outside this `$` frame, which sees only its inputs: pull it in with `%arg {name}`, or pass it as an argument (`{name}={name}`)"

__all__ = ['ScopeStack']
