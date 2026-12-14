# Auto-exported by litlib from notebooks/litlib/docs/html_site.ipynb — do not edit by hand

"""Emit plug-and-play `fastship` (`ship.fast.ai`) Markdown docs + `ship.toml` + `llms.txt` (`build_docs`) and SolveIt Markdown preview (`preview_docs`)."""

from __future__ import annotations

from .spec import DocEntry, _first_lead, _rel_md_href, _yaml_quote, collect_namespace_docs, sync_spec_file

import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

def _solveit_dialog_href(root: Path, rel_path: str) -> str | None:
    """When running inside SolveIt (`JUPYGATE_ROOT`), return a clickable `/dialog_?name=...` URL for `rel_path`."""
    env_root = os.environ.get("JUPYGATE_ROOT")
    if not env_root:
        return None
    try:
        gw_rel = (root / rel_path).resolve().relative_to(Path(env_root).resolve()).as_posix()
    except ValueError:
        return None
    return f"/dialog_?name={quote(gw_rel, safe='')}"

def _render_fastship_entry_md(
    e: DocEntry,
    by_name: dict[str, DocEntry],
    *,
    order: int = 1,
    href_fn: Callable[[DocEntry], str | None] | None = None,
) -> str:
    """Render one sub-notebook as a `fastship`-ready Markdown page with YAML frontmatter & relative cross-links."""
    leaf = e.call_name.rsplit(".", 1)[-1]
    fm = [
        "---",
        f"title: {_yaml_quote(leaf)}",
        f"description: {_yaml_quote(e.summary or f'${e.call_name}{e.signature}')}",
        f"order: {order}",
        "---",
        "",
    ]
    body: list[str] = [
        f"```python\n${e.call_name}{e.signature}\n```",
        "",
    ]
    if e.notes:
        body.extend(e.notes)
        body.append("")
    if e.class_methods:
        body.append("## Methods")
        body.append("")
        for m in e.class_methods:
            body.append(f"- `{m}`")
        body.append("")
    def _link_for(c: str) -> str:
        if c not in by_name:
            return f"`${c}`"
        if href_fn is not None:
            url = href_fn(by_name[c])
            return f"[`${c}`]({url})" if url else f"`${c}`"
        return f"[`${c}`]({_rel_md_href(e.rel_md, by_name[c].rel_md)})"
    if e.callees:
        links = [_link_for(c) for c in e.callees]
        body.append(f"**Calls:** {', '.join(links)}")
        body.append("")
    if e.callers:
        links = [_link_for(c) for c in e.callers if c in by_name]
        if links:
            body.append(f"**Called by:** {', '.join(links)}")
            body.append("")
    if e.exported_code:
        body.append("## Implementation")
        body.append("")
        for blk in e.exported_code:
            body.append(f"```python\n{blk}\n```")
            body.append("")
    if e.example_code:
        body.append("## Examples & Checks")
        body.append("")
        for blk in e.example_code:
            body.append(f"```python\n{blk}\n```")
            body.append("")
    body.append(f"*Source: `{e.rel_path}`*")
    return "\n".join(fm + body).rstrip() + "\n"

def _render_fastship_index_md(
    clean_ns: str,
    entries: list[DocEntry],
    index_notes: list[str],
    *,
    title: str = "",
    notebooks_dir: str = "notebooks",
    href_fn: Callable[[DocEntry], str | None] | None = None,
) -> str:
    """Render `index.md` for the root of a `fastship` docs tree."""
    label = title or clean_ns or notebooks_dir
    lead = _first_lead(index_notes) or f"Documentation for `{label}`."
    fm = [
        "---",
        f"title: {_yaml_quote(label)}",
        f"description: {_yaml_quote(lead)}",
        "---",
        "",
    ]
    body: list[str] = []
    if index_notes:
        body.extend(index_notes)
        body.append("")
    else:
        src_label = f"{notebooks_dir}/{clean_ns.replace('.', '/')}/" if clean_ns else f"{notebooks_dir}/"
        body.append(f"# `{label}`")
        body.append("")
        body.append(f"Generated from `{src_label}` by `litlib docs`.")
        body.append("")

    # Group cleanly by first subpackage folder (or top-level)
    groups: dict[str, list[DocEntry]] = {}
    for e in entries:
        grp = e.rel_md.split("/", 1)[0] if "/" in e.rel_md else ""
        groups.setdefault(grp, []).append(e)

    body.append("## Reference")
    body.append("")
    for grp, items in groups.items():
        if grp:
            body.append(f"### `{grp}`" if href_fn is not None else f"### [`{grp}`]({grp}/index.md)")
            body.append("")
        body.append("| Callable | Kind | Summary |")
        body.append("|---|---|---|")
        for e in items:
            summ = (e.summary or "*(no description)*").replace("|", "\\|")
            if href_fn is not None:
                url = href_fn(e)
                label_cell = f"[`${e.call_name}{e.signature}`]({url})" if url else f"`${e.call_name}{e.signature}`"
            else:
                label_cell = f"[`${e.call_name}{e.signature}`]({e.rel_md})"
            body.append(f"| {label_cell} | {e.kind} | {summ} |")
        body.append("")
    return "\n".join(fm + body).rstrip() + "\n"

