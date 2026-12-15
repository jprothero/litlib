# Auto-exported by litlib from notebooks/litlib/config/constants.ipynb — do not edit by hand

"""Core configuration constants and literal type aliases (`PACKAGE_VERSION`, `CONFIG_FILENAME`)."""

from __future__ import annotations

from typing import Literal

InputsStyle = Literal["meta", "comment", "magic"]

OnReturnAction = Literal["delete", "collapse"]

CONFIG_FILENAME = ".litlib.toml"

PACKAGE_VERSION = "0.3.0"

__all__ = ['InputsStyle', 'OnReturnAction', 'CONFIG_FILENAME', 'PACKAGE_VERSION']
