"""Zero-dependency BM25 + subtoken late-interaction MaxSim search over `notebooks/**/*.ipynb`."""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from litlib.resolver import (
    call_name_from_path,
    extract_notebook_signature,
    iter_notebooks,
    notebook_to_messages,
    read_notebook,
    resolve_notebook_path,
)

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
INDEX_SCHEMA_VERSION = 2


def _subtokenize(text: str) -> list[str]:
    """Split text into lowercase tokens, splitting snake_case and camelCase identifiers."""
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(text or ""):
        parts = _CAMEL_RE.split(raw)
        low_full = raw.lower()
        tokens.append(low_full)
        if len(parts) > 1:
            for p in parts:
                pl = p.lower()
                if pl and pl != low_full:
                    tokens.append(pl)
    return tokens


def _char_trigrams(tok: str) -> set[str]:
    if len(tok) <= 3:
        return {tok}
    padded = f"^{tok}$"
    return {padded[i : i + 3] for i in range(len(padded) - 2)}


def _token_sim(q_tok: str, q_grams: set[str], d_tok: str, d_grams: set[str]) -> float:
    if q_tok == d_tok:
        return 1.0
    if len(q_tok) >= 3 and (d_tok.startswith(q_tok) or q_tok.startswith(d_tok)):
        return 0.88
    inter = len(q_grams & d_grams)
    if inter == 0:
        return 0.0
    return (2.0 * inter) / (len(q_grams) + len(d_grams))


def _subtoken_maxsim(query_tokens: list[str], doc_tokens: list[str]) -> float:
    """ColBERT-style MaxSim over identifier subtokens + char 3-grams (zero dependencies)."""
    if not query_tokens or not doc_tokens:
        return 0.0
    unique_d = list(dict.fromkeys(doc_tokens))[:256]
    d_grams = [(dt, _char_trigrams(dt)) for dt in unique_d]
    total = 0.0
    for qt in query_tokens:
        qg = _char_trigrams(qt)
        best = 0.0
        for dt, dg in d_grams:
            sc = _token_sim(qt, qg, dt, dg)
            if sc > best:
                best = sc
                if best >= 1.0:
                    break
        total += best
    return total / len(query_tokens)


def _peak_name_sim(query_tokens: list[str], name_tokens: list[str]) -> float:
    """Strongest single-token similarity against `>= 3`-char name tokens (catches e.g. `positive` <-> `pos`)."""
    cand = [dt for dt in dict.fromkeys(name_tokens) if len(dt) >= 3]
    if not query_tokens or not cand:
        return 0.0
    d_grams = [(dt, _char_trigrams(dt)) for dt in cand]
    peak = 0.0
    for qt in query_tokens:
        if len(qt) < 3:
            continue
        qg = _char_trigrams(qt)
        for dt, dg in d_grams:
            sc = _token_sim(qt, qg, dt, dg)
            if sc > peak:
                peak = sc
                if peak >= 1.0:
                    return 1.0
    return peak


@dataclass
class IndexedEntry:
    call_name: str
    rel_path: str
    signature: str
    lead: str
    content_hash: str
    name_tokens: list[str]
    note_tokens: list[str]
    code_tokens: list[str]
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_name": self.call_name,
            "rel_path": self.rel_path,
            "signature": self.signature,
            "lead": self.lead,
            "content_hash": self.content_hash,
            "name_tokens": self.name_tokens,
            "note_tokens": self.note_tokens,
            "code_tokens": self.code_tokens,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> IndexedEntry:
        return cls(
            call_name=str(data["call_name"]),
            rel_path=str(data["rel_path"]),
            signature=str(data.get("signature", "()")),
            lead=str(data.get("lead", "")),
            content_hash=str(data.get("content_hash", "")),
            name_tokens=list(data.get("name_tokens") or []),
            note_tokens=list(data.get("note_tokens") or []),
            code_tokens=list(data.get("code_tokens") or []),
            updated_at=float(data.get("updated_at", 0.0)),
        )


def _peak_name_sim(query_tokens: list[str], name_tokens: list[str]) -> float:
    """Strongest single-token similarity against `>= 3`-char name tokens (catches e.g. `positive` <-> `pos`)."""
    cand = [dt for dt in dict.fromkeys(name_tokens) if len(dt) >= 3]
    if not query_tokens or not cand:
        return 0.0
    d_grams = [(dt, _char_trigrams(dt)) for dt in cand]
    peak = 0.0
    for qt in query_tokens:
        if len(qt) < 3:
            continue
        qg = _char_trigrams(qt)
        for dt, dg in d_grams:
            sc = _token_sim(qt, qg, dt, dg)
            if sc > peak:
                peak = sc
                if peak >= 1.0:
                    return 1.0
    return peak


