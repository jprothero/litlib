# Auto-exported by litlib from notebooks/litlib/runtime/LitlibRuntime.ipynb — do not edit by hand

"""Core SolveIt inline sub-notebook runtime (`LitlibRuntime`) composing bridge, typing, AI scratchpad, frames, and `$_litlib.*` mixins."""

from __future__ import annotations

from ..config.LitlibConfig import LitlibConfig
from ..config.workspace import detect_workspace_root, load_config, save_config
from ..index.NotebookIndex import NotebookIndex
from ..index.reader import read_subnotebook_markdown
from ..index.scoring import SearchResults
from ..resolver.codec import notebook_to_messages, read_notebook
from ..resolver.compiler import compile_notebook, load_compiled_entry
from ..resolver.paths import resolve_notebook_path, resolve_relative_prefix
from ..transform.parsers import parse_inputs_spec
from .ai_scratch_mixin import _AIScratchMixin
from .bridge import ActiveFrame, DialogHelperBridge, _LitlibCard, _LitlibPause, _LitlibPendingUnfold
from .builtins_mixin import _BuiltinsMixin
from .frames_mixin import _FramesMixin
from .typing_mixin import _TypingMixin

import asyncio
import importlib
import json
import os
import re
import sys
import traceback
from pathlib import Path
from typing import Any

