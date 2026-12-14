"""`fastship`-native documentation generator, `llms.txt`, and auto-synced agent specs (`litlib docs`).

Generates a plug-and-play `fastship` (`ship.fast.ai`) Markdown source tree (`ship.toml`, `index.md`,
folder-mirrored `.md` pages with YAML frontmatter & relative cross-links, and `llms.txt`) directly from
`notebooks/<namespace>/`:
- When `fastship` (`pip install fastship`) is installed, `--build` / `--preview` delegates straight to
  `fastship.site.Site` / `ship-preview` to render the full `ship.fast.ai` site (Pagefind search, `mdhtml`
  syntax highlighting, dark/light theme, sidebar, right TOC, `.md` copies, and `llms.txt`).
- Even without `fastship`, all emitted `.md` files and `llms.txt` are clean, browsable Markdown on GitHub,
  and `$_litlib.docs("pkg")` / `$_litlib.docs("pkg.mod")` renders cleanly via SolveIt's native Markdown renderer.
"""

from __future__ import annotations

import ast
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from litlib.resolver import (
    _EXPORT_DIRECTIVE,
    _cell_is_exported,
    _cell_is_prompt,
    _cell_is_skipped,
    _extract_dollar_call_refs,
    call_name_from_path,
    extract_notebook_signature,
    iter_notebooks,
    iter_prefix_notebooks,
    notebook_to_messages,
    notebooks_root,
    read_notebook,
    resolve_notebook_path,
)
from litlib.transform import format_call_snippet, parse_inputs_cell, parse_return_line, transform_source

SPEC_START_MARKER = "<!-- litlib:auto-spec:start -->"
SPEC_END_MARKER = "<!-- litlib:auto-spec:end -->"


@dataclass
class DocEntry:
    """Extracted documentation metadata for one sub-notebook."""

    call_name: str
    rel_md: str  # Relative Markdown path inside the fastship docs tree, e.g. `config/LitlibConfig.md` or `scale.md`
    rel_path: str  # Source notebook path relative to repo root
    signature: str
    snippet: str
    kind: str  # "function" | "class"
    summary: str
    notes: list[str] = field(default_factory=list)
    exported_code: list[str] = field(default_factory=list)
    example_code: list[str] = field(default_factory=list)
    class_methods: list[str] = field(default_factory=list)
    callees: list[str] = field(default_factory=list)
    callers: list[str] = field(default_factory=list)


def _extract_class_outline(code_blocks: list[str]) -> tuple[str | None, list[str]]:
    """If code defines a top-level class, return `(class_name, [method_sigs...])`."""
    joined = "\n\n".join(code_blocks)
    if not joined.strip():
        return None, []
    try:
        tree = ast.parse(transform_source(joined, strip_edit=True))
    except SyntaxError:
        return None, []
    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef):
            methods: list[str] = []
            for item in stmt.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not item.name.startswith("_"):
                    ret = f" -> {ast.unparse(item.returns)}" if item.returns is not None else ""
                    methods.append(f"{item.name}({ast.unparse(item.args)}){ret}")
            return stmt.name, methods
    return None, []


def _first_lead(notes: list[str]) -> str:
    for note in notes:
        for ln in note.splitlines():
            s = ln.strip().lstrip("#").strip()
            if s:
                return s[:180]
    return ""


def _yaml_quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").strip()
    return f'"{escaped}"'


def _rel_md_href(from_rel_md: str, to_rel_md: str) -> str:
    """Compute a clean POSIX relative Markdown link from `from_rel_md` to `to_rel_md`."""
    from_dir = posixpath.dirname(from_rel_md) or "."
    return posixpath.relpath(to_rel_md, from_dir)


