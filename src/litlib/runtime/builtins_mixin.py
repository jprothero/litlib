# Auto-exported by litlib from notebooks/litlib/runtime/builtins_mixin.ipynb — do not edit by hand

"""Built-in `$_litlib.*` command dispatcher, IPython `$`/`$.`/`$_litlib.` completer, and `aextract`/`amove` refactoring mixin."""

from __future__ import annotations

from ..docs.html_site import build_docs, preview_docs
from ..docs.spec import sync_spec_file
from ..exporter.export_namespace import export_namespace
from ..index.scoring import IndexedEntry, _subtokenize
from ..publisher.publish_namespace import publish_namespace
from ..resolver.archive import archive_notebooks, restore_notebooks
from ..resolver.codec import clean_notebook_file, messages_to_notebook, write_notebook
from ..resolver.compiler import compile_notebook
from ..resolver.move import move_notebooks, rewrite_call_refs
from ..resolver.paths import call_name_from_path, iter_notebooks, iter_prefix_notebooks, resolve_notebook_path, resolve_relative_prefix
from ..transform.parsers import parse_inputs_cell, parse_inputs_spec, parse_return_line
from .bridge import _COMPLETER_DOLLAR_RE, _LitlibMessage, _LitlibResult, _run_now

from pathlib import Path
from typing import Any

