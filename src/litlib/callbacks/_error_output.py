# Auto-exported by litlib from litlib.callbacks._error_output — do not edit by hand

from __future__ import annotations

def _error_output(exc: BaseException, where: str, line_no: int | None, line: str) -> dict:
    """An IPython-style `error` output for one failing line, to attach to a cell in a SolveIt dialog. It uses the same ANSI colours IPython's `LightBG` scheme does — red rule, name and message, cyan location, bold green `---->` — because SolveIt renders an uncoloured traceback in monochrome."""
    red, cyan, green, end = '\x1b[0;31m', '\x1b[0;36m', '\x1b[1;32m', '\x1b[0m'
    name = type(exc).__name__
    arrow = f"{green}----> {line_no}{end} " if line_no is not None else f"{green}---->{end} "
    result = {
        'output_type': 'error',
        'ename': name,
        'evalue': str(exc),
        'traceback': [
            f"{red}{'-' * 75}{end}",
            f"{red}{name}{end}{' ' * max(2, 42 - len(name))}Traceback (most recent call last)",
            f"{cyan}{where}{end}",
            arrow + line,
            '',
            f"{red}{name}{end}: {exc}" if str(exc) else f"{red}{name}{end}",
        ],
    }
    return result

__all__ = ['_error_output']
