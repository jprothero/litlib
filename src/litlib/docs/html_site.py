# Auto-exported by litlib from notebooks/litlib/docs/html_site.ipynb — do not edit by hand

"""Emit plug-and-play `fastship` (`ship.fast.ai`) Markdown docs + `ship.toml` + `llms.txt` (`build_docs`) and SolveIt Markdown preview (`preview_docs`)."""

from __future__ import annotations

from ..resolver.codec import notebook_to_messages, read_notebook
from ..resolver.paths import notebooks_root
from .spec import DocEntry, _first_lead, _rel_md_href, _yaml_quote, collect_namespace_docs, sync_spec_file

import html
import os
import re
import shutil
import tomllib
from collections.abc import Callable
from dataclasses import replace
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


def _plain_desc(text: str) -> str:
    """Convert a Markdown summary line into clean plain text for YAML `description:` frontmatter."""
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    s = re.sub(r"[`*_~]+", "", s).strip()
    return s[:180]


def _split_heading_and_body(
    notes: list[str],
    fallback_title: str,
    *,
    strip_lead: bool = False,
) -> tuple[str, str, list[str]]:
    """Extract a leading `# H1` into frontmatter `title`, strip it from body (avoiding double H1), and find a lead subtitle."""
    if not notes:
        return fallback_title, "", []
    cleaned = list(notes)
    title = fallback_title
    first_lines = cleaned[0].splitlines()
    for idx, ln in enumerate(first_lines):
        s = ln.strip()
        if not s:
            continue
        if s.startswith("# ") and not s.startswith("##"):
            title = _plain_desc(s[2:].strip()) or fallback_title
            rest = "\n".join(first_lines[idx + 1 :]).lstrip("\n")
            if rest.strip():
                cleaned[0] = rest
            else:
                cleaned = cleaned[1:]
        break

    desc = ""
    lead_pos: tuple[int, int] | None = None
    for n_idx, note in enumerate(cleaned):
        for l_idx, ln in enumerate(note.splitlines()):
            s = ln.strip()
            if not s or s.startswith(("#", "```", "![", "<", "---", "|")):
                continue
            desc = _plain_desc(s.lstrip("> -*").strip())
            if desc:
                lead_pos = (n_idx, l_idx)
                break
        if desc:
            break
    if strip_lead and lead_pos is not None and lead_pos[0] == 0:
        # Only strip when the lead is a standalone opening paragraph right under the title
        lines0 = cleaned[0].splitlines()
        li = lead_pos[1]
        before_blank = all(not x.strip() for x in lines0[:li])
        after_blank = (li + 1 >= len(lines0)) or not lines0[li + 1].strip()
        if before_blank and after_blank:
            rest0 = "\n".join(lines0[li + 1 :]).lstrip("\n")
            if rest0.strip():
                cleaned[0] = rest0
            else:
                cleaned = cleaned[1:]
    return title, desc, cleaned


