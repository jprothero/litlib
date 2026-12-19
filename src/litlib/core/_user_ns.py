# Auto-exported by litlib from litlib.core._user_ns — do not edit by hand

from __future__ import annotations

import sys
from typing import Any

def _user_ns() -> dict[str, Any]:
    """The namespace of the running IPython shell, where `__litlib__` lives, or an empty one outside IPython. IPython is never imported just to find out."""
    ip = sys.modules['IPython'].get_ipython() if 'IPython' in sys.modules else None
    user_ns = ip.user_ns if ip is not None else {}
    return user_ns

__all__ = ['_user_ns']