@dataclass(frozen=True)
class SearchHit:
    call_name: str
    rel_path: str
    signature: str
    lead: str
    score: float
    bm25_score: float
    maxsim_score: float


class SearchResults:
    """Iterable search results with clean HTML rendering (and native `dialog_link` in SolveIt)."""

    def __init__(
        self,
        query: str,
        hits: list[SearchHit],
        *,
        prefix: str = "",
        link_fn: Callable[[str], str | None] | None = None,
    ) -> None:
        self.query = query
        self.prefix = prefix
        self.hits = hits
        self._link_fn = link_fn

    def __iter__(self):
        return iter(self.hits)

    def __len__(self) -> int:
        return len(self.hits)

    def __getitem__(self, idx: int) -> SearchHit:
        return self.hits[idx]

    def __bool__(self) -> bool:
        return bool(self.hits)

    def to_markdown(self) -> str:
        hdr = f"Search `{self.prefix + '.' if self.prefix else ''}{self.query}` ({len(self.hits)} hit(s)):"
        if not self.hits:
            return hdr + "\n(no matching notebooks)"
        lines = [hdr]
        for h in self.hits:
            lead = f" — {h.lead}" if h.lead else ""
            lines.append(f"- `${h.call_name}{h.signature}` (`{h.rel_path}`){lead}")
        return "\n".join(lines)

    def __str__(self) -> str:
        return self.to_markdown()

    def _repr_html_(self) -> str:
        scope_lbl = f' in <code style="font-size:12px;">${html.escape(self.prefix)}.*</code>' if self.prefix else ""
        if not self.hits:
            return (
                '<div style="padding:4px 2px;font-family:inherit;font-size:13px;color:#64748b;">'
                f'No notebooks matched <code>{html.escape(self.query)}</code>{scope_lbl}.</div>'
            )
        rows: list[str] = []
        n_hits = len(self.hits)
        for idx, h in enumerate(self.hits):
            right_html = (
                '<span style="color:#64748b;font-size:11.5px;'
                'font-family:ui-monospace,SFMono-Regular,Menlo,monospace;">'
                f"{html.escape(h.rel_path)}</span>"
            )
            if self._link_fn is not None:
                try:
                    href = self._link_fn(h.rel_path)
                    if href:
                        if href.lstrip().startswith("<"):
                            # SolveIt's `dialog_link` already renders `<a ...>notebooks/qa/foo.ipynb</a>` — don't duplicate!
                            right_html = (
                                '<span style="font-size:11.5px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;">'
                                f"{href}</span>"
                            )
                        else:
                            right_html = (
                                '<span style="color:#64748b;font-size:11.5px;'
                                'font-family:ui-monospace,SFMono-Regular,Menlo,monospace;">'
                                f"{html.escape(h.rel_path)}</span>"
                                f' <a href="{html.escape(href)}" target="_blank" '
                                'style="font-size:11.5px;color:#2563eb;text-decoration:none;margin-left:6px;">Open ↗</a>'
                            )
                except Exception:
                    pass
            lead_html = (
                '<div style="color:#64748b;font-size:12px;margin-top:3px;'
                'font-family:ui-monospace,SFMono-Regular,Menlo,monospace;">'
                f"{html.escape(h.lead)}</div>"
                if h.lead
                else ""
            )
            border_css = "border-bottom:1px solid #e5e7eb;" if idx < n_hits - 1 else ""
            call_sig = f"${h.call_name}{h.signature}"
            rows.append(
                f'<div style="padding:6px 0;{border_css}">'
                '<div style="display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap;">'
                '<span title="Click to copy" style="cursor:pointer;'
                'font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px;" '
                f'onclick="navigator.clipboard&&navigator.clipboard.writeText({html.escape(json.dumps(call_sig))})">'
                f'<strong style="color:#0f172a;font-weight:600;">${html.escape(h.call_name)}</strong>'
                f'<span style="color:#475569;">{html.escape(h.signature)}</span></span>'
                f"<span>{right_html}</span></div>"
                f"{lead_html}</div>"
            )
        return (
            '<div style="padding:2px 0;font-family:inherit;font-size:13px;">'
            '<div style="font-size:11.5px;font-weight:500;color:#64748b;margin-bottom:4px;">'
            f'litlib search: <code style="color:#0f172a;">{html.escape(self.query)}</code>{scope_lbl} '
            f"({n_hits})</div>"
            f'{"".join(rows)}</div>'
        )