def collect_namespace_docs(
    root_dir: Path | str,
    namespace: str = "*",
    *,
    notebooks_dir: str = "notebooks",
) -> tuple[str, list[DocEntry], list[str]]:
    """Inspect `notebooks/<namespace>/` (or all of `notebooks/` when `namespace` is `""` or `"*"`) and return `(clean_ns, entries, index_notes)`."""
    root = Path(root_dir).resolve()
    clean_ns = namespace.strip().lstrip("$!").strip("/\\.").replace("/", ".")
    if clean_ns == "*":
        clean_ns = ""

    nb_root = notebooks_root(root, notebooks_dir)
    if clean_ns:
        nb_paths = iter_prefix_notebooks(root, clean_ns, notebooks_dir=notebooks_dir)
        if not nb_paths:
            raise FileNotFoundError(f"No public notebooks found under {notebooks_dir}/{clean_ns.replace('.', '/')}/")
        index_nb_path = nb_root.joinpath(*clean_ns.split("."), "_index.ipynb")
    else:
        nb_paths = iter_notebooks(root, notebooks_dir=notebooks_dir)
        if not nb_paths:
            raise FileNotFoundError(f"No public notebooks found under {notebooks_dir}/")
        index_nb_path = nb_root / "_index.ipynb"
    index_notes: list[str] = []
    if index_nb_path.is_file():
        try:
            idx_nb = read_notebook(index_nb_path)
            for m in notebook_to_messages(idx_nb):
                if m["msg_type"] == "note" and str(m.get("content") or "").strip():
                    index_notes.append(str(m["content"]).strip())
        except Exception:
            pass

    entries: list[DocEntry] = []
    by_name: dict[str, DocEntry] = {}
    for p in nb_paths:
        cname = call_name_from_path(p, root, notebooks_dir)
        rel_path = p.resolve().relative_to(root).as_posix()
        nb = read_notebook(p)
        parsed_in, ret_type = extract_notebook_signature(nb)
        sig = parsed_in.signature_str() if parsed_in else "()"
        if ret_type:
            sig = f"{sig} -> {ret_type}"
        snippet = format_call_snippet(cname, sig)

        notes: list[str] = []
        exported_code: list[str] = []
        example_code: list[str] = []
        callees_set: set[str] = set()

        code_cells = [c for c in nb.cells if c.cell_type == "code" and not _cell_is_prompt(c) and not _cell_is_skipped(c)]
        any_exported = any(_cell_is_exported(c) for c in code_cells)

        for c in nb.cells:
            if c.cell_type == "markdown" and not _cell_is_prompt(c) and not _cell_is_skipped(c):
                txt = str(c.source or "").strip()
                if txt:
                    notes.append(txt)
            elif c.cell_type == "code" and not _cell_is_prompt(c) and not _cell_is_skipped(c):
                src = str(c.source or "").strip()
                if not src:
                    continue
                for raw_ref in _extract_dollar_call_refs(src):
                    try:
                        _, resolved = resolve_notebook_path(
                            raw_ref, root, notebooks_dir=notebooks_dir, current_dialog=p
                        )
                        if resolved != cname:
                            callees_set.add(resolved)
                    except ValueError:
                        pass
                is_in = parse_inputs_cell(src) is not None
                is_ret = any(parse_return_line(ln) is not None for ln in src.splitlines())
                is_exp = _cell_is_exported(c)
                if not any_exported or is_exp or is_in or is_ret:
                    lines = src.splitlines()
                    if lines and _EXPORT_DIRECTIVE.match(lines[0]):
                        src = "\n".join(lines[1:]).strip()
                    if src:
                        exported_code.append(src)
                else:
                    example_code.append(src)

        cls_name, methods = _extract_class_outline(exported_code)
        is_class = bool(cls_name and (not parsed_in or not parsed_in.params))
        if not clean_ns:
            sub_parts = cname.split(".")
        elif cname.startswith(clean_ns + "."):
            sub_parts = cname[len(clean_ns) + 1 :].split(".")
        else:
            sub_parts = [cname.split(".")[-1]]
        rel_md = "/".join(sub_parts) + ".md"

        entry = DocEntry(
            call_name=cname,
            rel_md=rel_md,
            rel_path=rel_path,
            signature=sig,
            snippet=snippet,
            kind="class" if is_class else "function",
            summary=_first_lead(notes),
            notes=notes,
            exported_code=exported_code,
            example_code=example_code,
            class_methods=methods,
            callees=sorted(callees_set),
        )
        entries.append(entry)
        by_name[cname] = entry

    for e in entries:
        for callee in e.callees:
            if callee in by_name:
                by_name[callee].callers.append(e.call_name)
    for e in entries:
        e.callers.sort()

    return clean_ns, entries, index_notes


def render_namespace_spec(
    root_dir: Path | str,
    namespace: str = "*",
    *,
    notebooks_dir: str = "notebooks",
) -> str:
    """Render a maximally concise, deterministic agent-ready Markdown spec for `notebooks/<namespace>/` (or `*` for all)."""
    root = Path(root_dir).resolve()
    clean_ns, entries, index_notes = collect_namespace_docs(root, namespace, notebooks_dir=notebooks_dir)
    title = clean_ns or root.name
    src_label = f"{notebooks_dir}/{clean_ns.replace('.', '/')}/" if clean_ns else f"{notebooks_dir}/"
    lines: list[str] = [
        f"## `{title}` API Reference *(auto-generated from `{src_label}`)*",
        "",
    ]
    if index_notes:
        lead = _first_lead(index_notes)
        if lead:
            lines.append(f"> {lead}")
            lines.append("")

    lines.append("| Callable | Kind | Calls | Summary |")
    lines.append("|---|---|---|---|")
    for e in entries:
        calls_str = ", ".join(f"`${c}`" for c in e.callees) if e.callees else "*(leaf)*"
        summ = (e.summary or "*(no description)*").replace("|", "\\|")
        lines.append(f"| `${e.call_name}{e.signature}` | {e.kind} | {calls_str} | {summ} |")

    class_entries = [e for e in entries if e.class_methods]
    if class_entries:
        lines.append("")
        lines.append("### Class Methods")
        for e in class_entries:
            m_str = ", ".join(f"`{m}`" for m in e.class_methods)
            lines.append(f"- **`${e.call_name}`:** {m_str}")

    return "\n".join(lines).rstrip() + "\n"