def _render_subpkg_index_md(subpkg: str, items: list[DocEntry]) -> str:
    fm = [
        "---",
        f"title: {_yaml_quote(subpkg)}",
        f"description: {_yaml_quote(f'{subpkg} subpackage reference')}",
        "---",
        "",
        "| Callable | Kind | Summary |",
        "|---|---|---|",
    ]
    for e in items:
        href = _rel_md_href(f"{subpkg}/index.md", e.rel_md)
        summ = (e.summary or "*(no description)*").replace("|", "\\|")
        fm.append(f"| [`${e.call_name}{e.signature}`]({href}) | {e.kind} | {summ} |")
    return "\n".join(fm).rstrip() + "\n"

def _render_llms_txt(clean_ns: str, entries: list[DocEntry], index_notes: list[str]) -> str:
    """Render an `llmstxt.org` / `fastship`-standard `llms.txt` index."""
    lead = _first_lead(index_notes) or f"Composable litlib notebook library `{clean_ns}`."
    lines = [f"# {clean_ns}", "", f"> {lead}", ""]
    groups: dict[str, list[DocEntry]] = {}
    for e in entries:
        grp = e.rel_md.split("/", 1)[0] if "/" in e.rel_md else "Overview"
        groups.setdefault(grp, []).append(e)
    for grp, items in groups.items():
        lines.append(f"## {grp}")
        lines.append("")
        for e in items:
            summ = f": {e.summary}" if e.summary else ""
            lines.append(f"- [`${e.call_name}{e.signature}`]({e.rel_md}){summ}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"

def _render_ship_toml(clean_ns: str, index_notes: list[str]) -> str:
    lead = _first_lead(index_notes) or f"Documentation for {clean_ns}"
    return (
        f'title = "{clean_ns}"\n'
        f'description = {_yaml_quote(lead)}\n'
        'ship-path = "."\n'
        'output = "_docs"\n'
        "toc = true\n"
        "toc-depth = 3\n"
        "sidebar = true\n"
    )

def build_docs(
    root_dir: Path | str,
    namespace: str = "*",
    out_dir: Path | str = "ship",
    *,
    notebooks_dir: str = "notebooks",
    spec_out: Path | str | None = None,
    check_spec: bool = False,
    build_site: bool = False,
    site_out: Path | str | None = None,
) -> dict[str, Any]:
    """Generate a plug-and-play `fastship` (`ship.fast.ai`) Markdown docs tree (+ optional `fastship` HTML build & spec sync)."""
    root = Path(root_dir).resolve()
    clean_ns, entries, index_notes = collect_namespace_docs(root, namespace, notebooks_dir=notebooks_dir)
    title = clean_ns or root.name
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    by_name = {e.call_name: e for e in entries}
    written: list[str] = []

    # 1. `ship.toml` (only if not clobbering an existing customized `ship.toml`; auto-heal missing `ship-path`)
    ship_toml = out / "ship.toml"
    if not ship_toml.exists():
        ship_toml.write_text(_render_ship_toml(title, index_notes), encoding="utf-8", newline="\n")
        written.append("ship.toml")
    else:
        existing_toml = ship_toml.read_text(encoding="utf-8")
        if "ship-path" not in existing_toml and "ship_path" not in existing_toml and not (out / "ship").is_dir():
            ship_toml.write_text('ship-path = "."\n' + existing_toml, encoding="utf-8", newline="\n")

    # 2. Root `index.md` & `llms.txt`
    (out / "index.md").write_text(
        _render_fastship_index_md(clean_ns, entries, index_notes, title=title, notebooks_dir=notebooks_dir),
        encoding="utf-8",
        newline="\n",
    )
    written.append("index.md")
    (out / "llms.txt").write_text(_render_llms_txt(title, entries, index_notes), encoding="utf-8", newline="\n")
    written.append("llms.txt")

    # 3. Subpackage folder `index.md` files (so `fastship` builds clean nested sidebar sections)
    subpkgs: dict[str, list[DocEntry]] = {}
    for e in entries:
        if "/" in e.rel_md:
            grp = e.rel_md.split("/", 1)[0]
            subpkgs.setdefault(grp, []).append(e)
    for grp, items in sorted(subpkgs.items()):
        sub_idx = out / grp / "index.md"
        sub_idx.parent.mkdir(parents=True, exist_ok=True)
        sub_idx.write_text(_render_subpkg_index_md(grp, items), encoding="utf-8", newline="\n")
        written.append(f"{grp}/index.md")

    # 4. Individual Markdown pages with YAML frontmatter + relative cross-links
    for idx_i, e in enumerate(entries, 1):
        md_path = out / e.rel_md
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(_render_fastship_entry_md(e, by_name, order=idx_i), encoding="utf-8", newline="\n")
        written.append(e.rel_md)

    # 5. Optional auto-synced agent spec file (`LITLIB_SPEC.md`)
    spec_res: dict[str, Any] | None = None
    if spec_out is not None:
        spec_res = sync_spec_file(root, clean_ns or "*", spec_out, notebooks_dir=notebooks_dir, check=check_spec)

    # 6. Optional plug-and-play `fastship` static HTML site build (when `fastship` is installed)
    fastship_site_dir: str | None = None
    fastship_missing = False
    if build_site:
        try:
            from fastship.site import Site  # type: ignore[import-not-found]
        except ImportError:
            fastship_missing = True
        else:
            target_html = Path(site_out).resolve() if site_out else (out / "_docs")
            Site.from_dir(out, py_docs=False).build(out=target_html)
            fastship_site_dir = str(target_html)

    return {
        "namespace": clean_ns or "*",
        "out_dir": str(out),
        "pages": len(entries) + 1 + len(subpkgs),
        "written": written,
        "spec": spec_res,
        "fastship_site_dir": fastship_site_dir,
        "fastship_missing": fastship_missing,
    }

class DocsPreview:
    """Clean native-Markdown documentation view for SolveIt cells (mirrors `fastship` `llms.txt` / page output)."""

    def __init__(self, markdown_text: str, *, title: str = "") -> None:
        self.markdown = markdown_text
        self.title = title

    def _repr_markdown_(self) -> str:
        return self.markdown

    def __str__(self) -> str:
        return self.markdown

    def __repr__(self) -> str:
        return f"<DocsPreview {self.title or 'docs'}>"

def preview_docs(
    root_dir: Path | str,
    namespace: str = "*",
    *,
    notebooks_dir: str = "notebooks",
    item: str | None = None,
) -> DocsPreview:
    """Render clean native-Markdown docs for `namespace` (or `*` for all notebooks, or a specific `item`) inside SolveIt."""
    root = Path(root_dir).resolve()
    clean_ns, entries, index_notes = collect_namespace_docs(root, namespace, notebooks_dir=notebooks_dir)
    by_name = {e.call_name: e for e in entries}
    def href_fn(entry: DocEntry) -> str | None:
        return _solveit_dialog_href(root, entry.rel_path)
    if item:
        q = item.strip().lstrip("$!")
        target = by_name.get(q) or (by_name.get(f"{clean_ns}.{q}") if clean_ns else None)
        if target is None:
            scope = f"`${clean_ns}`" if clean_ns else "`*`"
            raise FileNotFoundError(f"Helper `{item}` not found under {scope}.")
        md = _render_fastship_entry_md(target, by_name, href_fn=href_fn)
        # Strip YAML frontmatter for clean SolveIt Markdown cell rendering
        md_body = re.sub(r"^---\n.*?\n---\n+", "", md, count=1, flags=re.DOTALL)
        return DocsPreview(f"# `${target.call_name}`\n\n{md_body}", title=f"${target.call_name}")

    title = clean_ns or root.name
    ns_arg = f"{clean_ns!r}, " if clean_ns else ""
    md = _render_fastship_index_md(clean_ns, entries, index_notes, title=title, notebooks_dir=notebooks_dir, href_fn=href_fn)
    md_body = re.sub(r"^---\n.*?\n---\n+", "", md, count=1, flags=re.DOTALL)
    md_body += (
        "\n---\n"
        f"*Tip: Inspect one helper with `$_litlib.docs({ns_arg}item='...')`, "
        f"or build full `ship.fast.ai`-style HTML docs with `$_litlib.docs({ns_arg}out_dir='./ship', build=True)` "
        "(`pip install 'litlib[docs]' && cd ship && ship-preview`).*\n"
    )
    return DocsPreview(md_body, title=f"${clean_ns}" if clean_ns else f"{title} ($*)")

__all__ = ['build_docs', 'DocsPreview', 'preview_docs']
