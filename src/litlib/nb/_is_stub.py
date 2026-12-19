# Auto-exported by litlib from litlib.nb._is_stub — do not edit by hand

from __future__ import annotations

def _is_stub(messages: list[dict]) -> bool:
    """Whether a notebook is still a stub: the `%return` that counts, the last one outside skipped cells, as in the exporter, is marked `--stub`."""
    flags: tuple[str, ...] = ()
    for m in messages:
        if m['msg_type'] == 'code' and not m.get('skipped'):
            for _, d in _scan_lines(m['content']):
                if d is not None and d.kind == 'return':
                    flags = d.flags
    return 'stub' in flags

# Imported last, so that notebooks can call each other in any direction
from ..syntax._scan_lines import _scan_lines  # noqa: E402

__all__ = ['_is_stub']
