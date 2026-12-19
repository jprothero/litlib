# Auto-exported by litlib from litlib.nb._render_py — do not edit by hand

from __future__ import annotations

import ast
import os
import textwrap

def _render_py(messages: list[dict], call_name: str) -> tuple[str, list[str]]:
    """
    Render one notebook's SolveIt messages as the source of one plain Python module, with no `litlib` imports, and return `(py_src, refs)`, where `refs` are the other notebooks it calls.

    Pure text in, text out: nothing is read or written, so the result can be checked against any existing module.

    Four rules keep this small:
    - **The signature is copied, not rebuilt.** Cell 0's leading backticked signature is checked with `ast.parse` and emitted verbatim as `def fn{sig}:`.
    - **`%return` decides function or class.** Returning the notebook's own name (`%return Frame`) when the cells hold a top-level `class` or `def` of that name means they *define* it, so they are emitted at module level with Cell 0 as its docstring. Anything else, including a variable that happens to share the name (`total = sum(ys)` in `ml.total`), means the cells are a function body ending in `return expr`.
    - **The module computes what the live cells did.** A called notebook whose name is already in use is imported under an alias (see `_local_names`), and the text inside a multi-line string is never indented.
    - **Other notebooks are imported last.** By then this module's own function exists, so notebooks and packages can call each other in any direction, whichever is imported first. Only what a class needs while it is being defined, such as the value of a class attribute, is imported at the top.

    ### Inputs
    - `messages: list[dict]` — the notebook's messages, as `read_nb` returns them.
    - `call_name: str` — root-absolute dotted name (e.g. `ml.softmax`); its last segment names the symbol.

    ### Output
    - `tuple[str, list[str]]` — the module source, and the dotted names of the other notebooks it references (in first-use order).
    """
    symbol = call_name.rsplit('.', 1)[-1]
    sig, doc = _split_cell0(messages)
    doc = doc.replace('"""', '\\"\\"\\"')
    if '\n' in doc:
        doc_src = f'"""\n{doc}\n"""'
    else:
        doc_src = f'"""{doc}"""' if doc else ''
    code_msgs = [m for m in messages if (m.get('msg_type') or 'code') == 'code' and not m.get('skipped')]
    marked = [bool(m.get('exported')) or m['content'].lstrip().startswith('#| export') for m in code_msgs]
    ret_expr = None
    body_lines = []
    for m, is_marked in zip(code_msgs, marked, strict=True):
        for line, d in _scan_lines(m['content']):
            if d is not None and d.kind == 'return':
                ret_expr = d.expr or 'None'
            elif (is_marked or not any(marked)) and not line.startswith('#| export'):
                body_lines.append(line)
    is_symbol = ret_expr == symbol and any(
        isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == symbol
        for node in ast.parse(_rewrite_dollars('\n'.join(body_lines))[0]).body
    )
    if not is_symbol:
        if sig is None:
            raise ValueError(f"{call_name}: no backticked signature. Its first cell has to be a note that starts with the inputs, such as `(x, y=1)`")
        try:
            ast.parse(f"def _f{sig}: pass")
        except SyntaxError as e:
            raise ValueError(f"{call_name}: invalid signature {sig!r}") from e
        body_lines.append(f"return {ret_expr or 'None'}")
    src = '\n'.join(body_lines)
    names = _local_names(src, None if is_symbol else sig, call_name)
    body, refs = _rewrite_dollars(src, names.__getitem__)
    imports, body = _hoist_imports(body)
    refs = [r for r in dict.fromkeys(refs) if r != call_name]
    caller_pkg = call_name.split('.')[:-1]
    early = _early_names(body) if is_symbol else set()
    first, last = [], []
    for ref in refs:
        parts = ref.split('.')
        common = len(os.path.commonprefix([caller_pkg, parts]))
        module = '.' * (len(caller_pkg) - common + 1) + '.'.join(parts[common:]) if common else ref
        alias = '' if names[ref] == parts[-1] else f" as {names[ref]}"
        line = f"from {module} import {parts[-1]}{alias}"
        if names[ref] in early:
            first.append(line)
        else:
            last.append(f"{line}  # noqa: E402")
    if last:
        last = ['# Imported last, so that notebooks can call each other in any direction', *sorted(last)]
    own = names.get(call_name, symbol)
    own_alias = '' if own == symbol else f"{own} = {symbol}"
    if is_symbol:
        tree = ast.parse(body)
        node = next((n for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == symbol), None)
        code = body
        if doc_src and node is not None:
            lines = body.splitlines()
            at = node.body[0].lineno - 1
            indent = lines[at][: len(lines[at]) - len(lines[at].lstrip())]
            lines.insert(at, textwrap.indent(doc_src, indent))
            code = '\n'.join(lines)
    else:
        inner = [textwrap.indent(doc_src, '    '), _indent_code(body)]
        code = f"def {symbol}{sig}:\n" + '\n'.join(s for s in inner if s)
    header = f"# Auto-exported by litlib from {call_name} — do not edit by hand"
    sections = [header, imports, '\n'.join(sorted(first)), code, own_alias, '\n'.join(last), f"__all__ = [{symbol!r}]"]
    py_src = '\n\n'.join(s for s in sections if s) + '\n'
    compile(py_src, f"{call_name}.py", 'exec')
    result = (py_src, refs)
    return result

# Imported last, so that notebooks can call each other in any direction
from ..syntax._scan_lines import _scan_lines  # noqa: E402
from ._early_names import _early_names  # noqa: E402
from ._hoist_imports import _hoist_imports  # noqa: E402
from ._indent_code import _indent_code  # noqa: E402
from ._local_names import _local_names  # noqa: E402
from ._rewrite_dollars import _rewrite_dollars  # noqa: E402
from ._split_cell0 import _split_cell0  # noqa: E402

__all__ = ['_render_py']
