"""Auto-synced agent specs, GitHub Pages static HTML docs, and SolveIt/FastHTML live preview (`litlib docs`)."""

from __future__ import annotations

import ast
import html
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
    slug: str  # URL-safe file stem, e.g. `scale` or `sub__deep`
    rel_path: str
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


def collect_namespace_docs(
    root_dir: Path | str,
    namespace: str,
    *,
    notebooks_dir: str = "notebooks",
) -> tuple[str, list[DocEntry], list[str]]:
    """Inspect `notebooks/<namespace>/` and return `(clean_ns, entries, index_notes)`."""
    root = Path(root_dir).resolve()
    clean_ns = namespace.strip().lstrip("$!").strip("/\\.").replace("/", ".")
    if not clean_ns:
        raise ValueError("Namespace must be non-empty.")

    nb_paths = iter_prefix_notebooks(root, clean_ns, notebooks_dir=notebooks_dir)
    if not nb_paths:
        raise FileNotFoundError(f"No public notebooks found under {notebooks_dir}/{clean_ns.replace('.', '/')}/")

    # Optional landing page prose from `notebooks/<namespace>/_index.ipynb`
    nb_root = notebooks_root(root, notebooks_dir)
    index_nb_path = nb_root.joinpath(*clean_ns.split("."), "_index.ipynb")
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
                    # Strip leading `#| export` line for cleaner display
                    lines = src.splitlines()
                    if lines and _EXPORT_DIRECTIVE.match(lines[0]):
                        src = "\n".join(lines[1:]).strip()
                    if src:
                        exported_code.append(src)
                else:
                    example_code.append(src)

        cls_name, methods = _extract_class_outline(exported_code)
        is_class = bool(cls_name and (not parsed_in or not parsed_in.params))
        sub_slug = cname[len(clean_ns) + 1 :] if cname.startswith(clean_ns + ".") else cname
        slug = re.sub(r"[^A-Za-z0-9_-]+", "__", sub_slug)

        entry = DocEntry(
            call_name=cname,
            slug=slug,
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

    # Populate reverse callers graph
    for e in entries:
        for callee in e.callees:
            if callee in by_name:
                by_name[callee].callers.append(e.call_name)
    for e in entries:
        e.callers.sort()

    return clean_ns, entries, index_notes


def render_namespace_spec(
    root_dir: Path | str,
    namespace: str,
    *,
    notebooks_dir: str = "notebooks",
) -> str:
    """Render a maximally concise, deterministic agent-ready Markdown spec for `notebooks/<namespace>/`."""
    clean_ns, entries, index_notes = collect_namespace_docs(root_dir, namespace, notebooks_dir=notebooks_dir)
    lines: list[str] = [
        f"## `{clean_ns}` API Reference *(auto-generated from `{notebooks_dir}/{clean_ns.replace('.', '/')}/`)*",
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
    namespace: str,
    spec_path: Path | str,
    *,
    notebooks_dir: str = "notebooks",
    check: bool = False,
) -> dict[str, Any]:
    """Generate or drift-check a Markdown spec file (updating ONLY the managed marker block if present)."""
    sp = Path(spec_path).resolve()
    rendered = render_namespace_spec(root_dir, namespace, notebooks_dir=notebooks_dir)
    wrapped = f"{SPEC_START_MARKER}\n{rendered}{SPEC_END_MARKER}\n"

    if sp.is_file():
        before = sp.read_text(encoding="utf-8")
        if SPEC_START_MARKER in before and SPEC_END_MARKER in before:
            start_i = before.index(SPEC_START_MARKER)
            end_i = before.index(SPEC_END_MARKER) + len(SPEC_END_MARKER)
            after = before[:start_i] + f"{SPEC_START_MARKER}\n{rendered}{SPEC_END_MARKER}" + before[end_i:]
        else:
            after = f"# `{namespace}` Spec\n\n{wrapped}"
        in_sync = after == before
    else:
        after = f"# `{namespace}` Spec\n\n{wrapped}"
        in_sync = False

    if not check and not in_sync:
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(after, encoding="utf-8", newline="\n")

    return {"spec_path": str(sp), "in_sync": in_sync, "updated": (not check and not in_sync), "check": check}


# ---------------------------------------------------------------------------
# Minimal Markdown -> HTML renderer (zero external deps, clean & safe)
# ---------------------------------------------------------------------------


def _md_inline(text: str) -> str:
    esc = html.escape(text)
    esc = re.sub(r"`([^`]+)`", r"<code>\1</code>", esc)
    esc = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", esc)
    esc = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", esc)
    return esc


def _md_to_html(md: str) -> str:
    out: list[str] = []
    in_list = False
    for raw in md.splitlines():
        s = raw.strip()
        if not s:
            if in_list:
                out.append("</ul>")
                in_list = False
            continue
        m_h = re.match(r"^(#{1,4})\s+(.*)$", s)
        if m_h:
            if in_list:
                out.append("</ul>")
                in_list = False
            lvl = len(m_h.group(1))
            out.append(f"<h{lvl}>{_md_inline(m_h.group(2))}</h{lvl}>")
        elif s.startswith(("- ", "* ")):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_md_inline(s[2:])}</li>")
        else:
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<p>{_md_inline(s)}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