def _first_lead_line(notes: list[str], code_blocks: list[str]) -> str:
    for block in notes:
        for ln in block.splitlines():
            s = ln.strip().lstrip("#").strip()
            if s:
                return s[:140]
    for block in code_blocks:
        for ln in block.splitlines():
            s = ln.strip()
            if s and not s.startswith(("# inputs", "%inputs", "%%inputs", "%return", "#|")):
                return s[:120]
    return ""


class NotebookIndex:
    """Incremental hybrid BM25 + subtoken MaxSim index over `<notebooks_dir>/**/*.ipynb`."""

    def __init__(self, root_dir: Path | str, *, notebooks_dir: str = "notebooks") -> None:
        self.root_dir = Path(root_dir).resolve()
        self.notebooks_dir = notebooks_dir
        self.index_file = self.root_dir / ".litlib_index" / "index.json"
        self.entries: dict[str, IndexedEntry] = {}
        self._load_disk()

    def _load_disk(self) -> None:
        if not self.index_file.is_file():
            return
        try:
            raw = json.loads(self.index_file.read_text(encoding="utf-8"))
            if raw.get("version") != INDEX_SCHEMA_VERSION:
                self.entries = {}
                return
            for k, v in (raw.get("entries") or {}).items():
                self.entries[str(k)] = IndexedEntry.from_dict(v)
        except Exception:
            self.entries = {}

    def _save_disk(self) -> None:
        self.index_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": INDEX_SCHEMA_VERSION, "entries": {k: v.to_dict() for k, v in sorted(self.entries.items())}}
        self.index_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def index_notebook(self, nb_path: Path, *, force: bool = False) -> IndexedEntry:
        nb_path = nb_path.resolve()
        call_name = call_name_from_path(nb_path, self.root_dir, self.notebooks_dir)
        try:
            rel_path = nb_path.relative_to(self.root_dir).as_posix()
        except ValueError:
            rel_path = nb_path.as_posix()
        raw_bytes = nb_path.read_bytes()
        chash = hashlib.sha256(raw_bytes).hexdigest()[:16]
        existing = self.entries.get(call_name)
        if not force and existing is not None and existing.content_hash == chash:
            return existing

        nb = read_notebook(nb_path)
        parsed_in, ret_type = extract_notebook_signature(nb)
        sig = parsed_in.signature_str() if parsed_in else "()"
        if ret_type:
            sig = f"{sig} -> {ret_type}"

        notes: list[str] = []
        codes: list[str] = []
        for msg in notebook_to_messages(nb):
            mtype = msg["msg_type"]
            src = msg["content"].strip()
            if not src:
                continue
            if mtype == "code":
                codes.append(src)
            elif mtype == "note":
                notes.append(src)
            elif mtype == "prompt":
                # Keep user prompt intent searchable too
                notes.append(src)

        entry = IndexedEntry(
            call_name=call_name,
            rel_path=rel_path,
            signature=sig,
            lead=_first_lead_line(notes, codes),
            content_hash=chash,
            name_tokens=_subtokenize(f"{call_name} {sig}"),
            note_tokens=_subtokenize("\n".join(notes)),
            code_tokens=_subtokenize("\n".join(codes)),
            updated_at=time.time(),
        )
        self.entries[call_name] = entry
        self._save_disk()
        return entry

    def refresh(self, *, force: bool = False) -> int:
        live: set[str] = set()
        for p in iter_notebooks(self.root_dir, self.notebooks_dir):
            entry = self.index_notebook(p, force=force)
            live.add(entry.call_name)
        removed = [k for k in self.entries if k not in live]
        if removed:
            for k in removed:
                self.entries.pop(k, None)
            self._save_disk()
        return len(live)

    def search(
        self,
        query: str,
        *,
        prefix: str = "",
        top_k: int = 6,
        refresh: bool = True,
        link_fn: Callable[[str], str | None] | None = None,
    ) -> SearchResults:
        if refresh:
            self.refresh()
        clean_prefix = prefix.strip().lstrip("$!").strip(".")
        docs = [
            e
            for e in self.entries.values()
            if not clean_prefix or e.call_name == clean_prefix or e.call_name.startswith(clean_prefix + ".")
        ]
        q_tokens = _subtokenize(query)
        if not docs:
            return SearchResults(query, [], prefix=clean_prefix, link_fn=link_fn)
        if not q_tokens:
            hits = [
                SearchHit(e.call_name, e.rel_path, e.signature, e.lead, 1.0, 0.0, 0.0)
                for e in sorted(docs, key=lambda x: x.call_name)[:top_k]
            ]
            return SearchResults(query, hits, prefix=clean_prefix, link_fn=link_fn)

        # 1. Weighted field BM25 (name/signature > notes > code)
        n_docs = len(docs)
        df: Counter[str] = Counter()
        doc_tf_maps: dict[str, tuple[Counter[str], Counter[str], Counter[str], int]] = {}
        total_len = 0
        for e in docs:
            c_name = Counter(e.name_tokens)
            c_note = Counter(e.note_tokens)
            c_code = Counter(e.code_tokens)
            all_terms = set(c_name) | set(c_note) | set(c_code)
            for t in all_terms:
                df[t] += 1
            dlen = len(e.name_tokens) + len(e.note_tokens) + len(e.code_tokens)
            total_len += dlen
            doc_tf_maps[e.call_name] = (c_name, c_note, c_code, max(1, dlen))

        avg_dl = max(1.0, total_len / n_docs)
        k1, b = 1.2, 0.75
        bm25_scores: dict[str, float] = {}
        maxsim_scores: dict[str, float] = {}
        peak_name_scores: dict[str, float] = {}

        for e in docs:
            c_name, c_note, c_code, dlen = doc_tf_maps[e.call_name]
            b_score = 0.0
            for qt in q_tokens:
                tf = 3.0 * c_name.get(qt, 0) + 2.0 * c_note.get(qt, 0) + 1.0 * c_code.get(qt, 0)
                if tf <= 0:
                    continue
                idf = math.log(1.0 + (n_docs - df.get(qt, 0) + 0.5) / (df.get(qt, 0) + 0.5))
                b_score += idf * ((tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dlen / avg_dl)))
            bm25_scores[e.call_name] = b_score

            # 2. Subtoken late-interaction MaxSim (prioritizing name + notes, fallback to code)
            name_sim = _subtoken_maxsim(q_tokens, e.name_tokens)
            note_sim = _subtoken_maxsim(q_tokens, e.note_tokens)
            code_sim = _subtoken_maxsim(q_tokens, e.code_tokens)
            maxsim_scores[e.call_name] = max(name_sim, 0.9 * note_sim, 0.8 * code_sim)
            peak_name_scores[e.call_name] = _peak_name_sim(q_tokens, e.name_tokens)

        # 3. Reciprocal Rank Fusion (RRF)
        r_bm25 = {k: i + 1 for i, (k, _) in enumerate(sorted(bm25_scores.items(), key=lambda kv: (-kv[1], kv[0])))}
        r_ms = {k: i + 1 for i, (k, _) in enumerate(sorted(maxsim_scores.items(), key=lambda kv: (-kv[1], kv[0])))}
        rrf_k = 60.0

        ranked: list[SearchHit] = []
        for e in docs:
            bs = bm25_scores[e.call_name]
            ms = maxsim_scores[e.call_name]
            if bs <= 0.0 and ms < 0.35 and peak_name_scores[e.call_name] < 0.85:
                continue
            fused = (1.0 / (rrf_k + r_bm25[e.call_name]) if bs > 0 else 0.0) + (1.0 / (rrf_k + r_ms[e.call_name]))
            ranked.append(SearchHit(e.call_name, e.rel_path, e.signature, e.lead, round(fused, 5), round(bs, 4), round(ms, 4)))

        ranked.sort(key=lambda h: (-h.score, -h.maxsim_score, h.call_name))
        return SearchResults(query, ranked[:top_k], prefix=clean_prefix, link_fn=link_fn)


