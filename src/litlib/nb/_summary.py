# Auto-exported by litlib from litlib.nb._summary — do not edit by hand

from __future__ import annotations

import re

def _summary(doc: str) -> str:
    """The first sentence of a notebook's Cell 0 text, on one line, or `''` when it doesn't open with prose (a heading, a list). A dot inside backticks (`ml.softmax`) or after "e.g." doesn't end the sentence, and neither does one followed by a lower-case word."""
    lines = []
    for line in doc.strip().splitlines():
        if not line.strip() or re.match(r'\s*(#+ |> |\||```|[-*+] |\d+[.)] )', line):
            break
        lines.append(line.strip())
    text = ' '.join(lines)
    plain = re.sub(r'(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)', lambda m: '`' * len(m[0]), text)  # same length, so positions carry over
    ends = [m.end() for m in re.finditer(r"""[.!?][)"'*_]*(?=\s+[^a-z\s])""", plain) if not re.search(r'\b(e\.g|i\.e|cf|vs)\.\Z', plain[:m.end()], re.IGNORECASE)]
    summary = text[:ends[0]] if ends else text
    return summary

__all__ = ['_summary']
