# Auto-exported by litlib from notebooks/litlib/index/NotebookIndex.ipynb — do not edit by hand

"""Incremental BM25 + subtoken MaxSim index over `notebooks/**/*.ipynb` with opt-in `$_prefix."query"` search."""

from __future__ import annotations

from ..resolver.codec import extract_notebook_signature, notebook_to_messages, read_notebook
from ..resolver.paths import call_name_from_path, iter_notebooks, iter_prefix_notebooks
from .scoring import INDEX_SCHEMA_VERSION, IndexedEntry, SearchHit, SearchResults, _first_lead_line, _peak_name_sim, _subtoken_maxsim, _subtokenize

import hashlib
import json
import math
import time
from collections import Counter
from pathlib import Path
from typing import Callable

class NotebookIndex:
    """Incremental hybrid BM25 + subtoken MaxSim index over `<notebooks_dir>/**/*.ipynb`."""

    def __init__(self, root_dir: Path | str, *, notebooks_dir: str = "notebooks") -> None:
        self.root_dir = Path(root_dir).resolve()
        self.notebooks_dir = notebooks_dir
        self.index_file = self.root_dir / ".litlib_index" / "index.json"
        self.entries: dict[str, IndexedEntry] = {}
        self._loaded_version: int = INDEX_SCHEMA_VERSION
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

    def _build_entry(self, nb_path: Path) -> IndexedEntry:
        nb_path = nb_path.resolve()
        call_name = call_name_from_path(nb_path, self.root_dir, self.notebooks_dir)
        try:
            rel_path = nb_path.relative_to(self.root_dir).as_posix()
        except ValueError:
            rel_path = nb_path.as_posix()
        raw_bytes = nb_path.read_bytes()
        chash = hashlib.sha256(raw_bytes).hexdigest()[:16]
        nb = read_notebook(nb_path)
        parsed_in, ret_type = extract_notebook_signature(nb)
        sig = parsed_in.signature_str() if parsed_in else "()"
        if ret_type:
            sig = f"{sig} -> {ret_type}"

        md_notes: list[str] = []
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
                md_notes.append(src)
                notes.append(src)
            elif mtype == "prompt":
                # Keep user prompt intent searchable too (without using prompts as the human description lead)
                notes.append(src)

        return IndexedEntry(
            call_name=call_name,
            rel_path=rel_path,
            signature=sig,
            lead=_first_lead_line(md_notes),
            content_hash=chash,
            name_tokens=_subtokenize(f"{call_name} {sig}"),
            note_tokens=_subtokenize("\n".join(notes)),
            code_tokens=_subtokenize("\n".join(codes)),
            updated_at=time.time(),
        )

    def index_notebook(self, nb_path: Path, *, force: bool = False) -> IndexedEntry:
        nb_path = nb_path.resolve()
        call_name = call_name_from_path(nb_path, self.root_dir, self.notebooks_dir)
        raw_bytes = nb_path.read_bytes()
        chash = hashlib.sha256(raw_bytes).hexdigest()[:16]
        existing = self.entries.get(call_name)
        if not force and existing is not None and existing.content_hash == chash:
            return existing
        entry = self._build_entry(nb_path)
        self.entries[call_name] = entry
        self._save_disk()
        return entry

    def refresh(self, *, force: bool = False) -> int:
        if getattr(self, "_loaded_version", None) != INDEX_SCHEMA_VERSION:
            self.entries = {}
            self._loaded_version = INDEX_SCHEMA_VERSION
            force = True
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
        extra_entries: list[IndexedEntry] | None = None,
    ) -> SearchResults:
        if refresh:
            self.refresh()
        clean_prefix = prefix.strip().lstrip("$!").strip(".")
        if clean_prefix and any(seg.startswith("_") for seg in clean_prefix.split(".")):
            # Opt-in search inside an explicitly named `_`-prefixed namespace (e.g. `$_litlib."..."`, `$_archive."..."`)
            # without polluting the public index cache.
            by_name: dict[str, IndexedEntry] = {}
            for e in extra_entries or ():
                if e.call_name == clean_prefix or e.call_name.startswith(clean_prefix + "."):
                    by_name[e.call_name] = e
            for p in iter_prefix_notebooks(self.root_dir, clean_prefix, self.notebooks_dir):
                try:
                    e = self._build_entry(p)
                    by_name[e.call_name] = e
                except Exception:
                    continue
            docs = list(by_name.values())
        else:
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
        doc_tf_maps: dict[str, tuple[list[str], Counter[str], Counter[str], Counter[str], int]] = {}
        total_len = 0
        for e in docs:
            if clean_prefix and e.call_name.startswith(clean_prefix + "."):
                scoped_name = e.call_name[len(clean_prefix) + 1 :]
                eff_name_tokens = _subtokenize(f"{scoped_name} {e.signature}")
            else:
                eff_name_tokens = e.name_tokens
            c_name = Counter(eff_name_tokens)
            c_note = Counter(e.note_tokens)
            c_code = Counter(e.code_tokens)
            all_terms = set(c_name) | set(c_note) | set(c_code)
            for t in all_terms:
                df[t] += 1
            dlen = len(eff_name_tokens) + len(e.note_tokens) + len(e.code_tokens)
            total_len += dlen
            doc_tf_maps[e.call_name] = (eff_name_tokens, c_name, c_note, c_code, max(1, dlen))

        avg_dl = max(1.0, total_len / n_docs)
        k1, b = 1.2, 0.75
        bm25_scores: dict[str, float] = {}
        maxsim_scores: dict[str, float] = {}
        peak_name_scores: dict[str, float] = {}

        for e in docs:
            eff_name_tokens, c_name, c_note, c_code, dlen = doc_tf_maps[e.call_name]
            b_score = 0.0
            for qt in q_tokens:
                tf = 3.0 * c_name.get(qt, 0) + 2.0 * c_note.get(qt, 0) + 1.0 * c_code.get(qt, 0)
                if tf <= 0:
                    continue
                idf = math.log(1.0 + (n_docs - df.get(qt, 0) + 0.5) / (df.get(qt, 0) + 0.5))
                b_score += idf * ((tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dlen / avg_dl)))
            bm25_scores[e.call_name] = b_score

            # 2. Subtoken late-interaction MaxSim (prioritizing name + notes; code weighted lower so local vars like `out` don't match `outer`)
            name_sim = _subtoken_maxsim(q_tokens, eff_name_tokens)
            note_sim = _subtoken_maxsim(q_tokens, e.note_tokens)
            code_sim = _subtoken_maxsim(q_tokens, e.code_tokens)
            maxsim_scores[e.call_name] = max(name_sim, 0.9 * note_sim, 0.6 * code_sim)
            leaf_tokens = _subtokenize(e.call_name.rsplit(".", 1)[-1])
            peak_name_scores[e.call_name] = _peak_name_sim(q_tokens, leaf_tokens)

        # 3. Combine MaxSim (name > notes > code) with bounded BM25 boost + relative tail pruning
        top_ms = max(maxsim_scores.values(), default=0.0)

        ranked: list[SearchHit] = []
        for e in docs:
            bs = bm25_scores[e.call_name]
            ms = maxsim_scores[e.call_name]
            if bs <= 0.0 and ms < 0.35 and peak_name_scores[e.call_name] < 0.85:
                continue
            if top_ms >= 0.75 and ms < 0.55 * top_ms:
                continue
            fused = ms + (0.25 * (bs / (bs + 1.0)) if bs > 0 else 0.0)
            ranked.append(SearchHit(e.call_name, e.rel_path, e.signature, e.lead, round(fused, 5), round(bs, 4), round(ms, 4)))

        ranked.sort(key=lambda h: (-h.score, -h.maxsim_score, h.call_name))
        return SearchResults(query, ranked[:top_k], prefix=clean_prefix, link_fn=link_fn)

__all__ = ['NotebookIndex']
