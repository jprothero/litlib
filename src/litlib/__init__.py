# Auto-exported by litlib from notebooks/litlib/__init__.ipynb — do not edit by hand

"""`litlib` — minimal literate sub-notebook composition for SolveIt (root package exports & IPython extension)."""

from __future__ import annotations

from .cli.craft import sync_craft_on_load
from .config.LitlibConfig import LitlibConfig
from .config.constants import PACKAGE_VERSION as __version__
from .config.workspace import load_config, save_config
from .docs.html_site import DocsPreview, build_docs, preview_docs
from .docs.spec import render_namespace_spec, sync_spec_file
from .exporter.export_namespace import export_namespace
from .index.NotebookIndex import NotebookIndex
from .index.scoring import SearchHit, SearchResults
from .publisher.publish_namespace import publish_namespace
from .runtime.LitlibRuntime import LitlibRuntime
from .transform.rewriter import ipython_input_transformer, transform_source

import importlib
import sys
from typing import Any


__all__ = [
    "__version__",
    "DocsPreview",
    "LitlibConfig",
    "LitlibRuntime",
    "NotebookIndex",
    "SearchHit",
    "SearchResults",
    "build_docs",
    "export_namespace",
    "load_config",
    "save_config",
    "preview_docs",
    "publish_namespace",
    "render_namespace_spec",
    "sync_spec_file",
    "transform_source",
    "load_ipython_extension",
    "unload_ipython_extension",
]

_SUBMODULE_ORDER = (
    "litlib.config",
    "litlib.transform",
    "litlib.resolver",
    "litlib.index",
    "litlib.exporter",
    "litlib.docs",
    "litlib.publisher",
    "litlib.runtime",
    "litlib.cli",
)

_RELOAD_ON_NEXT_LOAD = False

_LEAF_RANK = {
    "constants": 0,
    "types": 0,
    "paths": 0,
    "scoring": 0,
    "codegen": 0,
    "spec": 0,
    "bridge": 0,
    "craft": 0,
    "LitlibConfig": 1,
    "parsers": 1,
    "codec": 1,
    "LitlibRuntime": 9,
    "commands": 9,
}

def _reload_submodules() -> None:
    """Reload internal submodules (including nested subpackage leaves) in dependency order on `%reload_ext`."""
    global LitlibConfig, LitlibRuntime, NotebookIndex, SearchHit, SearchResults, DocsPreview
    global ipython_input_transformer, load_config, save_config, transform_source, __version__
    global build_docs, preview_docs, render_namespace_spec, sync_spec_file, export_namespace, publish_namespace
    global sync_craft_on_load

    for pkg_name in _SUBMODULE_ORDER:
        prefix = f"{pkg_name}."
        leaf_names = sorted(
            (name for name in list(sys.modules) if name.startswith(prefix)),
            key=lambda nm: (_LEAF_RANK.get(nm.rsplit(".", 1)[-1], 5), nm),
        )
        for leaf in leaf_names:
            mod = sys.modules.get(leaf)
            if mod is not None:
                importlib.reload(mod)
        mod = sys.modules.get(pkg_name)
        if mod is not None:
            importlib.reload(mod)

    # Evict cached compiled `$` modules so they re-import freshly reloaded classes on next call
    for mod_name in [m for m in sys.modules if m.startswith("_litlib_compiled_")]:
        sys.modules.pop(mod_name, None)

    _cli = importlib.import_module("litlib.cli")
    _cfg = importlib.import_module("litlib.config")
    _docs = importlib.import_module("litlib.docs")
    _exp = importlib.import_module("litlib.exporter")
    _idx = importlib.import_module("litlib.index")
    _pub = importlib.import_module("litlib.publisher")
    _rt = importlib.import_module("litlib.runtime")
    _tf = importlib.import_module("litlib.transform")

    __version__ = _cfg.PACKAGE_VERSION
    LitlibConfig, load_config, save_config = _cfg.LitlibConfig, _cfg.load_config, _cfg.save_config
    DocsPreview, build_docs, preview_docs = _docs.DocsPreview, _docs.build_docs, _docs.preview_docs
    render_namespace_spec, sync_spec_file = _docs.render_namespace_spec, _docs.sync_spec_file
    export_namespace = _exp.export_namespace
    NotebookIndex, SearchHit, SearchResults = _idx.NotebookIndex, _idx.SearchHit, _idx.SearchResults
    publish_namespace = _pub.publish_namespace
    LitlibRuntime = _rt.LitlibRuntime
    ipython_input_transformer, transform_source = _tf.ipython_input_transformer, _tf.transform_source
    sync_craft_on_load = _cli.sync_craft_on_load

