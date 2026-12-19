# Auto-exported by litlib from litlib.nb._clean_cell — do not edit by hand

from __future__ import annotations

def _clean_cell(msg: dict, cid: str) -> dict | None:
    """Convert one SolveIt message into a git-clean nbformat cell dict, or `None` if the message is empty."""
    msg_type = msg.get('msg_type') or 'code'
    content = msg.get('content') or ''
    output = msg.get('output') or ''
    flags = ('exported', 'skipped', 'i_collapsed', 'o_collapsed', 'heading_collapsed', 'pinned')
    si = {k: 1 for k in flags if msg.get(k)}
    if msg_type not in ('code', 'note'):
        si['msg_type'] = msg_type
    if msg_type != 'code' and output:
        si['output'] = output
    source = content.splitlines(keepends=True)
    meta = {'solveit': si} if si else {}
    if not content.strip() and (msg_type == 'code' or not output.strip()):
        cell = None
    elif msg_type == 'code':
        cell = {'cell_type': 'code', 'execution_count': None, 'id': cid, 'metadata': meta, 'outputs': [], 'source': source}
    else:
        cell = {'cell_type': 'markdown', 'id': cid, 'metadata': meta, 'source': source}
    return cell

__all__ = ['_clean_cell']