_DOCS_CSS = """
:root {
  --bg: #ffffff; --fg: #1f2937; --muted: #6b7280; --border: #e5e7eb;
  --sidebar: #f9fafb; --code-bg: #f3f4f6; --accent: #2563eb; --badge-bg: #eff6ff;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #0f172a; --fg: #e2e8f0; --muted: #94a3b8; --border: #1e293b;
    --sidebar: #111827; --code-bg: #1e293b; --accent: #60a5fa; --badge-bg: #172554;
  }
}
:root[data-theme="dark"] {
  --bg: #0f172a; --fg: #e2e8f0; --muted: #94a3b8; --border: #1e293b;
  --sidebar: #111827; --code-bg: #1e293b; --accent: #60a5fa; --badge-bg: #172554;
}
* { box-sizing: border-box; }
body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  background: var(--bg); color: var(--fg); display: flex; min-height: 100vh; line-height: 1.55; }
nav { width: 250px; flex-shrink: 0; background: var(--sidebar); border-right: 1px solid var(--border);
  padding: 20px 14px; position: sticky; top: 0; height: 100vh; overflow-y: auto; }
nav h2 { margin: 0 0 10px; font-size: 16px; }
nav input { width: 100%; padding: 6px 8px; margin-bottom: 12px; border: 1px solid var(--border);
  border-radius: 6px; background: var(--bg); color: var(--fg); font-size: 13px; }
nav a { display: block; padding: 5px 8px; border-radius: 6px; color: var(--fg); text-decoration: none;
  font-size: 13px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
nav a:hover, nav a.active { background: var(--badge-bg); color: var(--accent); }
main { flex: 1; max-width: 900px; padding: 28px 36px; }
.sig-card { background: var(--code-bg); border: 1px solid var(--border); border-radius: 8px;
  padding: 12px 16px; margin: 14px 0; display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.sig-card code { font-size: 14px; font-weight: 600; background: none; padding: 0; }
.copy-btn { border: 1px solid var(--border); background: var(--bg); color: var(--fg);
  border-radius: 6px; padding: 4px 10px; cursor: pointer; font-size: 12px; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px;
  background: var(--badge-bg); color: var(--accent); text-decoration: none; margin: 2px 4px 2px 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
pre { background: var(--code-bg); border: 1px solid var(--border); border-radius: 8px;
  padding: 12px 14px; overflow-x: auto; font-size: 13px; }
code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; background: var(--code-bg);
  padding: 1px 5px; border-radius: 4px; font-size: 0.92em; }
pre code { background: none; padding: 0; }
table { width: 100%; border-collapse: collapse; margin: 14px 0; }
th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); font-size: 14px; }
.muted { color: var(--muted); font-size: 13px; }
.theme-btn { float: right; border: 1px solid var(--border); background: var(--bg); color: var(--fg);
  border-radius: 6px; padding: 3px 8px; cursor: pointer; font-size: 12px; }
""".strip()


