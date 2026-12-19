# Auto-exported by litlib from litlib.core._Markdown — do not edit by hand

from __future__ import annotations

class _Markdown(str):
    """A plain `str` that a notebook displays as rendered Markdown. It prints as its text in a console too, rather than as one long quoted line."""
    def _repr_markdown_(self) -> str:
        return str(self)

    def __repr__(self) -> str:
        return str(self)

__all__ = ['_Markdown']
