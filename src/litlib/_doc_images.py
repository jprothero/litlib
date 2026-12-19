# Auto-exported by litlib from litlib._doc_images — do not edit by hand

from __future__ import annotations

import re
from pathlib import Path

def _doc_images(text: str, folder: Path, root: Path) -> tuple[str, dict[str, Path]]:
    """Find the pictures that Markdown `text`, written in `folder`, shows from the workspace. Returns the text with their paths relative to the workspace, and those paths with the files: `{'assets/demo.gif': ...}`. Copied to the same place in `ship/`, they work on any page at its top. Links to the web are left alone."""
    images = {}
    for ref in dict.fromkeys(re.findall(r'(?:!\[[^\]]*\]\(|\bsrc(?:set)?=")([^)\s"]+)', text)):
        path = (folder / ref).resolve()
        if '://' not in ref and path.is_file() and path.is_relative_to(root):
            rel = path.relative_to(root).as_posix()
            images[rel] = path
            text = re.sub(rf'(?<=[("]){re.escape(ref)}(?=[)\s"])', lambda _, rel=rel: rel, text)
    return text, images

__all__ = ['_doc_images']
