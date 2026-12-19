# Auto-exported by litlib from litlib._doc_page — do not edit by hand

from __future__ import annotations

import json
import re

def _doc_page(source: str, title: str, body: str, description: str = '', order: int | None = None) -> str:
    """
    One page of the docs: front matter, then `body`. A first line that names `source` marks it as written by litlib, which is how a later run tells it from a page you wrote.

    `fastship` shows some HTML that GitHub understands, such as `<details>` and `<picture>`, as plain text. So a block of HTML with one of those in it, which lasts until the next blank line as on GitHub, is marked as `{=html}`. Markdown between `<details>` and `</details>` stays Markdown.
    """
    lines, fence, block = [], '', []
    for line in [*body.strip().splitlines(), '']:
        if line.strip() and (block or not fence and re.match(r'\s*</?(p|div|center|table|details|summary|picture|source|img|a|h[1-6])\b', line)):
            block.append(line)
            continue
        if re.search(r'</?(details|summary|picture|source)\b', '\n'.join(block)):
            block = ['```{=html}', *block, '```']
        lines += block
        block = []
        edge = re.match(r'\s*(`{3,}|~{3,})', line)
        if edge and not fence:
            fence = edge[1]
        elif fence and line.strip().startswith(fence) and not line.strip().strip(fence[0]):
            fence = ''
        lines.append(line)
    head = ['---', f"# Written by litlib from {source}; edit that instead", f"title: {json.dumps(title, ensure_ascii=False)}"]
    if description:
        head.append(f"description: {json.dumps(description.replace('`', ''), ensure_ascii=False)}")
    if order is not None:
        head.append(f"order: {order}")
    page = '\n'.join([*head, '---', '', *lines]).rstrip() + '\n'
    return page

__all__ = ['_doc_page']
