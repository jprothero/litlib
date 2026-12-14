# Auto-exported by litlib from notebooks/litlib/config/LitlibConfig.ipynb — do not edit by hand

"""Dataclass for `.litlib.toml` workspace settings and live `%litlib_config` tuning."""

from __future__ import annotations

from .constants import InputsStyle, OnReturnAction

from dataclasses import dataclass
from typing import Any

@dataclass
class LitlibConfig:
    """User-configurable settings stored in `.litlib.toml` and tunable live via `%litlib_config`."""

    notebooks_dir: str = "notebooks"
    inputs_style: InputsStyle = "meta"
    autoreload: bool = True
    # Backend-only internal setting (not exposed in CLI or `.litlib.toml` template)
    on_return: OnReturnAction = "delete"

    def validate(self) -> LitlibConfig:
        if self.inputs_style not in ("meta", "comment", "magic"):
            raise ValueError(f"inputs_style must be 'meta', 'comment', or 'magic', got {self.inputs_style!r}")
        if self.on_return not in ("collapse", "delete"):
            raise ValueError(f"on_return must be 'collapse' or 'delete', got {self.on_return!r}")
        clean_dir = str(self.notebooks_dir or "notebooks").strip().strip("/\\")
        self.notebooks_dir = clean_dir or "notebooks"
        return self

    def to_toml(self) -> str:
        return (
            "# litlib workspace configuration\n"
            f'notebooks_dir = "{self.notebooks_dir}"\n'
            f'inputs_style = "{self.inputs_style}"  # "meta" (stored in notebook metadata), "comment", or "magic"\n'
            f"autoreload = {'true' if self.autoreload else 'false'}\n"
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "notebooks_dir": self.notebooks_dir,
            "inputs_style": self.inputs_style,
            "autoreload": self.autoreload,
        }

__all__ = ['LitlibConfig']