def read_subnotebook_markdown(
    name: str,
    root_dir: Path | str,
    *,
    notebooks_dir: str = "notebooks",
    current_dialog: Path | str | None = None,
) -> str:
    """Thin dotted-name reader (`&litlib_read`) returning a clean markdown view of a sub-notebook."""
    nb_path, call_name = resolve_notebook_path(
        name, Path(root_dir), notebooks_dir=notebooks_dir, current_dialog=current_dialog
    )
    if not nb_path.is_file():
        return f"Sub-notebook `${call_name}` not found (expected `{nb_path}`)."
    nb = read_notebook(nb_path)
    msgs = notebook_to_messages(nb)
    parts = [f"# ${call_name} (`{nb_path.relative_to(Path(root_dir).resolve()).as_posix()}`)"]
    for idx, m in enumerate(msgs):
        mtype = m["msg_type"]
        content = m["content"].rstrip()
        flags = []
        if m.get("exported"):
            flags.append("exported")
        if m.get("skipped"):
            flags.append("skipped")
        flag_str = f" [{', '.join(flags)}]" if flags else ""
        if mtype == "code":
            parts.append(f"```python\n# cell {idx}{flag_str}\n{content}\n```")
        elif mtype == "prompt":
            parts.append(f"> **Prompt (cell {idx}{flag_str}):** {content}")
        else:
            parts.append(content)
    return "\n\n".join(p for p in parts if p)
