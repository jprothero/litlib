# Auto-exported by litlib from litlib.nb._nb_markdown — do not edit by hand

from __future__ import annotations

import re

def _nb_markdown(messages: list[dict]) -> str:
    """A notebook's cells as one Markdown text: notes as they are, code in Python blocks. Prompts, skipped cells and empty ones are left out, and so are the `#| export` marks, which mean nothing to a reader."""
    parts = []
    for msg in messages:
        text = msg['content'].strip()
        if msg.get('msg_type') != 'note':
            text = re.sub(r'^#\| export\s*', '', text)
            fence = '`' * max(3, *(len(run) + 1 for run in re.findall(r'`{3,}', text)), 0)
            text = text and f"{fence}python\n{text}\n{fence}"
        if text and not msg.get('skipped') and msg.get('msg_type') != 'prompt':
            parts.append(text)
    return '\n\n'.join(parts)

__all__ = ['_nb_markdown']
