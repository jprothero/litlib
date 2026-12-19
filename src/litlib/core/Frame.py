# Auto-exported by litlib from litlib.core.Frame — do not edit by hand

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

@dataclass
class Frame:
    """
    Mutable state for one active inline sub-notebook unfold on `Runtime`'s frame stack.

    When a `$pkg.fn(...)` call unfolds inline inside a SolveIt dialog (because the notebook does not exist yet, was reopened with `$!`, or raised an error), `Runtime` pushes a `Frame` onto its stack and pops it on `%return` or `%revert`.

    ### Fields
    - `call_name: str` — root-absolute dotted name (e.g. `ml.softmax`).
    - `nb_path: Path` — target `.ipynb` path where `%return` writes the notebook.
    - `sig: str = ""` — live Python-native signature (e.g. `(logits: list[float]) -> list[float]`). In SolveIt, the `↳` line shows it and can be edited.
    - `inputs: dict[str, Any]` — bound call arguments seeded into the isolated scope (updated live by `%arg`).
    - `caller_msgid: str | None` — SolveIt message ID of the calling cell (receives the folded result).
    - `header_msgid` / `footer_msgid: str | None` — SolveIt IDs of the `↳` and `↰` bookends bounding the frame.
    - `assign_target: str | None` — parent variable name to bind on `%return` (e.g. `probs` in `probs = $ml.softmax(...)`).
    - `messages: list[dict[str, Any]]` — the frame's cells as SolveIt messages, saved by `%return` (seeded from the notebook on `$!`, then appended as cells run).
    - `return_value: Any` — the value `%return` hands back, set before `before_return` (a callback may replace it).
    - `extra: dict[str, Any]` — per-frame notes passed between `Runtime`, `Bridge` and the callbacks. Any other key is private to the callback that writes it.

    ### Shared `extra` keys
    - `debug: tuple[BaseException, str]` — the failure this frame was opened for, and the text of the line that raised it. Set by `DebugUnfoldCB` before the frame opens; read by `HITLGateCB`, `LinearFreshnessCB` and `TypeCheckCB`.
    - `error: str` — that failure in words. Set by `DebugUnfoldCB`; `Runtime` puts it in the message that halts the calling cell.
    - `focus: int` — index in `messages` of the failing cell. Set by `DebugUnfoldCB`; `Bridge.open` puts the cursor there, and `LinearFreshnessCB` counts the cells above it as run.
    - `flags: set[str]` — the flags on `%return` (`force`, `rerun`, `stub`). Set by `Runtime` before `before_return`, for any callback to read.
    - `caller_output: list[dict]` — outputs for the calling cell, as Jupyter output dicts. Set by a callback in `after_return`; `Bridge.close` shows them instead of the returned value.
    - `handed_off: bool` — this `%return` opened another frame under the same calling cell. Set by `DebugUnfoldCB`; `Bridge.close` then only folds this frame away.
    - `notes: tuple[str | None, str | None]` — SolveIt IDs of the note showing Cell 0's text and of a saved note right after it. Set by `Bridge.open` for a notebook with a signature, so that `Bridge.collect` can tell them apart.

    ### Output
    - `type[Frame]` — the `Frame` dataclass.
    """
    call_name: str
    nb_path: Path
    sig: str = ""
    inputs: dict[str, Any] = field(default_factory=dict)
    caller_msgid: str | None = None
    header_msgid: str | None = None
    footer_msgid: str | None = None
    assign_target: str | None = None
    messages: list[dict[str, Any]] = field(default_factory=list)
    return_value: Any = None
    extra: dict[str, Any] = field(default_factory=dict)

__all__ = ['Frame']
