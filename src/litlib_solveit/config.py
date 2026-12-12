"""Configuration loader and runtime settings for `litlib_solveit`."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

InputsStyle = Literal["meta", "comment", "magic"]
OnReturnAction = Literal["collapse", "delete"]
FocusMode = Literal["off", "skip", "collapse"]

CONFIG_FILENAME = ".litlib.toml"
PACKAGE_VERSION = "0.2.1"


@dataclass
class LitlibConfig:
    """User-configurable settings stored in `.litlib.toml` and tunable live via `%litlib_config`."""

    notebooks_dir: str = "notebooks"
    inputs_style: InputsStyle = "meta"
    on_return: OnReturnAction = "delete"
    focus_mode: FocusMode = "off"
    autoreload: bool = True
    pycachy: bool = True

    def validate(self) -> LitlibConfig:
        if self.inputs_style not in ("meta", "comment", "magic"):
            raise ValueError(f"inputs_style must be 'meta', 'comment', or 'magic', got {self.inputs_style!r}")
        if self.on_return not in ("collapse", "delete"):
            raise ValueError(f"on_return must be 'collapse' or 'delete', got {self.on_return!r}")
        if self.focus_mode not in ("off", "skip", "collapse"):
            raise ValueError(f"focus_mode must be 'off', 'skip', or 'collapse', got {self.focus_mode!r}")
        clean_dir = str(self.notebooks_dir or "notebooks").strip().strip("/\\")
        self.notebooks_dir = clean_dir or "notebooks"
        return self

    def to_toml(self) -> str:
        return (
            "# litlib_solveit workspace configuration\n"
            f'notebooks_dir = "{self.notebooks_dir}"\n'
            f'inputs_style = "{self.inputs_style}"  # "meta" (stored in notebook metadata), "comment", or "magic"\n'
            f'on_return = "{self.on_return}"        # "delete" (clean parent) or "collapse" (fold + skip in parent)\n'
            f'focus_mode = "{self.focus_mode}"           # "off" (SolveIt default), "skip", or "collapse"\n'
            f"autoreload = {'true' if self.autoreload else 'false'}\n"
            f"pycachy = {'true' if self.pycachy else 'false'}\n"
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "notebooks_dir": self.notebooks_dir,
            "inputs_style": self.inputs_style,
            "on_return": self.on_return,
            "focus_mode": self.focus_mode,
            "autoreload": self.autoreload,
            "pycachy": self.pycachy,
        }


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
        if "focus_mode" in data:
            cfg.focus_mode = str(data["focus_mode"])  # type: ignore[assignment]
        if "autoreload" in data:
            cfg.autoreload = bool(data["autoreload"])
        if "pycachy" in data:
            cfg.pycachy = bool(data["pycachy"])
    return cfg.validate()


def save_config(cfg: LitlibConfig, root_dir: Path | str | None = None) -> Path:
    """Persist `.litlib.toml` in workspace root."""
    cfg.validate()
    root = detect_workspace_root(root_dir)
    cfg_path = root / CONFIG_FILENAME
    cfg_path.write_text(cfg.to_toml(), encoding="utf-8")
    return cfg_path
