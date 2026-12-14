# Auto-exported by litlib from notebooks/litlib/docs/spec.ipynb — do not edit by hand

"""Collect namespace doc metadata (`DocEntry`) and render/drift-check auto-synced agent Markdown specs (`sync_spec_file`)."""

from __future__ import annotations

from ..resolver.codec import _cell_is_exported, _cell_is_prompt, _cell_is_skipped, extract_notebook_signature, notebook_to_messages, read_notebook
from ..resolver.paths import _EXPORT_DIRECTIVE, _extract_dollar_call_refs, call_name_from_path, iter_notebooks, iter_prefix_notebooks, notebooks_root, resolve_notebook_path
from ..transform.parsers import format_call_snippet, parse_inputs_cell, parse_return_line
from ..transform.rewriter import transform_source

import ast
import posixpath
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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

__all__ = ['SPEC_START_MARKER', 'SPEC_END_MARKER', 'DocEntry', '_first_lead', '_yaml_quote', '_rel_md_href', 'collect_namespace_docs', 'render_namespace_spec', 'sync_spec_file']