class _BuiltinsMixin:
    def complete_dollar(self, text_until_cursor: str) -> tuple[str, list[tuple[str, str]]] | None:
        """Return `(matched_fragment, [(text, kind), ...])` for `$` / `$!` / `$ns.` / `$.` Tab completion, or `None`."""
        m = _COMPLETER_DOLLAR_RE.search(text_until_cursor)
        if not m:
            return None
        typed = m.group(1) or ""
        try:
            self.index.refresh()
        except Exception:
            pass

        prefix_ns: str | None = None
        if typed.startswith("."):
            last_dot = typed.rfind(".")
            frag = typed[last_dot + 1 :]
            raw_prefix = typed[:last_dot] if (last_dot > 0 and typed[last_dot - 1] != ".") else typed[: last_dot + 1]
            try:
                prefix_ns = resolve_relative_prefix(
                    raw_prefix,
                    self.root_dir,
                    notebooks_dir=self.config.notebooks_dir,
                    current_dialog=self._active_dialog_path(),
                )
            except ValueError:
                return frag, []
        elif "." in typed:
            prefix_ns, _, frag = typed.rpartition(".")
        else:
            frag = typed
            prefix_ns = ""

        seen: dict[str, str] = {}
        if prefix_ns:
            dot_prefix = prefix_ns + "."
            if any(seg.startswith("_") for seg in prefix_ns.split(".")):
                candidate_names = [
                    call_name_from_path(p, self.root_dir, self.config.notebooks_dir)
                    for p in iter_prefix_notebooks(self.root_dir, prefix_ns, self.config.notebooks_dir)
                ]
                if prefix_ns == "_litlib":
                    candidate_names.extend(f"_litlib.{k}" for k in self._BUILTIN_LITLIB_SPECS)
            else:
                candidate_names = list(self.index.entries)
            for cname in candidate_names:
                if not cname.startswith(dot_prefix):
                    continue
                rest = cname[len(dot_prefix) :]
                if "." in rest:
                    seg = rest.split(".", 1)[0] + "."
                    seen.setdefault(seg, "module")
                else:
                    seen[rest] = "function"
        else:
            for cname in self.index.entries:
                if "." in cname:
                    seg = cname.split(".", 1)[0] + "."
                    seen.setdefault(seg, "module")
                else:
                    seen[cname] = "function"

        matches = sorted(
            ((seg, kind) for seg, kind in seen.items() if seg.startswith(frag)),
            key=lambda kv: (0 if kv[1] == "function" else 1, kv[0]),
        )
        return frag, matches

    def register_completer(self) -> None:
        """Register an IPython custom Tab-completion matcher for `$` / `$!` / `$ns.` sub-notebook names."""
        completer = getattr(self.ip, "Completer", None)
        if completer is None or not hasattr(completer, "custom_matchers"):
            return
        try:
            from IPython.core.completer import SimpleCompletion, completion_matcher
        except Exception:
            return

        # Remove any stale litlib matcher left over from an earlier reload
        completer.custom_matchers[:] = [
            fn for fn in completer.custom_matchers if getattr(fn, "__name__", "") != "_litlib_dollar_matcher"
        ]

        @completion_matcher(api_version=2)
        def _litlib_dollar_matcher(context: Any) -> dict[str, Any]:
            before = getattr(context, "text_until_cursor", "") or ""
            res = self.complete_dollar(before)
            if res is None:
                return {"completions": [], "suppress": False}
            frag, items = res
            return {
                "completions": [SimpleCompletion(text=seg, type=kind) for seg, kind in items],
                "matched_fragment": frag,
                "suppress": True,
                "ordered": True,
            }

        completer.custom_matchers.append(_litlib_dollar_matcher)
        self._completer_matcher = _litlib_dollar_matcher

        # IPython's `suppress=True` only suppresses competing matchers when completions are non-empty,
        # so wrap `_complete` cleanly to return zero noise when `$ns.` has 0 matching notebooks!
        orig_complete = getattr(completer, "_litlib_orig_complete", None) or getattr(completer, "_complete", None)
        if callable(orig_complete):
            completer._litlib_orig_complete = orig_complete

            def _litlib_wrapped_complete(*, cursor_line: int, cursor_pos: int | None, line_buffer: str | None = None, text: str | None = None, full_text: str | None = None) -> Any:
                buf = line_buffer
                if not buf and full_text:
                    lines = full_text.split("\n")
                    buf = lines[cursor_line] if 0 <= cursor_line < len(lines) else ""
                if buf is None:
                    buf = text or ""
                pos = len(buf) if cursor_pos is None else cursor_pos
                res = self.complete_dollar(buf[:pos])
                if res is not None and not res[1]:
                    completer.matches = []
                    return {}
                return orig_complete(
                    cursor_line=cursor_line,
                    cursor_pos=cursor_pos,
                    line_buffer=line_buffer,
                    text=text,
                    full_text=full_text,
                )

            completer._complete = _litlib_wrapped_complete

    def unregister_completer(self) -> None:
        completer = getattr(self.ip, "Completer", None)
        if completer is None or not hasattr(completer, "custom_matchers"):
            return
        completer.custom_matchers[:] = [
            fn for fn in completer.custom_matchers if getattr(fn, "__name__", "") != "_litlib_dollar_matcher"
        ]
        orig_complete = getattr(completer, "_litlib_orig_complete", None)
        if callable(orig_complete):
            completer._complete = orig_complete
            try:
                delattr(completer, "_litlib_orig_complete")
            except Exception:
                pass
        self._completer_matcher = None

    _BUILTIN_LITLIB_SPECS: dict[str, tuple[str, str]] = {
        "search": ("(query: str, prefix: str = '', top_k: int = 6)", "Search sub-notebooks under notebooks/ by intent or prefix."),
        "read": ("(name: str)", "Read a sub-notebook as clean Markdown (notes, signature, exported & scratch code)."),
        "extract": ("(name: str, msg_ids: list[str] | str, inputs: str = '', return_expr: str = '', return_type: str = '', assign: str = '', note: str = '')", "Atomically extract dialog cells into a compiled $name(...) sub-notebook."),
        "mv": ("(src: str, dst: str, dry_run: bool = False, force: bool = False)", "Move/rename a sub-notebook or folder, rewriting $ callers and refreshing the index."),
        "archive": ("(patterns: list[str] | str, restore: bool = False, dry_run: bool = False, force: bool = False)", "Archive matching notebooks into notebooks/_archive/ (or restore=True to bring back)."),
        "clean": ("(paths: list[str] | None = None)", "Strip volatile outputs/metadata from notebooks while preserving SolveIt & litlib metadata."),
        "export": ("(namespace: str, out_dir: str = '.', force: bool = False, dry_run: bool = False, verbose: bool = False)", "Export notebooks/<namespace>/ into a standalone zero-litlib Python package (relative paths resolve from workspace root)."),
        "docs": ("(namespace: str = '*', out_dir: str | None = None, spec_out: str | None = None, check: bool = False, item: str | None = None, build: bool = False)", "Render clean Markdown docs in SolveIt, emit fastship (ship.fast.ai) docs + llms.txt, or sync/check spec (default '*' for all notebooks)."),
        "publish": ("(namespace: str, out_dir: str = '.', with_docs: bool = True, pypi: bool = False, run_tests: bool = False, create_repo: str | None = None, force: bool = False, dry_run: bool = False, verbose: bool = False)", "Export package + build docs + optional pytest gate + CI/PyPI/Pages workflows + GitHub repo."),
    }

    @classmethod
    def _builtin_litlib_entries(cls) -> list[IndexedEntry]:
        entries: list[IndexedEntry] = []
        for cmd, (sig, desc) in cls._BUILTIN_LITLIB_SPECS.items():
            cname = f"_litlib.{cmd}"
            entries.append(
                IndexedEntry(
                    call_name=cname,
                    rel_path=f"builtin/{cmd}",
                    signature=sig,
                    lead=desc,
                    content_hash="builtin",
                    name_tokens=_subtokenize(f"{cname} {sig}"),
                    note_tokens=_subtokenize(desc),
                    code_tokens=[],
                    updated_at=0.0,
                )
            )
        return entries

    def _resolve_workspace_path(self, p: Path | str) -> Path:
        """Resolve relative `$_litlib.*` paths against `self.root_dir` (not an open notebook subfolder cwd)."""
        path = Path(p)
        return path.resolve() if path.is_absolute() else (self.root_dir / path).resolve()

    def _run_builtin_litlib_sync(self, cmd: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:

        if cmd == "search":
            return self.search(*args, **kwargs)
        if cmd == "read":
            return self.read(*args, **kwargs)
        if cmd == "archive":
            pats = args[0] if args else kwargs.pop("patterns")
            rest_args = args[1:]
            pat_list = [pats] if isinstance(pats, str) else list(pats)
            restore = bool(kwargs.pop("restore", rest_args[0] if len(rest_args) > 0 else False))
            dry_run = bool(kwargs.pop("dry_run", rest_args[1] if len(rest_args) > 1 else False))
            force = bool(kwargs.pop("force", rest_args[2] if len(rest_args) > 2 else False))
            verbose = bool(kwargs.pop("verbose", False))
            fn = restore_notebooks if restore else archive_notebooks
            res = fn(self.root_dir, pat_list, notebooks_dir=self.config.notebooks_dir, dry_run=dry_run, force=force)
            if not dry_run and (res.get("moved") or res.get("restored")):
                self.index.refresh()
            n_items = len(res.get("restored" if restore else "moved") or [])
            verb = ("Would restore" if dry_run else "Restored") if restore else ("Would archive" if dry_run else "Archived")
            return _LitlibResult(res, f"{verb} {n_items} notebook(s).", verbose=verbose)
        if cmd == "clean":
            paths = args[0] if args else kwargs.get("paths")
            verbose = bool(kwargs.get("verbose", False))
            if paths:
                path_list = [paths] if isinstance(paths, (str, Path)) else list(paths)
                targets = [self._resolve_workspace_path(p) for p in path_list]
            else:
                targets = iter_notebooks(self.root_dir, self.config.notebooks_dir)
            cleaned = sum(1 for p in targets if p.is_file() and clean_notebook_file(p))
            res = {"cleaned": cleaned, "total": len(targets)}
            return _LitlibResult(res, f"Cleaned {cleaned}/{len(targets)} notebook(s).", verbose=verbose)
        if cmd == "export":
            ns = args[0] if args else kwargs.pop("namespace")
            raw_out = args[1] if len(args) > 1 else kwargs.pop("out_dir", ".")
            verbose = bool(kwargs.pop("verbose", False))
            out_path = self._resolve_workspace_path(raw_out)
            rest = args[2:]
            res = export_namespace(self.root_dir, ns, out_path, *rest, notebooks_dir=self.config.notebooks_dir, **kwargs)
            if not res.get("dry_run"):
                src_dir = self.ensure_src_on_path(res["out_dir"])
                if src_dir is not None:
                    res["importable_from"] = str(src_dir)
            pkg = res["package"]
            n_total = len(res.get("written") or []) + len(res.get("unchanged") or [])
            n_written = len(res.get("written") or [])
            try:
                rel_pkg = (Path(res["out_dir"]) / "src" / pkg).resolve().relative_to(self.root_dir.resolve()).as_posix() + "/"
            except ValueError:
                rel_pkg = f"{res['out_dir']}/src/{pkg}/"
            if res.get("dry_run"):
                summary = f"Would export {pkg} -> {rel_pkg} ({n_total} file{'s' if n_total != 1 else ''})"
            elif n_written == 0:
                summary = f"{pkg} is up to date -> {rel_pkg} ({n_total} file{'s' if n_total != 1 else ''}, importable now)"
            else:
                summary = f"Exported {pkg} -> {rel_pkg} ({n_written} file{'s' if n_written != 1 else ''}, importable now)"
            return _LitlibResult(res, summary, verbose=verbose)
        if cmd == "docs":
            ns = args[0] if args else kwargs.pop("namespace", "*")
            out_dir = args[1] if len(args) > 1 else kwargs.pop("out_dir", None)
            spec_out = args[2] if len(args) > 2 else kwargs.pop("spec_out", None)
            check = bool(args[3] if len(args) > 3 else kwargs.pop("check", False))
            item = kwargs.pop("item", None)
            build_site = bool(kwargs.pop("build", False))
            resolved_spec = self._resolve_workspace_path(spec_out) if spec_out is not None else None
            if out_dir is not None:
                return build_docs(
                    self.root_dir,
                    ns,
                    self._resolve_workspace_path(out_dir),
                    notebooks_dir=self.config.notebooks_dir,
                    spec_out=resolved_spec,
                    check_spec=check,
                    build_site=build_site,
                )
            if resolved_spec is not None:
                return sync_spec_file(
                    self.root_dir, ns, resolved_spec, notebooks_dir=self.config.notebooks_dir, check=check
                )
            return preview_docs(self.root_dir, ns, notebooks_dir=self.config.notebooks_dir, item=item)
        if cmd == "publish":
            ns = args[0] if args else kwargs.pop("namespace")
            raw_out = args[1] if len(args) > 1 else kwargs.pop("out_dir", ".")
            verbose = bool(kwargs.pop("verbose", False))
            out_path = self._resolve_workspace_path(raw_out)
            rest = args[2:]
            res = publish_namespace(self.root_dir, ns, out_path, *rest, notebooks_dir=self.config.notebooks_dir, **kwargs)
            if not res.get("dry_run"):
                src_dir = self.ensure_src_on_path(res["out_dir"])
                if src_dir is not None:
                    res["importable_from"] = str(src_dir)
            pkg = res["package"]
            n_exp = len((res.get("export") or {}).get("written") or []) + len((res.get("export") or {}).get("unchanged") or [])
            verb = "Would publish" if res.get("dry_run") else "Published"
            extras = [f"{n_exp} file{'s' if n_exp != 1 else ''}"]
            if res.get("docs"):
                extras.append(f"{res['docs']['pages']} doc pages")
            return _LitlibResult(res, f"{verb} {pkg} -> {res['out_dir']} ({', '.join(extras)})", verbose=verbose)
        if cmd == "mv":
            src_arg = args[0] if args else kwargs.pop("src")
            dst_arg = args[1] if len(args) > 1 else kwargs.pop("dst")
            dry_run = bool(kwargs.pop("dry_run", args[2] if len(args) > 2 else False))
            force = bool(kwargs.pop("force", args[3] if len(args) > 3 else False))
            res = move_notebooks(
                self.root_dir,
                src_arg,
                dst_arg,
                notebooks_dir=self.config.notebooks_dir,
                dry_run=dry_run,
                force=force,
            )
            if not dry_run and res["moved"]:
                self.index.refresh()
            return res
        if cmd in ("extract", "mv"):
            fn = self.aextract if cmd == "extract" else self.amove
            return _run_now(fn(*args, **kwargs))
        raise KeyError(f"Unknown built-in command: $_litlib.{cmd}")

    async def _arun_builtin_litlib(self, cmd: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        if cmd == "search":
            return await self.asearch(*args, **kwargs)
        if cmd == "extract":
            return await self.aextract(*args, **kwargs)
        if cmd == "mv":
            return await self.amove(*args, **kwargs)
        return self._run_builtin_litlib_sync(cmd, args, kwargs)

    async def aextract(
        self,
        name: str,
        msg_ids: list[str] | str,
        *,
        inputs: str = "",
        return_expr: str = "",
        return_type: str = "",
        assign: str = "",
        call_args: str = "",
        note: str = "",
        replace: bool = True,
        overwrite: bool = False,
    ) -> str:
        """Extract existing dialog messages into a git-clean compiled sub-notebook and replace them with `$name(...)`.

        Validates syntax and compiles BEFORE touching the current dialog, so errors never delete user cells.
        """
        if not self.dh.available:
            raise RuntimeError("litlib_extract requires SolveIt's dialoghelper to read/update dialog messages.")

        raw_ids = [s.strip() for s in (msg_ids.split(",") if isinstance(msg_ids, str) else msg_ids) if str(s).strip()]
        if not raw_ids:
            raise ValueError("litlib_extract: `msg_ids` must contain at least one message id.")

        nb_path, call_name = resolve_notebook_path(
            name,
            self.root_dir,
            notebooks_dir=self.config.notebooks_dir,
            current_dialog=self._active_dialog_path(),
        )
        if nb_path.is_file() and not overwrite:
            raise FileExistsError(
                f"Sub-notebook `${call_name}` already exists; pass `overwrite=True` or edit it with `$!{call_name}(...)`."
            )

        all_msgs = await self.dh.find_msgs()
        by_id = {str(m.get("id") or ""): m for m in all_msgs if m.get("id")}
        missing = [mid for mid in raw_ids if mid not in by_id]
        if missing:
            raise ValueError(f"litlib_extract: message id(s) not found in current dialog: {', '.join(missing)}")

        # Preserve natural dialog order for the selected messages
        wanted = set(raw_ids)
        ordered_msgs = [m for m in all_msgs if str(m.get("id") or "") in wanted]
        ordered_ids = [str(m["id"]) for m in ordered_msgs]

        # Build clean sub-notebook message list
        nb_msgs: list[dict[str, Any]] = []
        if note.strip():
            nb_msgs.append({"msg_type": "note", "content": note.strip()})
        has_return = False
        for m in ordered_msgs:
            content = str(m.get("content") or "")
            if m.get("msg_type", "code") == "code":
                for ln in content.splitlines():
                    if parse_return_line(ln) is not None:
                        has_return = True
                        break
            nb_msgs.append(dict(m))

        clean_ret_type = return_type.strip()
        if not has_return:
            ret_expr = return_expr.strip() or "None"
            ret_line = f"%return {ret_expr} -> {clean_ret_type}" if clean_ret_type else f"%return {ret_expr}"
            nb_msgs.append({"msg_type": "code", "content": ret_line})

        clean_inputs = inputs.strip()
        parsed_in = parse_inputs_spec(clean_inputs, style="meta")
        has_explicit_inputs = any(
            m.get("msg_type", "code") == "code" and parse_inputs_cell(str(m.get("content") or "")) is not None
            for m in nb_msgs
        )
        if not has_explicit_inputs and clean_inputs and any(bool(p.annotation) for p in parsed_in.params):
            insert_at = 0
            while insert_at < len(nb_msgs) and nb_msgs[insert_at].get("msg_type") == "note":
                insert_at += 1
            nb_msgs.insert(insert_at, {"msg_type": "code", "content": f"# inputs: {clean_inputs}".rstrip()})

        # Validate & compile BEFORE mutating the dialog (rolling back `nb_path` on any SyntaxError)
        prev_bytes = nb_path.read_bytes() if nb_path.is_file() else None
        nb = messages_to_notebook(nb_msgs, inputs_spec=clean_inputs)
        write_notebook(nb, nb_path)
        try:
            compile_notebook(nb_path, self.root_dir, notebooks_dir=self.config.notebooks_dir, force=True)
        except Exception:
            if prev_bytes is not None:
                nb_path.write_bytes(prev_bytes)
            else:
                nb_path.unlink(missing_ok=True)
            raise
        self.index.index_notebook(nb_path, force=True)

        args_part = call_args.strip() if call_args.strip() else ", ".join(p.name for p in parsed_in.params)
        call_expr = f"${call_name}({args_part})"
        call_line = f"{assign.strip()} = {call_expr}" if assign.strip() else call_expr
        sig_disp = parsed_in.signature_str() + (f" -> {clean_ret_type}" if clean_ret_type else "")

        if replace:
            await self.dh.add_msg(call_line, msg_type="code", msgid=ordered_ids[0], position="before")
            await self.dh.del_msgs(ordered_ids)
            return _LitlibMessage(f"Extracted {len(ordered_ids)} cell(s) -> `${call_name}{sig_disp}` and replaced with `{call_line}`.")
        return _LitlibMessage(f"Extracted {len(ordered_ids)} cell(s) -> `${call_name}{sig_disp}` (call with `{call_line}`).")

    async def amove(
        self,
        src: str,
        dst: str,
        *,
        dry_run: bool = False,
        force: bool = False,
    ) -> str:
        """Move/rename a notebook or folder under `notebooks/`, updating the live dialog via dialoghelper."""

        cur_dlg_str = self._current_dialog_path()
        cur_dlg_path = Path(cur_dlg_str).resolve() if cur_dlg_str else None
        skip_paths = {cur_dlg_path} if (cur_dlg_path and self.dh.available) else None

        res = move_notebooks(
            self.root_dir,
            src,
            dst,
            notebooks_dir=self.config.notebooks_dir,
            dry_run=dry_run,
            force=force,
            skip_paths=skip_paths,
        )

        rename_map: dict[str, str] = res.get("rename_map") or {}
        prefix_map: dict[str, str] = res.get("prefix_map") or {}
        live_updated: list[str] = []
        if (rename_map or prefix_map) and self.dh.available:
            msgs = await self.dh.find_msgs()
            for m in msgs:
                if m.get("msg_type") != "code" or m.get("skipped"):
                    continue
                mid = m.get("id")
                old_text = str(m.get("content") or "")
                if not mid or "$" not in old_text:
                    continue
                new_text = rewrite_call_refs(
                    old_text,
                    rename_map,
                    self.root_dir,
                    notebooks_dir=self.config.notebooks_dir,
                    current_dialog=cur_dlg_path,
                    prefix_map=prefix_map,
                )
                if new_text != old_text:
                    live_updated.append(mid)
                    if not dry_run:
                        await self.dh.update_msg(mid, content=new_text)

        if not dry_run and res["moved"]:
            self.index.refresh()

        lines: list[str] = []
        verb = "Would move" if dry_run else "Moved"
        for item in res["moved"]:
            lines.append(f"  {item['src']} -> {item['dst']} (${item['old_call_name']} -> ${item['new_call_name']})")
        for c in res["updated_callers"]:
            c_verb = "Would update" if dry_run else "Updated"
            lines.append(f"  {c_verb} caller: {c}")
        if live_updated:
            c_verb = "Would update" if dry_run else "Updated"
            lines.append(f"  {c_verb} {len(live_updated)} cell(s) in current dialog live via dialoghelper")
        for b in res["blocked"]:
            lines.append(f"  Skipped {b} (already exists; pass force=True to overwrite)")
        lines.append(f"{verb} {len(res['moved'])} notebook(s).")
        return _LitlibMessage("\n".join(lines))

__all__ = ['_BuiltinsMixin']