def _collect_guide_pages(root: Path, clean_ns: str, notebooks_dir: str) -> list[dict[str, Any]]:
    """Collect optional curated guide notebooks from `notebooks/<ns>/_docs/*.ipynb`."""
    nb_root = notebooks_root(root, notebooks_dir)
    guides_dir = nb_root.joinpath(*clean_ns.split("."), "_docs") if clean_ns else (nb_root / "_docs")
    if not guides_dir.is_dir():
        return []

    pages: list[dict[str, Any]] = []
    nb_files = sorted(
        (p for p in guides_dir.glob("*.ipynb") if not p.name.startswith((".", "_"))),
        key=lambda p: (p.name.lower(), p.name),
    )
    for idx, nb_path in enumerate(nb_files, 1):
        stem = nb_path.stem
        m_ord = re.match(r"^(\d+)[_-](.+)$", stem)
        if m_ord:
            order = int(m_ord.group(1))
            slug = m_ord.group(2)
        else:
            order = idx * 10
            slug = stem

        msgs = notebook_to_messages(read_notebook(nb_path))
        note_chunks: list[str] = []
        body_blocks: list[tuple[str, str]] = []
        for m in msgs:
            if m.get("skipped") or m.get("msg_type") == "prompt":
                continue
            txt = str(m.get("content") or "").strip()
            if not txt:
                continue
            mtype = m.get("msg_type", "code")
            if mtype == "note":
                note_chunks.append(txt)
                body_blocks.append(("note", txt))
            elif mtype == "code":
                body_blocks.append(("code", txt))

        fallback_title = slug.replace("_", " ").replace("-", " ").title()
        page_title, desc, _ = _split_heading_and_body(note_chunks[:1], fallback_title)
        if not desc:
            _, desc, _ = _split_heading_and_body(note_chunks, fallback_title)

        # Strip the leading `# H1` from the first note block in `body_blocks` so fastship doesn't render a double H1
        rendered_parts: list[str] = []
        stripped_h1 = False
        for kind, txt in body_blocks:
            if kind == "note":
                if not stripped_h1:
                    _, _, one_clean = _split_heading_and_body([txt], fallback_title, strip_lead=True)
                    stripped_h1 = True
                    if one_clean:
                        rendered_parts.append(one_clean[0])
                else:
                    rendered_parts.append(txt)
            else:
                rendered_parts.append(f"```python\n{txt}\n```")

        fm = [
            "---",
            f"title: {_yaml_quote(page_title)}",
            f"description: {_yaml_quote(desc or page_title)}",
            f"order: {order}",
            "---",
            "",
        ]
        md = "\n\n".join(rendered_parts).rstrip()
        pages.append(
            {
                "slug": slug,
                "rel_md": f"{slug}.md",
                "href_html": f"{slug}.html",
                "title": page_title,
                "description": desc,
                "order": order,
                "markdown": "\n".join(fm) + (md + "\n" if md else ""),
            }
        )
    return sorted(pages, key=lambda g: (g["order"], g["slug"]))


def _detect_site_branding(root: Path, out: Path) -> dict[str, str]:
    """Detect project logo/favicon under `assets/` and GitHub repo URL from `pyproject.toml`."""
    branding: dict[str, str] = {}
    assets_src = root / "assets"
    if assets_src.is_dir():
        assets_dst = out / "assets"
        assets_dst.mkdir(parents=True, exist_ok=True)
        for item in assets_src.iterdir():
            if item.is_file() and not item.name.startswith("."):
                shutil.copy2(item, assets_dst / item.name)
        for cand in ("icon-dark.svg", "icon-dark.png", "icon.png", "logo-mark.svg", "logo.svg", "logo.png"):
            if (assets_dst / cand).is_file():
                branding["logo"] = f"assets/{cand}"
                break
        for cand in ("favicon.svg", "favicon.png", "icon.png", "logo-mark.svg", "logo.svg", "logo.png"):
            if (assets_dst / cand).is_file():
                branding["favicon"] = f"assets/{cand}"
                break
        for light_name, dark_name in (("logo-light.svg", "logo-dark.svg"), ("logo-light.png", "logo-dark.png")):
            if (assets_dst / light_name).is_file() and (assets_dst / dark_name).is_file():
                branding["wordmark_light"] = f"assets/{light_name}"
                branding["wordmark_dark"] = f"assets/{dark_name}"
                break
        if "wordmark_light" not in branding:
            for cand in ("wordmark.svg", "wordmark.png"):
                if (assets_dst / cand).is_file():
                    branding["wordmark_light"] = f"assets/{cand}"
                    branding["wordmark_dark"] = f"assets/{cand}"
                    break

    pyproj = root / "pyproject.toml"
    if pyproj.is_file():
        try:
            data = tomllib.loads(pyproj.read_text(encoding="utf-8"))
            urls = (data.get("project") or {}).get("urls") or {}
            for key in ("Repository", "repository", "Source", "source", "Homepage", "homepage"):
                val = urls.get(key)
                if isinstance(val, str) and "github.com" in val:
                    branding["repo_url"] = val.strip()
                    break
        except Exception:
            pass
    return branding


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
        f"description: {_yaml_quote(_plain_desc(e.summary) if e.summary else f'${e.call_name}{e.signature}')}",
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