def _render_html_page(
    *,
    title: str,
    namespace: str,
    entries: list[DocEntry],
    active_slug: str,
    body_html: str,
    href_prefix: str = "",
) -> str:
    nav_links = [
        f'<a href="{href_prefix}index.html" class="{"active" if active_slug == "index" else ""}">Overview</a>'
    ]
    for e in entries:
        cls = "active" if e.slug == active_slug else ""
        label = e.call_name[len(namespace) + 1 :] if e.call_name.startswith(namespace + ".") else e.call_name
        nav_links.append(
            f'<a href="{href_prefix}{e.slug}.html" class="{cls}" data-q="{html.escape((e.call_name + " " + e.summary).lower())}">${html.escape(label)}</a>'
        )
    nav_html = "\n".join(nav_links)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(title)} — {html.escape(namespace)} docs</title>
  <style>{_DOCS_CSS}</style>
</head>
<body>
  <nav>
    <button class="theme-btn" onclick="document.documentElement.dataset.theme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'">Theme</button>
    <h2><code>${html.escape(namespace)}</code></h2>
    <input type="search" placeholder="Filter helpers..." oninput="const q=this.value.toLowerCase();document.querySelectorAll('nav a[data-q]').forEach(a=>a.style.display=a.dataset.q.includes(q)?'block':'none')" />
    {nav_html}
  </nav>
  <main>
    {body_html}
  </main>
