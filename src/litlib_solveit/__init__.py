"""`litlib_solveit` — minimal literate sub-notebook composition for SolveIt."""

from __future__ import annotations

from typing import Any

from litlib_solveit.config import LitlibConfig, load_config, save_config
from litlib_solveit.index import NotebookIndex, SearchHit, SearchResults
from litlib_solveit.runtime import LitlibRuntime
from litlib_solveit.transform import ipython_input_transformer, transform_source

__all__ = [
    "LitlibConfig",
    "LitlibRuntime",
    "NotebookIndex",
    "SearchHit",
    "SearchResults",
    "load_config",
    "save_config",
    "transform_source",
    "load_ipython_extension",
    "unload_ipython_extension",
]


def load_ipython_extension(ip: Any) -> LitlibRuntime:
    """Register `$` / `$!` / `$"..."` / `%return` transform, Mode A runtime, and `&litlib_*` AI tools."""
    # `cleanup` transformers run before IPython rewrites `%return`/`%inputs` into `run_line_magic(...)`;
    # avoid duplicate registration on `%reload_ext litlib_solveit`
    if ipython_input_transformer not in ip.input_transformers_cleanup:
        ip.input_transformers_cleanup.append(ipython_input_transformer)

    rt = LitlibRuntime(ip=ip)
    rt.register_post_run_hook()
    rt.register_pause_handler()
    if hasattr(ip, 'register_magic_function') and ip.find_line_magic('return') is None:
        import ast
        from IPython.core.magic import no_var_expand

        @no_var_expand
        def _return_magic(line):
            src = ''.join(ipython_input_transformer([f'%return {line}\n']))
            code = compile(src, '<litlib %return>', 'eval', flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
            return eval(code, ip.user_ns)

        rt._return_magic = _return_magic
        ip.register_magic_function(_return_magic, 'line', 'return')
    if hasattr(ip, 'register_magic_function') and ip.find_line_magic('revert') is None:
        import ast
        from IPython.core.magic import no_var_expand

        @no_var_expand
        def _revert_magic(line):
            del line
            src = ''.join(ipython_input_transformer(['%revert\n']))
            code = compile(src, '<litlib %revert>', 'eval', flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
            return eval(code, ip.user_ns)

        rt._revert_magic = _revert_magic
        ip.register_magic_function(_revert_magic, 'line', 'revert')

    def litlib_search(query: str, prefix: str = "", top_k: int = 6) -> str:
        """Search reusable sub-notebooks under `notebooks/` by intent, name, or folder prefix."""
        return rt.search(query, prefix=prefix, top_k=top_k).to_markdown()

    def litlib_read(name: str) -> str:
        """Read a sub-notebook by its dotted `$` name (e.g. `stats.zscore`)."""
        return rt.read(name)

    ip.user_ns["__litlib__"] = rt
    ip.user_ns["litlib_search"] = litlib_search
    ip.user_ns["litlib_read"] = litlib_read
    # Re-snapshot baseline AFTER injecting our globals so strict Mode A isolation preserves them
    rt.snapshot_baseline_ns()
    return rt


def unload_ipython_extension(ip: Any) -> None:
    for tfs in (ip.input_transformers_cleanup, ip.input_transformers_post):  # `post`: kernels loaded by older versions
        if ipython_input_transformer in tfs:
            tfs.remove(ipython_input_transformer)
    rt = ip.user_ns.pop("__litlib__", None)
    if rt is not None and getattr(rt, '_return_magic', None) is not None and ip.find_line_magic('return') is rt._return_magic:
        ip.magics_manager.magics['line'].pop('return')
    if rt is not None and getattr(rt, '_revert_magic', None) is not None and ip.find_line_magic('revert') is rt._revert_magic:
        ip.magics_manager.magics['line'].pop('revert')
    if isinstance(rt, LitlibRuntime):
        events = getattr(ip, "events", None)
        if events is not None and hasattr(events, "unregister"):
            try:
                events.unregister("post_run_cell", rt._on_post_run_cell)
            except Exception:
                pass
    ip.user_ns.pop("litlib_search", None)
    ip.user_ns.pop("litlib_read", None)