def _render_reference_tables(
    entries: list[DocEntry],
    *,
    base_rel_md: str = "index.md",
    href_fn: Callable[[DocEntry], str | None] | None = None,
) -> list[str]:
    """Render grouped subpackage reference tables relative to `base_rel_md`."""
    base_dir = base_rel_md.rsplit("/", 1)[0] + "/" if "/" in base_rel_md else ""
    groups: dict[str, list[DocEntry]] = {}
    for e in entries:
        local_rel = e.rel_md[len(base_dir) :] if base_dir and e.rel_md.startswith(base_dir) else e.rel_md
        grp = local_rel.split("/", 1)[0] if "/" in local_rel else ""
        groups.setdefault(grp, []).append(e)

    body: list[str] = []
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
                href = _rel_md_href(base_rel_md, e.rel_md)
                label_cell = f"[`${e.call_name}{e.signature}`]({href})"
            body.append(f"| {label_cell} | {e.kind} | {summ} |")
        body.append("")
    return body


_HOME_HERO_CSS = (
    ".title-block { display: none; }\n"
    ".litlib-hero { margin: 0 0 1.75rem; }\n"
    ".litlib-hero img { height: 84px; width: auto; max-width: 100%; display: block; margin: 0 0 0.65rem; }\n"
    ".litlib-hero img.logo-dark { display: none; }\n"
    "@media (prefers-color-scheme: dark) {\n"
    "  .litlib-hero img.logo-light { display: none; }\n"
    "  .litlib-hero img.logo-dark { display: block; }\n"
    "}\n"
    ".litlib-hero .description { margin: 0; font-size: 1.2rem; opacity: 0.7; font-weight: 300; line-height: 1.5; }\n"
)


def _render_fastship_index_md(
    clean_ns: str,
    entries: list[DocEntry],
    index_notes: list[str],
    *,
    title: str = "",
    notebooks_dir: str = "notebooks",
    href_fn: Callable[[DocEntry], str | None] | None = None,
    include_reference: bool = True,
    branding: dict[str, str] | None = None,
    strip_lead: bool = False,
) -> str:
    """Render `index.md` for the root of a `fastship` docs tree (stripping any duplicate `# H1` into frontmatter)."""
    label = title or clean_ns or notebooks_dir
    page_title, lead, cleaned_notes = _split_heading_and_body(index_notes, label, strip_lead=strip_lead)
    if not lead:
        lead = _first_lead(index_notes) or f"Documentation for `{label}`."
    b = branding or {}
    has_wordmark = bool(b.get("wordmark_light"))
    fm = [
        "---",
        f"title: {_yaml_quote(page_title)}",
        f"pagetitle: {_yaml_quote(f'{page_title} – {lead}' if lead else page_title)}",
        f"description: {_yaml_quote(lead)}",
    ]
    if has_wordmark:
        fm.append('css: "home.css"')
    fm.extend(["---", ""])
    body: list[str] = []
    if has_wordmark:
        wl = html.escape(b["wordmark_light"], quote=True)
        wd = html.escape(b.get("wordmark_dark") or b["wordmark_light"], quote=True)
        alt = html.escape(page_title, quote=True)
        desc_html = html.escape(lead)
        if wd != wl:
            img_block = (
                f'<img class="logo-light" src="{wl}" alt="{alt}">\n'
                f'<img class="logo-dark" src="{wd}" alt="{alt}">'
            )
        else:
            img_block = f'<img src="{wl}" alt="{alt}">'
        body.append(
            f'<div class="litlib-hero">\n{img_block}\n<p class="description">{desc_html}</p>\n</div>'
        )
        body.append("")
    if cleaned_notes:
        body.extend(cleaned_notes)
        body.append("")
    else:
        src_label = f"{notebooks_dir}/{clean_ns.replace('.', '/')}/" if clean_ns else f"{notebooks_dir}/"
        body.append(f"Generated from `{src_label}` by `litlib docs`.")
        body.append("")

    if include_reference:
        body.append("## Reference")
        body.append("")
        body.extend(_render_reference_tables(entries, base_rel_md="index.md", href_fn=href_fn))
    return "\n".join(fm + body).rstrip() + "\n"