def load_ipython_extension(ip: Any) -> LitlibRuntime:
    """Register `$` / `$!` / `$"..."` / `%return` / `%revert` transform, inline runtime, and `&litlib_*` AI tools."""
    global _RELOAD_ON_NEXT_LOAD
    pending_on_ip = bool(getattr(ip, "_litlib_reload_pending", False))
    if _RELOAD_ON_NEXT_LOAD or pending_on_ip:
        _RELOAD_ON_NEXT_LOAD = False
        try:
            ip._litlib_reload_pending = False
        except Exception:
            pass
        _reload_submodules()

    # Remove any older copy of our transformer (e.g. after submodule reload) before registering the fresh one
    for tfs in (getattr(ip, "input_transformers_cleanup", []), getattr(ip, "input_transformers_post", [])):
        tfs[:] = [fn for fn in tfs if getattr(fn, "__name__", "") != "ipython_input_transformer"]
    ip.input_transformers_cleanup.append(ipython_input_transformer)

    rt = LitlibRuntime(ip=ip)
    rt.register_post_run_hook()
    rt.register_pause_handler()
    rt.register_completer()

    if hasattr(ip, "register_magic_function") and ip.find_line_magic("return") is None:
        import ast
        from IPython.core.magic import no_var_expand

        @no_var_expand
        def _return_magic(line: str) -> Any:
            src = "".join(ipython_input_transformer([f"%return {line}\n"]))
            code = compile(src, "<litlib %return>", "eval", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
            return eval(code, ip.user_ns)

        rt._return_magic = _return_magic
        ip.register_magic_function(_return_magic, "line", "return")

    if hasattr(ip, "register_magic_function") and ip.find_line_magic("revert") is None:
        import ast
        from IPython.core.magic import no_var_expand

        @no_var_expand
        def _revert_magic(line: str) -> Any:
            del line
            src = "".join(ipython_input_transformer(["%revert\n"]))
            code = compile(src, "<litlib %revert>", "eval", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
            return eval(code, ip.user_ns)

        rt._revert_magic = _revert_magic
        ip.register_magic_function(_revert_magic, "line", "revert")

        def _arg_magic(line: str = "") -> Any:
            src = "".join(ipython_input_transformer([f"%arg {line}\n"]))
            code = compile(src, "<litlib %arg>", "eval", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
            return eval(code, ip.user_ns)

        rt._arg_magic = _arg_magic
        ip.register_magic_function(_arg_magic, "line", "arg")

    def litlib_search(query: str, prefix: str = "", top_k: int = 6) -> str:
        """Search reusable sub-notebooks under `notebooks/` by intent, name, or folder prefix."""
        return rt.search(query, prefix=prefix, top_k=top_k).to_markdown()

    def litlib_read(name: str) -> str:
        """Read a sub-notebook by its dotted `$` name (e.g. `stats.zscore`)."""
        return rt.read(name)

    async def litlib_extract(
        name: str,
        msg_ids: list[str] | str,
        inputs: str = "",
        return_expr: str = "",
        return_type: str = "",
        assign: str = "",
        call_args: str = "",
        note: str = "",
        replace: bool = True,
        overwrite: bool = False,
    ) -> str:
        """Extract existing dialog message IDs into a compiled `$name(...)` sub-notebook and replace them with a `$` call.

        Example: `litlib_extract("stats.clean_pos", ["m1", "m2"], inputs="raw: list[int]", return_expr="out", return_type="list[int]", assign="cleaned", note="Keep positive numbers.")`
        """
        return await rt.aextract(
            name,
            msg_ids,
            inputs=inputs,
            return_expr=return_expr,
            return_type=return_type,
            assign=assign,
            call_args=call_args,
            note=note,
            replace=replace,
            overwrite=overwrite,
        )

    async def litlib_mv(
        src: str,
        dst: str,
        dry_run: bool = False,
        force: bool = False,
    ) -> str:
        """Move/rename a sub-notebook or folder under `notebooks/`, rewriting `$` callers (updating the live dialog safely) and refreshing the index."""
        return await rt.amove(src, dst, dry_run=dry_run, force=force)

    ip.user_ns["__litlib__"] = rt
    ip.user_ns["litlib_search"] = litlib_search
    ip.user_ns["litlib_read"] = litlib_read
    ip.user_ns["litlib_extract"] = litlib_extract
    ip.user_ns["litlib_mv"] = litlib_mv
    # Re-snapshot baseline AFTER injecting our globals so strict frame isolation preserves them
    rt.snapshot_baseline_ns()

    # Auto-sync managed CRAFT.ipynb cells on version upgrade; gently notify if workspace isn't initialized yet
    try:

        status = sync_craft_on_load(rt.root_dir, rt.config, version=__version__)
        if status == "needs_init":
            print("litlib: run `litlib init` in this folder to set up notebooks/, .litlib.toml, and CRAFT.ipynb.")
    except Exception:
        pass

    # Install Enter-modifier tracker (so Shift+Enter vs Ctrl+Enter focus flow works from the first `$` call)
    if rt.dh.available:
        rt._pending_post_run.append(rt.dh.install_key_tracker)

    return rt

def unload_ipython_extension(ip: Any) -> None:
    global _RELOAD_ON_NEXT_LOAD
    _RELOAD_ON_NEXT_LOAD = True
    try:
        ip._litlib_reload_pending = True
    except Exception:
        pass
    for tfs in (getattr(ip, "input_transformers_cleanup", []), getattr(ip, "input_transformers_post", [])):
        tfs[:] = [fn for fn in tfs if getattr(fn, "__name__", "") != "ipython_input_transformer"]
    rt = ip.user_ns.pop("__litlib__", None)
    if rt is not None and getattr(rt, "_return_magic", None) is not None and ip.find_line_magic("return") is rt._return_magic:
        ip.magics_manager.magics["line"].pop("return", None)
    if rt is not None and getattr(rt, "_revert_magic", None) is not None and ip.find_line_magic("revert") is rt._revert_magic:
        ip.magics_manager.magics["line"].pop("revert", None)
    if rt is not None and hasattr(rt, "unregister_completer"):
        try:
            rt.unregister_completer()
        except Exception:
            pass
    if rt is not None and hasattr(rt, "_on_post_run_cell"):
        events = getattr(ip, "events", None)
        if events is not None and hasattr(events, "unregister"):
            try:
                events.unregister("post_run_cell", rt._on_post_run_cell)
            except Exception:
                pass
    ip.user_ns.pop("litlib_search", None)
    ip.user_ns.pop("litlib_read", None)
    ip.user_ns.pop("litlib_extract", None)
    ip.user_ns.pop("litlib_mv", None)
