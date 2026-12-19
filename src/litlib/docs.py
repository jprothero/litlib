# Auto-exported by litlib from litlib.docs — do not edit by hand

from __future__ import annotations

import json
import re
from pathlib import Path

def docs(root_dir: Path | str | None = None) -> list[Path]:
    """
    Write the documentation of a workspace as Markdown pages in `ship/`, ready for [fastship](https://ship.fast.ai) to turn into a website.

    Most of it exists already. Cell 0 says what each notebook is for and what goes in and out, and the `$` calls say how they fit together. This puts it in order:

    - **Home** is your `README.md`, with the pictures it shows.
    - **Guides** are the notebooks in `notebooks/<package>/_docs/`, sorted by the number their name starts with: `01_start.ipynb`. Notes become text and code cells become code blocks.
    - **Reference** is an overview of every package, and a page for each public notebook, with links to the ones it calls and is called by. Its other cells are folded away at the bottom.

    Pages it wrote before are updated, or removed when their notebook is gone. A page you wrote yourself is never changed, even in place of one of these, so your own `ship/index.md` takes over as the home page. `ship/ship.toml`, with the site's settings, is created once and then yours.

    It only writes text, and doesn't need `fastship`. The commands to see the site and to build it are printed. Putting it online is yours to do. Running it again changes nothing.

    ### Inputs
    - `root_dir: Path | str | None = None` — workspace root; defaults to the one litlib is running in, or else the nearest folder, from the current directory upward, that contains `notebooks/`.

    ### Output
    - `list[Path]` — the files that were written or removed.
    """
    root = _workspace_root(root_dir)
    nbs, ship = root / 'notebooks', root / 'ship'
    packages, skipped, entries = _workspace_packages(root)
    if not packages:
        raise FileNotFoundError(f"nothing to document: no package in {nbs} has a notebook with a signature")
    pages, groups = {}, {}
    for call_name, entry in sorted(entries.items(), key=lambda item: item[0].rpartition('.')[::2]):
        if entry.found and '.' in call_name and not any(part.startswith('_') for part in call_name.split('.')):
            rel = f"{call_name.replace('.', '/')}.md"
            pages[f"api/{rel}"] = _doc_reference(call_name, entries, root)
            line = f"- [`{entry.title}`]({rel})" + (' **(stub)**' if entry.stub else '') + (f": {entry.summary}" if entry.summary else '')
            groups.setdefault(call_name.rpartition('.')[0], []).append(line)
    overview = '\n\n'.join(f"## `{package}`\n\n" + '\n'.join(lines) for package, lines in groups.items())
    pages['api/index.md'] = _doc_page('notebooks/', 'Reference', overview, 'Every public function and class.', order=900)
    sources = {}
    for package in packages:
        for path in sorted((nbs / package / '_docs').glob('[!._]*.ipynb')):
            if f"{path.stem}.md" in sources:
                raise ValueError(f"two guides are called {path.stem}: {sources[f'{path.stem}.md'][0]} and {path}")
            sources[f"{path.stem}.md"] = (path, _nb_markdown(read_nb(path)))
    readme = root / 'README.md'
    name = packages[0] if len(packages) == 1 else root.name
    home = f"Packages: {', '.join(f'`{package}`' for package in packages)}. Everything in them is in the [reference](api/index.md)."
    sources['index.md'] = (readme, readme.read_text(encoding='utf-8')) if readme.is_file() else (nbs, home)
    images = {}
    for rel, (path, text) in sources.items():
        text, shown = _doc_images(text, path.parent, root)
        images |= shown
        heading = re.match(r'\s*# +(.+)\n?', text)
        fallback = name if rel == 'index.md' else re.sub(r'^\d+[_-]*', '', path.stem).replace('_', ' ').capitalize()
        title = heading[1].strip().replace('`', '') if heading else fallback
        pages[rel] = _doc_page(path.relative_to(root).as_posix(), title, text[heading.end():] if heading else text)
    marker = '---\n# Written by litlib from '
    found = {path.relative_to(ship).as_posix(): path.read_text(encoding='utf-8') for path in ship.rglob('*.md') if '_docs' not in path.relative_to(ship).parts}
    kept = sorted(rel for rel in pages if rel in found and not found[rel].startswith(marker))
    changed = []
    for rel, text in pages.items():
        if rel not in kept and found.get(rel) != text:
            (ship / rel).parent.mkdir(parents=True, exist_ok=True)
            (ship / rel).write_text(text, encoding='utf-8', newline='\n')
            changed.append(ship / rel)
    for rel, path in images.items():
        if not (ship / rel).is_file() or (ship / rel).read_bytes() != path.read_bytes():
            (ship / rel).parent.mkdir(parents=True, exist_ok=True)
            (ship / rel).write_bytes(path.read_bytes())
            changed.append(ship / rel)
    for rel, text in found.items():
        if rel not in pages and text.startswith(marker):
            (ship / rel).unlink()
            changed.append(ship / rel)
            for folder in (ship / rel).parents:
                if folder == ship or any(folder.iterdir()):
                    break
                folder.rmdir()
    if not (ship / 'ship.toml').exists():
        (ship / 'ship.toml').write_text(f'title = {json.dumps(name, ensure_ascii=False)}\nship-path = "."\n', encoding='utf-8', newline='\n')
        changed.append(ship / 'ship.toml')
    lines = [f"ship/: {len(pages)} pages, {f'{len(changed)} files changed' if changed else 'up to date'}"]
    if kept:
        lines.append(f"Left as you wrote them: {', '.join(kept)}")
    if skipped:
        lines.append(f"Skipped, without a notebook that has a signature: {', '.join(skipped)}")
    if broken := [f"{call_name} ({entry.problem})" for call_name, entry in sorted(entries.items()) if entry.problem]:
        lines.append(f"Can't be exported as they are: {', '.join(broken)}")
    steps = ['pip install fastship', 'ship-preview ship  # see it in your browser', 'ship-docs ship  # build the website in ship/_docs']
    print('\n'.join([*lines, '', f"Next, in {root}:", *(f"    {step}" for step in steps)]))
    return changed

# Imported last, so that notebooks can call each other in any direction
from ._doc_images import _doc_images  # noqa: E402
from ._doc_page import _doc_page  # noqa: E402
from ._doc_reference import _doc_reference  # noqa: E402
from .core._workspace_root import _workspace_root  # noqa: E402
from .nb._nb_markdown import _nb_markdown  # noqa: E402
from .nb._workspace_packages import _workspace_packages  # noqa: E402
from .nb.read_nb import read_nb  # noqa: E402

__all__ = ['docs']
