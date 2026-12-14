# Auto-exported by litlib from notebooks/litlib/index/scoring.ipynb — do not edit by hand

"""Zero-dependency subtokenization, char-trigram MaxSim scoring, and `IndexedEntry` / `SearchHit` / `SearchResults` cards."""

from __future__ import annotations

from ..transform.parsers import format_call_snippet

import html
import json
import re
from dataclasses import dataclass
from typing import Any, Callable

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")

_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

INDEX_SCHEMA_VERSION = 4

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
            lines.append(f"- `${h.call_name}{h.signature}`{lead}")
        return "\n".join(lines)

    def __str__(self) -> str:
        return self.to_markdown()

    def _repr_html_(self) -> str:
        scope_lbl = f' in <code>${html.escape(self.prefix)}.*</code>' if self.prefix else ""
        if not self.hits:
            return (
                '<div style="padding:2px 0;font-family:inherit;font-size:13px;color:#64748b;">'
                f'No notebooks matched <code>{html.escape(self.query)}</code>{scope_lbl}.</div>'
            )
        rows: list[str] = []
        n_hits = len(self.hits)
        for idx, h in enumerate(self.hits):
            lead_html = (
                '<div style="color:#64748b;font-size:12.5px;margin-top:2px;font-family:inherit;">'
                f"{html.escape(h.lead)}</div>"
                if h.lead
                else ""
            )
            border_css = "border-bottom:1px solid #e5e7eb;" if idx < n_hits - 1 else ""
            copy_call = format_call_snippet(h.call_name, h.signature)
            rows.append(
                f'<div style="padding:5px 0;{border_css}">'
                f'<span title="Click to copy {html.escape(copy_call)}" style="cursor:pointer;'
                'font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;" '
                f'onclick="navigator.clipboard&&navigator.clipboard.writeText({html.escape(json.dumps(copy_call))})">'
                f'<strong style="color:#0f172a;font-weight:600;">${html.escape(h.call_name)}</strong>'
                f'<span style="color:#475569;">{html.escape(h.signature)}</span></span>'
                f"{lead_html}</div>"
            )
        count_lbl = "1 match" if n_hits == 1 else f"{n_hits} matches"
        return (
            '<div style="padding:2px 0;font-family:inherit;font-size:13px;">'
            f'<div style="font-size:11.5px;color:#94a3b8;margin-bottom:2px;">{count_lbl}{scope_lbl}</div>'
            f'{"".join(rows)}</div>'
        )

def _first_lead_line(md_notes: list[str], max_chars: int = 120) -> str:
    """Return the first Markdown note description line (truncated with `…`), or empty string if none."""
    for block in md_notes:
        for ln in block.splitlines():
            s = ln.strip().lstrip("#").strip()
            if s:
                return (s[: max_chars - 1].rstrip() + "…") if len(s) > max_chars else s
    return ""

__all__ = ['INDEX_SCHEMA_VERSION', '_subtokenize', '_subtoken_maxsim', '_peak_name_sim', 'IndexedEntry', 'SearchHit', 'SearchResults', '_first_lead_line']