def _render_api_index_md(title: str, entries: list[DocEntry]) -> str:
    """Render `api/index.md` grouping every subpackage under a clean top-level API section."""
    fm = [
        "---",
        'title: "API Reference"',
        f"description: {_yaml_quote(f'Complete module & sub-notebook reference for {title}.')}",
        "order: 90",
        "---",
        "",
    ]
    body = _render_reference_tables(entries, base_rel_md="api/index.md")
    return "\n".join(fm + body).rstrip() + "\n"


def _render_subpkg_index_md(subpkg: str, items: list[DocEntry], *, base_prefix: str = "") -> str:
    idx_rel = f"{base_prefix}{subpkg}/index.md"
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
        href = _rel_md_href(idx_rel, e.rel_md)
        summ = (e.summary or "*(no description)*").replace("|", "\\|")
        fm.append(f"| [`${e.call_name}{e.signature}`]({href}) | {e.kind} | {summ} |")
    return "\n".join(fm).rstrip() + "\n"


def _render_llms_txt(
    clean_ns: str,
    entries: list[DocEntry],
    index_notes: list[str],
    *,
    guides: list[dict[str, Any]] | None = None,
) -> str:
    """Render an `llmstxt.org` / `fastship`-standard `llms.txt` index."""
    _, lead, _ = _split_heading_and_body(index_notes, clean_ns)
    lead = lead or _first_lead(index_notes) or f"Composable litlib notebook library `{clean_ns}`."
    lines = [f"# {clean_ns}", "", f"> {lead}", ""]
    if guides:
        lines.append("## Guides")
        lines.append("")
        for g in guides:
            desc = f": {g['description']}" if g["description"] else ""
            lines.append(f"- [{g['title']}]({g['rel_md']}){desc}")
        lines.append("")
    groups: dict[str, list[DocEntry]] = {}
    for e in entries:
        parts = e.rel_md.split("/")
        grp = parts[1] if (len(parts) >= 3 and parts[0] == "api") else (parts[0] if len(parts) >= 2 else "Overview")
        groups.setdefault(grp, []).append(e)
    for grp, items in groups.items():
        lines.append(f"## {grp}")
        lines.append("")
        for e in items:
            summ = f": {e.summary}" if e.summary else ""
            lines.append(f"- [`${e.call_name}{e.signature}`]({e.rel_md}){summ}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _render_ship_toml(
    clean_ns: str,
    index_notes: list[str],
    *,
    guides: list[dict[str, Any]] | None = None,
    branding: dict[str, str] | None = None,
) -> str:
    _, lead, _ = _split_heading_and_body(index_notes, clean_ns)
    lead = lead or _first_lead(index_notes) or f"Documentation for {clean_ns}"
    lines = [
        f'title = "{clean_ns}"',
        f"description = {_yaml_quote(lead)}",
        'ship-path = "."',
        'output = "_docs"',
        "toc = true",
        "toc-depth = 3",
        "sidebar = true",
    ]
    b = branding or {}
    if b.get("logo"):
        lines.append(f'logo = "{b["logo"]}"')
    if b.get("favicon"):
        lines.append(f'favicon = "{b["favicon"]}"')
    if guides:
        lines.append("nav-links = [")
        for g in guides:
            lines.append(f'  {{ text = {_yaml_quote(g["title"])}, href = "{g["href_html"]}" }},')
        lines.append('  { text = "API", href = "api/index.html" },')
        lines.append("]")
    if b.get("repo_url"):
        lines.append("tools = [")
        lines.append(f'  {{ icon = "github", href = "{b["repo_url"]}", label = "GitHub" }},')
        lines.append("]")
    return "\n".join(lines) + "\n"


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
    clean_ns, raw_entries, index_notes = collect_namespace_docs(root, namespace, notebooks_dir=notebooks_dir)
    title = clean_ns or root.name
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    guides = _collect_guide_pages(root, clean_ns, notebooks_dir)
    branding = _detect_site_branding(root, out)
    curated = bool(guides)
    api_prefix = "api/" if curated else ""
    entries = [replace(e, rel_md=f"{api_prefix}{e.rel_md}") for e in raw_entries] if curated else list(raw_entries)
    by_name = {e.call_name: e for e in entries}

    # 1. `ship.toml` (only if not clobbering an existing customized `ship.toml`; auto-heal missing `ship-path`)
    ship_toml = out / "ship.toml"
    if not ship_toml.exists():
        ship_toml.write_text(
            _render_ship_toml(title, index_notes, guides=guides, branding=branding),
            encoding="utf-8",
            newline="\n",
        )
        written.append("ship.toml")
    else:
        existing_toml = ship_toml.read_text(encoding="utf-8")
        if "ship-path" not in existing_toml and "ship_path" not in existing_toml and not (out / "ship").is_dir():
            ship_toml.write_text('ship-path = "."\n' + existing_toml, encoding="utf-8", newline="\n")

    # 2. Root `index.md` (+ optional wordmark `home.css`), curated `_docs/` guides (if present), & `llms.txt`
    if branding.get("wordmark_light"):
        (out / "home.css").write_text(_HOME_HERO_CSS, encoding="utf-8", newline="\n")
        written.append("home.css")
    (out / "index.md").write_text(
        _render_fastship_index_md(
            clean_ns,
            entries,
            index_notes,
            title=title,
            notebooks_dir=notebooks_dir,
            include_reference=not curated,
            branding=branding,
            strip_lead=True,
        ),
        encoding="utf-8",
        newline="\n",
    )
    written.append("index.md")

    for g in guides:
        (out / g["rel_md"]).write_text(g["markdown"], encoding="utf-8", newline="\n")
        written.append(g["rel_md"])

    if curated:
        api_idx = out / "api" / "index.md"
        api_idx.parent.mkdir(parents=True, exist_ok=True)
        api_idx.write_text(_render_api_index_md(title, entries), encoding="utf-8", newline="\n")
        written.append("api/index.md")

    (out / "llms.txt").write_text(
        _render_llms_txt(title, entries, index_notes, guides=guides),
        encoding="utf-8",
        newline="\n",
    )
    written.append("llms.txt")

    # 3. Subpackage folder `index.md` files (so `fastship` builds clean nested sidebar sections)
    subpkgs: dict[str, list[DocEntry]] = {}
    for e in entries:
        local_rel = e.rel_md[len(api_prefix) :] if api_prefix else e.rel_md
        if "/" in local_rel:
            grp = local_rel.split("/", 1)[0]
            subpkgs.setdefault(grp, []).append(e)
    for grp, items in sorted(subpkgs.items()):
        sub_idx = out / f"{api_prefix}{grp}" / "index.md"
        sub_idx.parent.mkdir(parents=True, exist_ok=True)
        sub_idx.write_text(_render_subpkg_index_md(grp, items, base_prefix=api_prefix), encoding="utf-8", newline="\n")
        written.append(f"{api_prefix}{grp}/index.md")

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

    extra_pages = len(guides) + (1 if curated else 0)
    return {
        "namespace": clean_ns or "*",
        "out_dir": str(out),
        "pages": len(entries) + 1 + len(subpkgs) + extra_pages,
        "guides": [g["rel_md"] for g in guides],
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
        md_body = re.sub(r"^---\n.*?\n---\n+", "", md, count=1, flags=re.DOTALL)
        return DocsPreview(f"# `${target.call_name}`\n\n{md_body}", title=f"${target.call_name}")

    title = clean_ns or root.name
    page_title, _, _ = _split_heading_and_body(index_notes, title)
    ns_arg = f"{clean_ns!r}, " if clean_ns else ""
    md = _render_fastship_index_md(
        clean_ns,
        entries,
        index_notes,
        title=title,
        notebooks_dir=notebooks_dir,
        href_fn=href_fn,
    )
    md_body = f"# {page_title}\n\n" + re.sub(r"^---\n.*?\n---\n+", "", md, count=1, flags=re.DOTALL)
    md_body += (
        "\n---\n"
        f"*Tip: Inspect one helper with `$_litlib.docs({ns_arg}item='...')`, "
        f"or build full `ship.fast.ai`-style HTML docs with `$_litlib.docs({ns_arg}out_dir='./ship', build=True)` "
        "(`pip install 'litlib[docs]' && cd ship && ship-preview`).*\n"
    )
    return DocsPreview(md_body, title=f"${clean_ns}" if clean_ns else f"{title} ($*)")

__all__ = ['build_docs', 'DocsPreview', 'preview_docs']