class LitlibRuntime(_TypingMixin, _AIScratchMixin, _BuiltinsMixin, _FramesMixin):
    """Core SolveIt inline runtime bound as `__litlib__` in the IPython kernel."""

    def __init__(
        self,
        *,
        root_dir: Path | str | None = None,
        ip: Any | None = None,
        dialoghelper: Any | None = None,
        config: LitlibConfig | None = None,
    ) -> None:
        self.root_dir = detect_workspace_root(root_dir)
        self.config = config or load_config(self.root_dir)
        self.ip = ip
        self.dh = DialogHelperBridge(dialoghelper)
        self.index = NotebookIndex(self.root_dir, notebooks_dir=self.config.notebooks_dir)
        self._baseline_keys: set[str] = set()
        self._frame_stack: list[ActiveFrame] = []
        self._call_depth: int = 0
        self._pending_post_run: list[Any] = []
        self._post_run_registered: bool = False
        self._pause_exc_registered: bool = False
        self._completer_matcher: Any = None
        self._post_task: Any = None
        # One-shot return memo for auto-replayed caller cells (`(caller_msgid, call_name) -> return_value`)
        # so replaying `%return $!step2()` or `a = $!step1()\nb = $step2(a)` returns the just-emitted value without looping.
        self._replay_return_values: dict[tuple[str, str], Any] = {}
        self.ensure_src_on_path()
        if self.ip is not None:
            self.snapshot_baseline_ns()

    def ensure_src_on_path(self, out_dir: Path | str | None = None) -> Path | None:
        """Add `<dir>/src` to `sys.path` when it exists and invalidate import caches so exported packages import immediately."""
        base = Path(out_dir).resolve() if out_dir is not None else self.root_dir
        src_dir = base / "src"
        if not src_dir.is_dir():
            return None
        src_str = str(src_dir)
        norm = os.path.normcase(src_str)
        existing = {os.path.normcase(os.path.abspath(p)) for p in sys.path if p}
        if norm not in existing:
            sys.path.insert(0, src_str)
        importlib.invalidate_caches()
        return src_dir

    def _format_isolated_scope_hint(self, evalue: NameError) -> str | None:
        """If a `NameError` inside an active inline frame references a parent-scope variable, return an actionable hint."""
        if not self._frame_stack:
            return None
        name = getattr(evalue, "name", None)
        if not name:
            m = re.search(r"name '([^']+)' is not defined", str(evalue))
            name = m.group(1) if m else None
        if not name or not any(name in f.saved_ns for f in self._frame_stack):
            return None
        return (
            f"litlib isolated scope: `{name}` exists in the parent scope, "
            f"but sub-notebooks cannot read parent globals. "
            f"Run `%arg {name}` (or `%arg {name}: Type`) to pull it in as a parameter, "
            f"or define `{name}` inside this sub-notebook."
        )

    def _handle_custom_exc(
        self,
        shell: Any,
        etype: type[BaseException],
        evalue: BaseException,
        tb: Any,
        tb_offset: int | None = None,
    ) -> None:
        if issubclass(etype, _LitlibPause):
            return None
        if issubclass(etype, NameError) and isinstance(evalue, NameError):
            hint = self._format_isolated_scope_hint(evalue)
            if hint and hasattr(evalue, "add_note"):
                notes = getattr(evalue, "__notes__", ()) or ()
                if hint not in notes:
                    evalue.add_note(hint)
        show_tb = getattr(shell, "showtraceback", None)
        if callable(show_tb):
            show_tb((etype, evalue, tb), tb_offset=tb_offset)
        else:
            raise evalue
        return None

    def register_pause_handler(self) -> None:
        """Install IPython custom exception handlers for silent `_LitlibPause` and isolated-scope `NameError` hints."""
        if self.ip is None or self._pause_exc_registered:
            return
        set_exc = getattr(self.ip, "set_custom_exc", None)
        if callable(set_exc):
            set_exc((_LitlibPause, NameError), self._handle_custom_exc)
            self._pause_exc_registered = True

    def snapshot_baseline_ns(self) -> None:
        """Record all pre-existing SolveIt + IPython namespace keys so inline frames preserve them."""
        if self.ip is None:
            return
        self._baseline_keys = set(self.ip.user_ns.keys())
        self._baseline_keys.update({"__litlib__", "litlib_search", "litlib_read", "litlib_extract"})

    def register_post_run_hook(self) -> None:
        if self.ip is None or self._post_run_registered:
            return
        events = getattr(self.ip, "events", None)
        if events is not None and hasattr(events, "register"):
            events.register("post_run_cell", self._on_post_run_cell)
            self._post_run_registered = True

    def _on_post_run_cell(self, _result: Any = None) -> None:
        if not self._pending_post_run:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no kernel loop (plain scripts, unit tests)
            asyncio.run(self.aflush_post_run())
            return
        # Schedule on the kernel's own loop: never block it waiting on a comm reply only it can deliver
        self._post_task = loop.create_task(self.aflush_post_run(delay=0.05))

    async def aflush_post_run(self, delay: float = 0) -> None:
        """Execute queued post-cell UI mutations (collapse/delete) once `%return` has finished displaying."""
        if delay:
            await asyncio.sleep(delay)
        while self._pending_post_run:
            fn = self._pending_post_run.pop(0)
            try:
                await fn()
            except Exception:
                traceback.print_exc()

    def _current_dialog_path(self) -> str | None:
        dlg = os.environ.get("JUPYGATE_KERNEL_PATH")
        if dlg:
            p = Path(dlg)
            if not p.is_absolute():
                env_root = os.environ.get("JUPYGATE_ROOT")
                if env_root:
                    p = (Path(env_root) / p).resolve()
            return str(p)
        cwd = Path.cwd().resolve()
        nb_root = (self.root_dir / self.config.notebooks_dir).resolve()
        try:
            cwd.relative_to(nb_root)
            return str(cwd / "_cwd.ipynb")
        except ValueError:
            return None

    def _active_dialog_path(self) -> str | None:
        """Active notebook path for explicit relative `$.` resolution (innermost unfolded frame, else current dialog)."""
        if self._frame_stack:
            return str(self._frame_stack[-1].nb_path)
        return self._current_dialog_path()

    def _checkpoint_file(self) -> Path:
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", self._current_dialog_path() or "default")
        return self.root_dir / ".litlib_cache" / f"active_frame_{slug}.json"

    def _save_checkpoint(self) -> None:
        cp = self._checkpoint_file()
        if not self._frame_stack:
            if cp.exists():
                cp.unlink()
            return
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text(json.dumps([f.to_checkpoint() for f in self._frame_stack], indent=2), encoding="utf-8")

    def configure(self, *, save: bool = False, **kwargs: Any) -> dict[str, Any]:
        """View or update live settings (`inputs_style`, `notebooks_dir`)."""
        for k, v in kwargs.items():
            if not hasattr(self.config, k):
                raise ValueError(f"Unknown litlib config key: {k!r}")
            setattr(self.config, k, v)
        self.config.validate()
        if "notebooks_dir" in kwargs:
            self.index = NotebookIndex(self.root_dir, notebooks_dir=self.config.notebooks_dir)
        if save:
            save_config(self.config, self.root_dir)
        return self.config.as_dict()

    def _resolve_search_prefix(self, prefix: str) -> str:
        if prefix and prefix.startswith("."):
            return resolve_relative_prefix(
                prefix,
                self.root_dir,
                notebooks_dir=self.config.notebooks_dir,
                current_dialog=self._active_dialog_path(),
            )
        return prefix

    def search(self, query: str, *, prefix: str = "", top_k: int = 6) -> SearchResults:
        eff_prefix = self._resolve_search_prefix(prefix)
        extra = self._builtin_litlib_entries() if eff_prefix == "_litlib" or eff_prefix.startswith("_litlib.") else None
        return self.index.search(
            query,
            prefix=eff_prefix,
            top_k=top_k,
            link_fn=self.dh.dialog_link if self.dh.available else None,
            extra_entries=extra,
        )

    async def asearch(self, query: str, *, prefix: str = "", top_k: int = 6) -> SearchResults:
        """Top-level `$"query"`: like `search()`, but awaits each hit's `dialog_link` before rendering."""
        eff_prefix = self._resolve_search_prefix(prefix)
        extra = self._builtin_litlib_entries() if eff_prefix == "_litlib" or eff_prefix.startswith("_litlib.") else None
        res = self.index.search(query, prefix=eff_prefix, top_k=top_k, extra_entries=extra)
        if not self.dh.available or not res:
            return res
        links = {h.rel_path: await self.dh.adialog_link(h.rel_path) for h in res}
        return SearchResults(query, res.hits, prefix=res.prefix, link_fn=links.get)

    def read(self, name: str) -> str:
        return read_subnotebook_markdown(
            name,
            self.root_dir,
            notebooks_dir=self.config.notebooks_dir,
            current_dialog=self._active_dialog_path(),
        )

    def inputs(self, spec: str = "") -> dict[str, Any]:
        """When a `%inputs` cell is re-executed interactively, bind any missing defaults into `user_ns`."""
        parsed = parse_inputs_spec(spec, style="magic")
        if self.ip is None:
            return {}
        ns = self.ip.user_ns
        bound: dict[str, Any] = {}
        for p in parsed.params:
            if p.name in ns:
                bound[p.name] = ns[p.name]
            elif p.default_expr is not None:
                val = eval(p.default_expr, ns, ns)
                ns[p.name] = val
                bound[p.name] = val
        return bound

    def _extract_crash_locals(self, exc: BaseException, py_path: Path | None) -> dict[str, Any]:
        """Capture crash-time hoisted module symbols + `_litlib_entry` locals (like `%debug`) for live inspection."""
        if py_path is None:
            return {}
        try:
            target = py_path.resolve()
        except Exception:
            return {}
        matched_frame = None
        tb = exc.__traceback__
        while tb is not None:
            fr = tb.tb_frame
            try:
                fpath = Path(fr.f_code.co_filename).resolve()
            except Exception:
                fpath = None
            if fpath == target and fr.f_code.co_name in ("_litlib_entry", "<module>"):
                matched_frame = fr
            tb = tb.tb_next
        if matched_frame is None:
            return {}
        out: dict[str, Any] = {}
        # 1. Hoisted notebook imports, helper functions, and classes from the compiled module globals
        for k, v in (matched_frame.f_globals or {}).items():
            if not isinstance(k, str) or not k.isidentifier():
                continue
            if (k.startswith("__") and k.endswith("__")) or k == "_litlib_entry":
                continue
            if k == "annotations" and getattr(type(v), "__name__", "") == "_Feature":
                continue
            out[k] = v
        # 2. Exact crash-time locals from `_litlib_entry` (rebound inputs + intermediate vars computed before the crash)
        for k, v in (matched_frame.f_locals or {}).items():
            if not isinstance(k, str) or not k.isidentifier():
                continue
            if (k.startswith("__") and k.endswith("__")) or k == "_litlib_entry":
                continue
            out[k] = v
        return out

    def _format_clean_traceback(self, exc: BaseException, call_name: str, nb_path: Path) -> tuple[str, int | None]:
        """Format a concise, notebook-native traceback and return `(clean_tb, failing_code_cell_idx)` (1-based in `nb_path`)."""
        frames = traceback.extract_tb(exc.__traceback__)
        compiled_root = (self.root_dir / ".litlib_cache" / "compiled").resolve()
        runtime_dir = Path(__file__).resolve().parent
        target_nb_resolved = nb_path.resolve()

        def _map_notebook_line(nb_file: Path, compiled_line: str) -> tuple[str, str, int | None]:
            """Map a compiled source line back to `(location_label, original_nb_line, 1-based code_cell_idx)` in `nb_file`."""
            target = compiled_line.strip()
            if not nb_file.is_file() or not target:
                return "", target, None
            try:
                msgs = notebook_to_messages(read_notebook(nb_file))
            except Exception:
                return "", target, None
            code_cells = [str(m.get("content") or "") for m in msgs if m.get("msg_type", "code") == "code"]
            alt_ret = ("%return " + target[len("return ") :]).strip() if target.startswith("return ") else None
            multi = len(code_cells) > 1
            for c_idx, cell_src in enumerate(code_cells, 1):
                for l_idx, raw_ln in enumerate(cell_src.splitlines(), 1):
                    s_ln = raw_ln.strip()
                    if s_ln == target or (alt_ret is not None and s_ln.startswith(alt_ret)):
                        loc = f"cell {c_idx}, line {l_idx}" if multi else f"line {l_idx}"
                        return loc, s_ln, c_idx
            return "", alt_ret or target, None

        out_lines: list[str] = []
        failing_cell_idx: int | None = None
        for fs in frames:
            try:
                fpath = Path(fs.filename).resolve()
            except Exception:
                fpath = None
            # Hide internal litlib runtime frames (`LitlibRuntime.py`, `frames_mixin.py`, etc.)
            if fpath is not None and (fpath.parent == runtime_dir or fpath.name == "LitlibRuntime.py"):
                continue
            src_line = (fs.line or "").strip()
            mapped_nb: tuple[str, Path] | None = None
            if fpath is not None:
                try:
                    rel = fpath.relative_to(compiled_root)
                    cname = ".".join(rel.with_suffix("").parts)
                    mapped_nb = (cname, self.root_dir / self.config.notebooks_dir / rel.with_suffix(".ipynb"))
                except ValueError:
                    pass
            if mapped_nb is not None:
                cname, mapped_path = mapped_nb
                loc, orig_line, c_idx = _map_notebook_line(mapped_path, src_line)
                if c_idx is not None and mapped_path.resolve() == target_nb_resolved:
                    failing_cell_idx = c_idx
                fn_part = f" in {fs.name}" if fs.name not in ("_litlib_entry", "<module>") else ""
                loc_part = f", {loc}" if loc else f", line {fs.lineno}"
                out_lines.append(f"in ${cname}{loc_part}{fn_part}:")
                if orig_line:
                    out_lines.append(f"  {orig_line}")
            else:
                out_lines.append(f'File "{fs.filename}", line {fs.lineno}, in {fs.name}:')
                if src_line:
                    out_lines.append(f"  {src_line}")
        return "\n".join(out_lines), failing_cell_idx

    def call(
        self,
        name: str,
        *args: Any,
        _edit: bool = False,
        _assign: str | None = None,
        _arg_names: tuple[str, ...] = (),
        _kw_literals: tuple[str, ...] = (),
        _arg_types: tuple[str, ...] = (),
        _kw_types: dict[str, str] | None = None,
        _return_type: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Execute `$name(...)` via its compiled module; raise `_LitlibPendingUnfold` when it must unfold inline.

        Never touches `dialoghelper` (compiled modules call this synchronously); top-level `acall()` performs the unfold.
        """
        nb_path, call_name = resolve_notebook_path(
            name,
            self.root_dir,
            notebooks_dir=self.config.notebooks_dir,
            current_dialog=self._active_dialog_path(),
        )

        # 0. Built-in `$_litlib.<cmd>(...)` system command (unless overridden by an actual notebook on disk or `$!`)
        if not _edit and not nb_path.is_file() and call_name.startswith("_litlib."):
            cmd = call_name[len("_litlib.") :]
            if cmd in self._BUILTIN_LITLIB_SPECS:
                return self._run_builtin_litlib_sync(cmd, args, kwargs)

        # 1. Explicit edit (`$!name(...)`) or missing notebook -> inline unfold
        if _edit or not nb_path.is_file():
            raise _LitlibPendingUnfold(
                call_name,
                nb_path,
                args,
                kwargs,
                is_edit=nb_path.is_file(),
                top=self._call_depth == 0,
                arg_names=_arg_names,
                kw_literals=_kw_literals,
                arg_types=_arg_types,
                kw_types=_kw_types,
                return_type=_return_type,
            )

        # 2. Existing notebook -> compile, validate call-boundary args/types cleanly (no auto-unfold on bad call args!),
        #    then execute body (unfolding inline only if an error happens INSIDE the notebook body).
        compiled = None
        try:
            compiled = compile_notebook(nb_path, self.root_dir, notebooks_dir=self.config.notebooks_dir)
            entry_fn = load_compiled_entry(compiled, runtime=self)
        except Exception as exc:
            clean_tb, err_cell_idx = self._format_clean_traceback(exc, call_name, nb_path)
            crash_locals = self._extract_crash_locals(exc, compiled.py_path if compiled is not None else None)
            raise _LitlibPendingUnfold(
                call_name,
                nb_path,
                args,
                kwargs,
                exc,
                is_edit=True,
                top=self._call_depth == 0,
                arg_names=_arg_names,
                kw_literals=_kw_literals,
                arg_types=_arg_types,
                kw_types=_kw_types,
                return_type=_return_type,
                tb=clean_tb,
                error_cell_idx=err_cell_idx,
                crash_locals=crash_locals,
            ) from exc

        self._validate_call_args(call_name, entry_fn, args, kwargs)
        self._validate_call_site_annotations(
            call_name, compiled.inputs, compiled.return_type, args, _arg_types, _kw_types or {}, _return_type
        )

        self._call_depth += 1
        try:
            res = entry_fn(*args, __litlib__=self, **kwargs)
            if compiled.return_type:
                self._validate_return_type(call_name, res, compiled.return_type, getattr(entry_fn, "__globals__", None))
            return res
        except _LitlibPendingUnfold:
            raise  # the innermost failing `$call` unfolds, once
        except Exception as exc:
            clean_tb, err_cell_idx = self._format_clean_traceback(exc, call_name, nb_path)
            crash_locals = self._extract_crash_locals(exc, compiled.py_path)
            raise _LitlibPendingUnfold(
                call_name,
                nb_path,
                args,
                kwargs,
                exc,
                is_edit=True,
                top=self._call_depth == 1,
                arg_names=_arg_names,
                kw_literals=_kw_literals,
                arg_types=_arg_types,
                kw_types=_kw_types,
                return_type=_return_type,
                tb=clean_tb,
                error_cell_idx=err_cell_idx,
                crash_locals=crash_locals,
            ) from exc
        finally:
            self._call_depth -= 1

    async def acall(
        self,
        name: str,
        *args: Any,
        _edit: bool = False,
        _assign: str | None = None,
        _arg_names: tuple[str, ...] = (),
        _kw_literals: tuple[str, ...] = (),
        _arg_types: tuple[str, ...] = (),
        _kw_types: dict[str, str] | None = None,
        _return_type: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Top-level `$name(...)`: run `call()`, unfolding inline on the kernel's own loop when it must."""
        # Handle async built-in `$_litlib.<cmd>(...)` directly on the running event loop
        if not _edit:
            nb_path_chk, cname_chk = resolve_notebook_path(
                name,
                self.root_dir,
                notebooks_dir=self.config.notebooks_dir,
                current_dialog=self._active_dialog_path(),
            )
            if not nb_path_chk.is_file() and cname_chk.startswith("_litlib."):
                cmd = cname_chk[len("_litlib.") :]
                if cmd in self._BUILTIN_LITLIB_SPECS:
                    res = await self._arun_builtin_litlib(cmd, args, kwargs)
                    if _assign and self.ip is not None:
                        self.ip.user_ns[_assign] = res
                    return res

        if self._replay_return_values and self.dh.available:
            _, resolved_name = resolve_notebook_path(
                name,
                self.root_dir,
                notebooks_dir=self.config.notebooks_dir,
                current_dialog=self._active_dialog_path(),
            )
            curr_mid = await self.dh.current_msgid()
            if curr_mid and (curr_mid, resolved_name) in self._replay_return_values:
                # During `run_cell_async` replay, keep memoized values across multi-`$!` steps until the whole cell finishes!
                if self.dh._msgid_override:
                    return self._replay_return_values[(curr_mid, resolved_name)]
                return self._replay_return_values.pop((curr_mid, resolved_name))
        try:
            return self.call(
                name,
                *args,
                _edit=_edit,
                _assign=_assign,
                _arg_names=_arg_names,
                _kw_literals=_kw_literals,
                _arg_types=_arg_types,
                _kw_types=_kw_types,
                _return_type=_return_type,
                **kwargs,
            )
        except _LitlibPendingUnfold as p:
            err = f"{type(p.exc).__name__}: {p.exc}" if p.exc is not None else None
            card = await self._aenter_inline_frame(
                call_name=p.call_name,
                nb_path=p.nb_path,
                args=p.args,
                kwargs=p.kwargs,
                assign_target=_assign if p.top else None,
                arg_names=p.arg_names,
                kw_literals=p.kw_literals,
                arg_types=p.arg_types,
                kw_types=p.kw_types,
                call_return_type=p.return_type,
                is_edit=p.is_edit,
                error_summary=err,
                error_tb=p.tb,
                error_cell_idx=p.error_cell_idx,
                crash_locals=p.crash_locals,
                force_replay=not p.top,
                explicit_edit=_edit,
                raw_call_name=name,
            )
            attached_err = bool(getattr(card, "attached_to_cell", False))
            if not attached_err:
                if not p.top:
                    card = _LitlibCard(
                        f"↳ ${p.call_name} — {err or 'missing sub-notebook'}",
                        "",
                        tone="rose",
                        traceback_text=p.tb,
                    )
                elif p.tb:
                    card.traceback_text = p.tb
            show_banner = (not self.dh.available) or ((bool(err) or bool(p.tb) or (not p.top)) and not attached_err)
            frame = self._frame_stack[-1] if self._frame_stack else None
            need_pause = bool(frame is not None and (frame.replay_caller or frame.direct_parent_return))
            if self._pause_exc_registered:
                if show_banner:
                    try:
                        from IPython.display import display

                        display(card, metadata={"litlib_frame": frame.frame_id if frame else ""})
                    except Exception:
                        pass
                if need_pause or show_banner:
                    raise _LitlibPause() from None
                return None
            return card if show_banner else None

    async def _aschedule_post_run(self, fn: Any) -> None:
        if self._post_run_registered:
            self._pending_post_run.append(fn)
        else:
            await fn()

__all__ = ['LitlibRuntime']