def sync_spec_file(
    root_dir: Path | str,
    namespace: str = "*",
    spec_path: Path | str = "LITLIB_SPEC.md",
    *,
    notebooks_dir: str = "notebooks",
    check: bool = False,
) -> dict[str, Any]:
    """Generate or drift-check a Markdown spec file (updating ONLY the managed marker block if present)."""
    root = Path(root_dir).resolve()
    sp = Path(spec_path).resolve()
    rendered = render_namespace_spec(root, namespace, notebooks_dir=notebooks_dir)
    wrapped = f"{SPEC_START_MARKER}\n{rendered}{SPEC_END_MARKER}\n"
    spec_title = namespace.strip().lstrip("$!").strip("/\\.") or root.name
    if spec_title == "*":
        spec_title = root.name

    if sp.is_file():
        before = sp.read_text(encoding="utf-8")
        if SPEC_START_MARKER in before and SPEC_END_MARKER in before:
            start_i = before.index(SPEC_START_MARKER)
            end_i = before.index(SPEC_END_MARKER) + len(SPEC_END_MARKER)
            after = before[:start_i] + f"{SPEC_START_MARKER}\n{rendered}{SPEC_END_MARKER}" + before[end_i:]
        else:
            after = f"# `{spec_title}` Spec\n\n{wrapped}"
        in_sync = after == before
    else:
        after = f"# `{spec_title}` Spec\n\n{wrapped}"
        in_sync = False

    if not check and not in_sync:
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(after, encoding="utf-8", newline="\n")

    return {"spec_path": str(sp), "in_sync": in_sync, "updated": (not check and not in_sync), "check": check}


# ---------------------------------------------------------------------------
# `fastship` (`ship.fast.ai`) Markdown page + `ship.toml` + `llms.txt` emitter
# ---------------------------------------------------------------------------


def _render_fastship_entry_md(e: DocEntry, by_name: dict[str, DocEntry], *, order: int = 1) -> str:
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
    if e.callees:
        links = [
            f"[`${c}`]({_rel_md_href(e.rel_md, by_name[c].rel_md)})" if c in by_name else f"`${c}`"
            for c in e.callees
        ]
        body.append(f"**Calls:** {', '.join(links)}")
        body.append("")
    if e.callers:
        links = [
            f"[`${c}`]({_rel_md_href(e.rel_md, by_name[c].rel_md)})"
            for c in e.callers
            if c in by_name
        ]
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
            body.append(f"### [`{grp}`]({grp}/index.md)")
            body.append("")
        body.append("| Callable | Kind | Summary |")
        body.append("|---|---|---|")
        for e in items:
            summ = (e.summary or "*(no description)*").replace("|", "\\|")
            body.append(f"| [`${e.call_name}{e.signature}`]({e.rel_md}) | {e.kind} | {summ} |")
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

    # 1. `ship.toml` (only if not clobbering an existing customized `ship.toml`)
    ship_toml = out / "ship.toml"
    if not ship_toml.exists():
        ship_toml.write_text(_render_ship_toml(title, index_notes), encoding="utf-8", newline="\n")
        written.append("ship.toml")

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
            Site.from_dir(out).build(out=target_html)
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
    if item:
        q = item.strip().lstrip("$!")
        target = by_name.get(q) or (by_name.get(f"{clean_ns}.{q}") if clean_ns else None)
        if target is None:
            scope = f"`${clean_ns}`" if clean_ns else "`*`"
            raise FileNotFoundError(f"Helper `{item}` not found under {scope}.")
        md = _render_fastship_entry_md(target, by_name)
        # Strip YAML frontmatter for clean SolveIt Markdown cell rendering
        md_body = re.sub(r"^---\n.*?\n---\n+", "", md, count=1, flags=re.DOTALL)
        return DocsPreview(f"# `${target.call_name}`\n\n{md_body}", title=f"${target.call_name}")

    title = clean_ns or root.name
    ns_arg = f"{clean_ns!r}, " if clean_ns else ""
    md = _render_fastship_index_md(clean_ns, entries, index_notes, title=title, notebooks_dir=notebooks_dir)
    md_body = re.sub(r"^---\n.*?\n---\n+", "", md, count=1, flags=re.DOTALL)
    md_body += (
        "\n---\n"
        f"*Tip: Inspect one helper with `$_litlib.docs({ns_arg}item='...')`, "
        f"or build full `ship.fast.ai`-style HTML docs with `$_litlib.docs({ns_arg}out_dir='./ship', build=True)` "
        "(`pip install 'litlib[docs]' && cd ship && ship-preview`).*\n"
    )
    return DocsPreview(md_body, title=f"${clean_ns}" if clean_ns else f"{title} ($*)")
