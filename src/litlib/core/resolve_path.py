# Auto-exported by litlib from litlib.core.resolve_path — do not edit by hand

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

def resolve_path(call_name: str, root_dir: Path | str, notebooks_dir: str = "notebooks", src_dir: str = "src") -> SimpleNamespace:
    """
    Resolve a root-absolute dotted call name to its notebook path, exported Python path, and module metadata. Rejects relative (leading-dot) paths and marks `_`-prefixed segments as private (`is_private=True`). Every name gets a real `py_path`: whether a private notebook actually reaches `src/` is decided by the exporter, based on whether a public notebook calls it.

    ### Inputs
    - `call_name: str` — root-absolute dotted name (e.g. `ml.softmax`, optional leading `$`/`$!`).
    - `root_dir: Path | str` — workspace root containing the notebooks and exported package folders.
    - `notebooks_dir: str = "notebooks"` — subfolder holding `.ipynb` notebooks.
    - `src_dir: str = "src"` — subfolder holding exported `.py` modules.

    ### Output
    - `SimpleNamespace` — `(call_name, nb_path, py_path, module_name, symbol_name, is_private)`.
    """
    raw = str(call_name or "").strip().lstrip("$!")
    if raw.startswith("."):
        raise ValueError(f"Relative `$` paths are not supported ({call_name!r}); use a root-absolute name.")
    parts = [p for p in raw.replace("\\", "/").replace("/", ".").split(".") if p]
    if not parts or any(not p.isidentifier() for p in parts):
        raise ValueError(f"Invalid `$` call name: {call_name!r}")

    root = Path(root_dir).resolve()
    clean = ".".join(parts)
    is_private = any(p.startswith("_") for p in parts)
    nb_path = (root / notebooks_dir).joinpath(*parts[:-1], f"{parts[-1]}.ipynb")
    py_path = (root / src_dir).joinpath(*parts[:-1], f"{parts[-1]}.py")
    result = SimpleNamespace(
        call_name=clean,
        nb_path=nb_path,
        py_path=py_path,
        module_name=clean,
        symbol_name=parts[-1],
        is_private=is_private,
    )
    return result

__all__ = ['resolve_path']