</body>
</html>
"""


def _render_entry_body(e: DocEntry, entries_by_name: dict[str, DocEntry], *, href_prefix: str = "") -> str:
    parts: list[str] = [
        f"<h1><code>${html.escape(e.call_name)}</code> <span class='muted'>({html.escape(e.kind)})</span></h1>",
        f"<div class='sig-card'><code>${html.escape(e.call_name)}{html.escape(e.signature)}</code>"
        f"<button class='copy-btn' onclick=\"navigator.clipboard.writeText({html.escape(repr(e.snippet))});this.textContent='Copied';setTimeout(()=>this.textContent='Copy call',1000)\">Copy call</button></div>",
    ]
    if e.notes:
        parts.append("\n".join(_md_to_html(n) for n in e.notes))
    if e.callees:
        badges = []
        for c in e.callees:
            if c in entries_by_name:
                badges.append(f"<a class='badge' href='{href_prefix}{entries_by_name[c].slug}.html'>${html.escape(c)}</a>")
            else:
                badges.append(f"<span class='badge'>${html.escape(c)}</span>")
        parts.append(f"<p><strong>Calls:</strong> {' '.join(badges)}</p>")
    if e.callers:
        badges = [
            f"<a class='badge' href='{href_prefix}{entries_by_name[c].slug}.html'>${html.escape(c)}</a>"
            for c in e.callers
            if c in entries_by_name
        ]
        if badges:
            parts.append(f"<p><strong>Called by:</strong> {' '.join(badges)}</p>")
    if e.exported_code:
        parts.append("<h3>Implementation</h3>")
        for blk in e.exported_code:
            parts.append(f"<pre><code>{html.escape(blk)}</code></pre>")
    if e.example_code:
        parts.append("<h3>Examples &amp; Checks</h3>")
        for blk in e.example_code:
            parts.append(f"<pre><code>{html.escape(blk)}</code></pre>")
    parts.append(f"<p class='muted'>Source: <code>{html.escape(e.rel_path)}</code></p>")
    return "\n".join(parts)


def _render_index_body(clean_ns: str, entries: list[DocEntry], index_notes: list[str], *, href_prefix: str = "") -> str:
    parts: list[str] = []
    if index_notes:
        parts.append("\n".join(_md_to_html(n) for n in index_notes))
    else:
        parts.append(f"<h1><code>${html.escape(clean_ns)}</code> Documentation</h1>")
        parts.append(f"<p class='muted'>Generated from <code>notebooks/{html.escape(clean_ns.replace('.', '/'))}/</code> by <code>litlib docs</code>.</p>")
    rows = []
    for e in entries:
        rows.append(
            f"<tr><td><a href='{href_prefix}{e.slug}.html'><code>${html.escape(e.call_name)}{html.escape(e.signature)}</code></a></td>"
            f"<td>{html.escape(e.kind)}</td>"
            f"<td>{html.escape(e.summary)}</td></tr>"
        )
    parts.append(
        "<h2>Reference</h2>"
        "<table><thead><tr><th>Callable</th><th>Kind</th><th>Summary</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )
    return "\n".join(parts)


def build_docs(
    root_dir: Path | str,
    namespace: str,
    out_dir: Path | str,
    *,
    notebooks_dir: str = "notebooks",
    spec_out: Path | str | None = None,
    check_spec: bool = False,
) -> dict[str, Any]:
    """Generate static GitHub Pages-ready HTML docs (plus optional auto-synced Markdown spec)."""
    clean_ns, entries, index_notes = collect_namespace_docs(root_dir, namespace, notebooks_dir=notebooks_dir)
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    by_name = {e.call_name: e for e in entries}

    written: list[str] = []
    # `.nojekyll` ensures GitHub Pages serves cleanly without Jekyll mangling `_`-prefixed paths
    nojekyll = out / ".nojekyll"
    nojekyll.write_text("", encoding="utf-8")
    written.append(".nojekyll")

    idx_html = _render_html_page(
        title="Overview",
        namespace=clean_ns,
        entries=entries,
        active_slug="index",
        body_html=_render_index_body(clean_ns, entries, index_notes),
    )
    (out / "index.html").write_text(idx_html, encoding="utf-8", newline="\n")
    written.append("index.html")

    for e in entries:
        page_html = _render_html_page(
            title=f"${e.call_name}",
            namespace=clean_ns,
            entries=entries,
            active_slug=e.slug,
            body_html=_render_entry_body(e, by_name),
        )
        fname = f"{e.slug}.html"
        (out / fname).write_text(page_html, encoding="utf-8", newline="\n")
        written.append(fname)

    # Also write a standalone `SPEC.md` inside `out_dir` (and optionally sync `spec_out`)
    spec_md = render_namespace_spec(root_dir, clean_ns, notebooks_dir=notebooks_dir)
    (out / "SPEC.md").write_text(f"# `{clean_ns}` Spec\n\n{spec_md}", encoding="utf-8", newline="\n")
    written.append("SPEC.md")

    spec_res: dict[str, Any] | None = None
    if spec_out is not None:
        spec_res = sync_spec_file(root_dir, clean_ns, spec_out, notebooks_dir=notebooks_dir, check=check_spec)

    return {
        "namespace": clean_ns,
        "out_dir": str(out),
        "pages": len(entries) + 1,
        "written": written,
        "spec": spec_res,
    }


class DocsPreview:
    """Self-contained interactive HTML docs viewer rendered directly inside a SolveIt cell output."""

    def __init__(self, namespace: str, entries: list[DocEntry], index_notes: list[str]) -> None:
        self.namespace = namespace
        self.entries = entries
        self.index_notes = index_notes

    def _repr_html_(self) -> str:
        by_name = {e.call_name: e for e in self.entries}
        uid = re.sub(r"[^A-Za-z0-9]", "", self.namespace) or "ns"
        tabs = ['<button class="lt-tab active" data-t="overview">Overview</button>']
        panels = [
            f'<div class="lt-panel active" data-p="overview">{_render_index_body(self.namespace, self.entries, self.index_notes, href_prefix="#")}</div>'
        ]
        for e in self.entries:
            lbl = e.call_name[len(self.namespace) + 1 :] if e.call_name.startswith(self.namespace + ".") else e.call_name
            tabs.append(f'<button class="lt-tab" data-t="{html.escape(e.slug)}">${html.escape(lbl)}</button>')
            panels.append(
                f'<div class="lt-panel" data-p="{html.escape(e.slug)}" style="display:none">{_render_entry_body(e, by_name, href_prefix="#")}</div>'
            )
        return (
            f'<div id="lt-docs-{uid}" style="border:1px solid #d1d5db;border-radius:8px;overflow:hidden;font-family:system-ui,sans-serif;">'
            f'<div style="display:flex;flex-wrap:wrap;gap:4px;padding:8px 10px;background:#f8fafc;border-bottom:1px solid #e5e7eb;">'
            f'{"".join(tabs)}</div>'
            f'<div style="padding:14px 16px;max-height:460px;overflow-y:auto;">{"".join(panels)}</div>'
            f'<style>#lt-docs-{uid} .lt-tab{{border:1px solid #d1d5db;background:#fff;border-radius:5px;padding:3px 9px;cursor:pointer;font-size:12px;font-family:ui-monospace,monospace;}}'
            f'#lt-docs-{uid} .lt-tab.active{{background:#eff6ff;color:#2563eb;border-color:#93c5fd;}}'
            f'#lt-docs-{uid} pre{{background:#f3f4f6;padding:8px 10px;border-radius:6px;overflow-x:auto;font-size:12px;}}'
            f'#lt-docs-{uid} table{{width:100%;border-collapse:collapse;font-size:13px;}}'
            f'#lt-docs-{uid} th,#lt-docs-{uid} td{{text-align:left;padding:6px 8px;border-bottom:1px solid #e5e7eb;}}</style>'
            f'<script>(()=>{{const root=document.getElementById("lt-docs-{uid}");if(!root)return;'
            f'root.querySelectorAll(".lt-tab").forEach(b=>b.onclick=()=>{{'
            f'root.querySelectorAll(".lt-tab").forEach(x=>x.classList.remove("active"));b.classList.add("active");'
            f'const t=b.dataset.t;root.querySelectorAll(".lt-panel").forEach(p=>p.style.display=p.dataset.p===t?"block":"none");'
            f'}});}})();</script></div>'
        )

    def __repr__(self) -> str:
        return f"<DocsPreview ${self.namespace} ({len(self.entries)} helpers)>"


def preview_docs(
    root_dir: Path | str,
    namespace: str,
    *,
    notebooks_dir: str = "notebooks",
) -> DocsPreview:
    """Return an inline HTML `DocsPreview` widget for live browsing right inside a SolveIt cell."""
    clean_ns, entries, index_notes = collect_namespace_docs(root_dir, namespace, notebooks_dir=notebooks_dir)
    return DocsPreview(clean_ns, entries, index_notes)


def create_fasthtml_app(
    root_dir: Path | str,
    namespace: str,
    *,
    notebooks_dir: str = "notebooks",
) -> Any:
    """Create a live FastHTML app serving `notebooks/<namespace>/` docs dynamically (requires `python-fasthtml`)."""
    try:
        from fasthtml.common import FastHTML, NotStr  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError("Live FastHTML docs preview requires `python-fasthtml` (install or use `preview_docs`).") from exc

    app = FastHTML()

    @app.get("/")
    @app.get("/index.html")
    def _index() -> Any:
        clean_ns, entries, index_notes = collect_namespace_docs(root_dir, namespace, notebooks_dir=notebooks_dir)
        return NotStr(
            _render_html_page(
                title="Overview",
                namespace=clean_ns,
                entries=entries,
                active_slug="index",
                body_html=_render_index_body(clean_ns, entries, index_notes),
            )
        )

    @app.get("/{slug}.html")
    def _page(slug: str) -> Any:
        clean_ns, entries, _ = collect_namespace_docs(root_dir, namespace, notebooks_dir=notebooks_dir)
        by_name = {e.call_name: e for e in entries}
        match = next((e for e in entries if e.slug == slug), None)
        if match is None:
            return NotStr(f"<h1>404</h1><p>Helper <code>{html.escape(slug)}</code> not found.</p>")
        return NotStr(
            _render_html_page(
                title=f"${match.call_name}",
                namespace=clean_ns,
                entries=entries,
                active_slug=match.slug,
                body_html=_render_entry_body(match, by_name),
            )
        )

    return app
