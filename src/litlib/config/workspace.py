# Auto-exported by litlib from notebooks/litlib/config/workspace.ipynb — do not edit by hand

"""Detect workspace root and load/save `.litlib.toml` configuration."""

from __future__ import annotations

from .LitlibConfig import LitlibConfig
from .constants import CONFIG_FILENAME

import os
import tomllib
from pathlib import Path

def detect_workspace_root(root_dir: Path | str | None = None) -> Path:
    """Resolve workspace root: explicit arg > nearest ancestor of CWD/dialog with `.litlib.toml` > CWD > JUPYGATE_ROOT."""
    if root_dir is not None:
        return Path(root_dir).resolve()
    cwd = Path.cwd().resolve()
    search_starts: list[Path] = [cwd]
    env_root = os.environ.get("JUPYGATE_ROOT")
    env_dlg = os.environ.get("JUPYGATE_KERNEL_PATH")
    if env_root and env_dlg:
        dlg_dir = (Path(env_root) / env_dlg).resolve().parent
        if dlg_dir not in search_starts:
            search_starts.insert(0, dlg_dir)
    for start in search_starts:
        for cand in (start, *start.parents):
            if (cand / CONFIG_FILENAME).is_file():
                return cand
    return cwd

def load_config(root_dir: Path | str | None = None) -> LitlibConfig:
    """Load `.litlib.toml` if present, falling back to clean opinionated defaults."""
    root = detect_workspace_root(root_dir)
    cfg_path = root / CONFIG_FILENAME
    cfg = LitlibConfig()
    if cfg_path.is_file():
        data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        if "notebooks_dir" in data:
            cfg.notebooks_dir = str(data["notebooks_dir"])
        if "inputs_style" in data:
            cfg.inputs_style = str(data["inputs_style"])  # type: ignore[assignment]
        if "on_return" in data:
            cfg.on_return = str(data["on_return"])  # type: ignore[assignment]
        if "autoreload" in data:
            cfg.autoreload = bool(data["autoreload"])
    return cfg.validate()

def save_config(cfg: LitlibConfig, root_dir: Path | str | None = None) -> Path:
    """Persist `.litlib.toml` in workspace root."""
    cfg.validate()
    root = detect_workspace_root(root_dir)
    cfg_path = root / CONFIG_FILENAME
    cfg_path.write_text(cfg.to_toml(), encoding="utf-8")
    return cfg_path

__all__ = ['detect_workspace_root', 'load_config', 'save_config']
