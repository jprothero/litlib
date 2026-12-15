"""Comprehensive unit tests for `litlib` (transform, compiler, index, inline runtime, CLI)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from litlib import (
    LitlibConfig,
    LitlibRuntime,
    NotebookIndex,
    load_config,
    load_ipython_extension,
    transform_source,
    unload_ipython_extension,
)
from litlib.cli import main as cli_main
from litlib.resolver import (
    compile_notebook,
    load_compiled_entry,
    messages_to_notebook,
    notebook_to_messages,
    read_notebook,
    resolve_notebook_path,
    write_notebook,
)
from litlib.transform import parse_inputs_cell, parse_return_line


# ---------------------------------------------------------------------------
# Faithful mock SolveIt `dialoghelper.core` + IPython shell for inline frame tests
# ---------------------------------------------------------------------------


class _MockEvents:
    def __init__(self) -> None:
        self._hooks: dict[str, list[Any]] = {}

    def register(self, event: str, fn: Any) -> None:
        self._hooks.setdefault(event, []).append(fn)

    def unregister(self, event: str, fn: Any) -> None:
        if event in self._hooks and fn in self._hooks[event]:
            self._hooks[event].remove(fn)

    def trigger(self, event: str) -> None:
        for fn in list(self._hooks.get(event, [])):
            fn(None)


class MockIPython:
    def __init__(self) -> None:
        self.input_transformers_cleanup: list[Any] = []
        self.input_transformers_post: list[Any] = []
        self.events = _MockEvents()
        self._custom_exc: dict[type[BaseException], Any] = {}
        # Simulate SolveIt pre-populated helpers in `user_ns`
        self.user_ns: dict[str, Any] = {
            "__builtins__": __builtins__,
            "add_msg": lambda *a, **kw: None,
            "Path": Path,
            "bash": lambda cmd: cmd,
        }

    def set_custom_exc(self, exc_tuple: tuple[type[BaseException], ...], handler: Any) -> None:
        for exc_cls in exc_tuple:
            self._custom_exc[exc_cls] = handler

    def run_cell(self, raw_source: str) -> Any:
        code = raw_source
        for tf in self.input_transformers_cleanup + self.input_transformers_post:
            code = "".join(tf(code.splitlines(keepends=True)))
        # Execute statements, returning last expression value like IPython (top-level `await` like its autoawait)
        import ast
        import asyncio
        import inspect

        def _run(node: Any, mode: str) -> Any:
            res = eval(compile(node, "<cell>", mode, flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT), self.user_ns, self.user_ns)
            return asyncio.run(res) if inspect.iscoroutine(res) else res

        tree = ast.parse(code, mode="exec")
        last_val = None
        try:
            if tree.body and isinstance(tree.body[-1], ast.Expr):
                expr = ast.Expression(tree.body.pop().value)
                if tree.body:
                    _run(tree, "exec")
                last_val = _run(expr, "eval")
            else:
                _run(tree, "exec")
        except BaseException as exc:
            handler = self._custom_exc.get(type(exc))
            if handler is not None:
                handler(self, type(exc), exc, exc.__traceback__)
            else:
                raise
        finally:
            self.events.trigger("post_run_cell")
        return last_val


class MockDialogHelper:
    """In-memory replica of SolveIt's `dialoghelper.core` with exact probed signatures."""

    def __init__(self) -> None:
        self.msgs: list[dict[str, Any]] = []
        self._counter = 0
        self.current_id: str | None = None
        self.browser_scripts: list[str] = []
        self.run_cells_calls: list[list[str]] = []
        self.last_added_id: str | None = None

    def _next_id(self) -> str:
        self._counter += 1
        return f"m{self._counter:03d}"

    def _find_idx(self, mid: str | None) -> int:
        if mid is None:
            return len(self.msgs) - 1
        for i, m in enumerate(self.msgs):
            if m["id"] == mid:
                return i
        return len(self.msgs) - 1

    def read_msg(self, n: int = -1, relative: bool = True, id: str | None = None, **_kw: Any) -> dict[str, Any] | None:
        if id is not None:
            for m in self.msgs:
                if m["id"] == id:
                    return dict(m)
            return None
        if relative and n == 0 and self.current_id:
            return self.read_msg(id=self.current_id)
        if not self.msgs:
            return None
        return dict(self.msgs[-1])

    def read_msgid(self, id: str, **_kw: Any) -> dict[str, Any] | None:
        return self.read_msg(id=id)

    def find_msgs(self, include_output: bool = True, include_meta: bool = True, include_skipped: bool = False, **_kw: Any) -> list[dict[str, Any]]:
        del include_output, include_meta
        out = []
        for m in self.msgs:
            if not include_skipped and m.get("skipped"):
                continue
            out.append(dict(m))
        return out

    def add_msg(
        self,
        content: str,
        msg_type: str = "note",
        msgid: str | None = None,
        position: str = "after",
        dname: str = "",
        output: str = "",
        exported: int = 0,
        skipped: int = 0,
        i_collapsed: int = 0,
        o_collapsed: int = 0,
        heading_collapsed: int = 0,
        pinned: int = 0,
        bookmark: int = 0,
    ) -> str:
        del dname, bookmark
        mid = self._next_id()
        rec = {
            "id": mid,
            "content": content,
            "msg_type": msg_type,
            "output": output,
            "exported": int(bool(exported)),
            "skipped": int(bool(skipped)),
            "i_collapsed": int(bool(i_collapsed)),
            "o_collapsed": int(bool(o_collapsed)),
            "heading_collapsed": int(bool(heading_collapsed)),
            "pinned": int(bool(pinned)),
            "meta": {},
        }
        if not self.msgs or msgid is None:
            self.msgs.append(rec)
        else:
            idx = self._find_idx(msgid)
            ins = idx + 1 if position == "after" else idx
            self.msgs.insert(ins, rec)
        self.last_added_id = mid
        return mid

    def update_msg(
        self,
        id: str | None = None,
        *,
        content: str | None = None,
        msg_type: str | None = None,
        output: str | None = None,
        exported: int | None = None,
        skipped: int | None = None,
        i_collapsed: int | None = None,
        o_collapsed: int | None = None,
        heading_collapsed: int | None = None,
        pinned: int | None = None,
        meta: dict[str, Any] | None = None,
        mergemeta: dict[str, Any] | None = None,
        **_kw: Any,
    ) -> str:
        for m in self.msgs:
            if m["id"] == id:
                if content is not None:
                    m["content"] = content
                if msg_type is not None:
                    m["msg_type"] = msg_type
                if output is not None:
                    m["output"] = output
                if exported is not None:
                    m["exported"] = int(bool(exported))
                if skipped is not None:
                    m["skipped"] = int(bool(skipped))
                if i_collapsed is not None:
                    m["i_collapsed"] = int(bool(i_collapsed))
                if o_collapsed is not None:
                    m["o_collapsed"] = int(bool(o_collapsed))
                if heading_collapsed is not None:
                    m["heading_collapsed"] = int(bool(heading_collapsed))
                if pinned is not None:
                    m["pinned"] = int(bool(pinned))
                if meta is not None:
                    m["meta"] = dict(meta)
                if mergemeta is not None:
                    m.setdefault("meta", {}).update(mergemeta)
                return str(id)
        return ""

    def del_msgs(self, ids: list[str] | str) -> None:
        id_set = set(ids.split(",") if isinstance(ids, str) else ids)
        self.msgs = [m for m in self.msgs if m["id"] not in id_set]

    def dialog_link(self, rel_path: str) -> str:
        return f"/dialog_?name={rel_path}"

    def browser(self, js: str, wait: bool = False) -> None:
        del wait
        self.browser_scripts.append(js)

    def run_cells(self, ids: list[str] | str) -> None:
        id_list = ids.split(",") if isinstance(ids, str) else list(ids)
        self.run_cells_calls.append(id_list)


# ---------------------------------------------------------------------------
# 1. Transform & Parser Tests
# ---------------------------------------------------------------------------


def test_transform_calls_edits_search_inputs_return_and_safety() -> None:
    assert (
        transform_source("res = $clean_pos(raw, limit=5)\n")
        == "res = __litlib__.call('clean_pos', raw, limit=5, _assign='res', _arg_names=('raw',), _kw_literals=('limit',))\n"
    )
    # Variable kwarg (`limit=lim`) must NOT be marked as a literal default!
    assert (
        transform_source("res = $clean_pos(raw, limit=lim)\n")
        == "res = __litlib__.call('clean_pos', raw, limit=lim, _assign='res', _arg_names=('raw',))\n"
    )
    assert (
        transform_source("$!stats.zscore(xs)\n")
        == "__litlib__.call('stats.zscore', xs, _edit=True, _arg_names=('xs',))\n"
    )
    assert transform_source('$"exact cover"\n') == '__litlib__.search("exact cover")\n'
    assert transform_source('$stats."zscore norm"\n') == "__litlib__.search(\"zscore norm\", prefix='stats')\n"
    assert transform_source("%inputs x: int, y = 2\n") == "__litlib__.inputs('x: int, y = 2')\n"
    assert transform_source("%%inputs\nx: int = 1\ny: str = 'hi'\n") == "__litlib__.inputs(\"x: int = 1, y: str = 'hi'\")\n"
    assert transform_source("%return out -> list[int]\n") == "__litlib__.emit(out, return_type='list[int]')\n"
    assert transform_source("%return --delete out\n") == "__litlib__.emit(out, on_return='delete')\n"
    assert transform_source("%revert\n") == "__litlib__.revert()\n"
    assert (
        transform_source("%litlib_config inputs_style=comment save=true\n")
        == "__litlib__.configure(inputs_style='comment', save=True)\n"
    )

    # Strings, comments, `!shell`, and other `%%` cell magics must stay untouched
    assert transform_source('s = "$foo(1)"  # $bar(2)\n') == 's = "$foo(1)"  # $bar(2)\n'
    assert transform_source("!echo $HOME\n") == "!echo $HOME\n"
    assert transform_source("%%bash\necho $foo(1)\n") == "%%bash\necho $foo(1)\n"
    assert transform_source("# inputs: x: int, y = 1\n") == "# inputs: x: int, y = 1\n"

    # Both `# inputs:` and `%inputs` / `%%inputs` parse identically
    p_comment = parse_inputs_cell("# inputs: x: int, y: float = 1.5")
    p_magic = parse_inputs_cell("%inputs x: int, y: float = 1.5")
    p_cell = parse_inputs_cell("%%inputs\nx: int\ny: float = 1.5\n")
    assert p_comment is not None and p_magic is not None and p_cell is not None
    assert p_comment.signature_str() == p_magic.signature_str() == p_cell.signature_str() == "(x: int, y: float = 1.5)"
    assert parse_return_line("%return --collapse result -> int").on_return == "collapse"  # type: ignore[union-attr]
    pr_tail = parse_return_line("%return n * 2 --collapse")
    assert pr_tail is not None and pr_tail.expr == "n * 2" and pr_tail.on_return == "collapse"
    pr_tail_t = parse_return_line("%return n * 2 -> int --collapse")
    assert pr_tail_t is not None and pr_tail_t.expr == "n * 2" and pr_tail_t.return_type == "int" and pr_tail_t.on_return == "collapse"


# ---------------------------------------------------------------------------
# 2. Resolver, Codec & nbdev-Style Compiler Tests
# ---------------------------------------------------------------------------


def test_resolver_and_nbdev_exported_compiler(tmp_path: Path) -> None:
    p1, n1 = resolve_notebook_path("stats.zscore", tmp_path)
    assert n1 == "stats.zscore" and p1 == (tmp_path / "notebooks" / "stats" / "zscore.ipynb").resolve()

    # Bare name ALWAYS resolves from `notebooks/` root (uniform, location-independent!)
    p_root, n_root = resolve_notebook_path("mean", tmp_path, current_dialog="notebooks/stats/driver.ipynb")
    assert n_root == "mean" and p_root == (tmp_path / "notebooks" / "mean.ipynb").resolve()

    # Explicit relative `$.mean` / `$.sub.fn` / `$..util` resolve relative to `current_dialog`'s folder
    p2, n2 = resolve_notebook_path(".mean", tmp_path, current_dialog="notebooks/stats/driver.ipynb")
    assert n2 == "stats.mean" and p2 == (tmp_path / "notebooks" / "stats" / "mean.ipynb").resolve()
    p3, n3 = resolve_notebook_path(".sub.fn", tmp_path, current_dialog="notebooks/stats/driver.ipynb")
    assert n3 == "stats.sub.fn" and p3 == (tmp_path / "notebooks" / "stats" / "sub" / "fn.ipynb").resolve()
    p4, n4 = resolve_notebook_path("..util", tmp_path, current_dialog="notebooks/stats/sub/driver.ipynb")
    assert n4 == "stats.util" and p4 == (tmp_path / "notebooks" / "stats" / "util.ipynb").resolve()

    # Save a full literate notebook with notes, prompts, an exploratory/test cell, and `exported=1` core cell
    side_effect_marker = tmp_path / "should_not_run.txt"
    nb = messages_to_notebook(
        [
            {"msg_type": "note", "content": "Standardize values by z-score."},
            {"msg_type": "prompt", "content": "Help me normalize a list", "output": "Sure, subtract the mean!"},
            {"msg_type": "code", "content": "# inputs: xs, scale = 1.0"},
            {"msg_type": "code", "content": f"from pathlib import Path\nPath({str(side_effect_marker)!r}).write_text('ran')\nassert len(xs) > 0", "exported": 0},
            {"msg_type": "code", "content": "mu = sum(xs) / len(xs)\nout = [(x - mu) * scale for x in xs]", "exported": 1},
            {"msg_type": "code", "content": "%return out -> list[float]"},
        ]
    )
    write_notebook(nb, p1)

    # Full literate history round-trips losslessly
    round_tripped = notebook_to_messages(read_notebook(p1))
    assert len(round_tripped) == 6
    assert round_tripped[1]["msg_type"] == "prompt" and "subtract the mean" in round_tripped[1]["output"]

    # Compiled callable runs ONLY exported cells (never the non-exported test/exploratory cell or prompt!)
    comp = compile_notebook(p1, tmp_path)
    assert comp.used_exported_filter is True
    fn = load_compiled_entry(comp)
    assert fn([1.0, 3.0], scale=2.0) == [-2.0, 2.0]
    assert not side_effect_marker.exists()

    # Syntax errors are NEVER cached into `.litlib_cache/compiled/`
    bad_p = tmp_path / "notebooks" / "broken.ipynb"
    write_notebook(messages_to_notebook([{"msg_type": "code", "content": "def oops(:\n    pass"}]), bad_p)
    with pytest.raises(SyntaxError):
        compile_notebook(bad_p, tmp_path)
    assert not (tmp_path / ".litlib_cache" / "compiled" / "broken.py").exists()


# ---------------------------------------------------------------------------
# 3. Search Index (BM25 + Subtoken Late-Interaction MaxSim) & `litlib_read`
# ---------------------------------------------------------------------------


def test_bm25_subtoken_maxsim_search_and_prefix_filtering(tmp_path: Path) -> None:
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Normalize numeric feature vectors with z-score."},
                {"msg_type": "code", "content": "# inputs: xs: list[float]"},
                {"msg_type": "code", "content": "def normalizeZScore(vals):\n    return vals\n%return normalizeZScore(xs)"},
            ]
        ),
        tmp_path / "notebooks" / "stats" / "zscore.ipynb",
    )
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Parse CSV table rows into dicts."},
                {"msg_type": "code", "content": "# inputs: text: str"},
                {"msg_type": "code", "content": "%return text.splitlines()"},
            ]
        ),
        tmp_path / "notebooks" / "io" / "parse_csv.ipynb",
    )

    idx = NotebookIndex(tmp_path)
    assert idx.refresh() == 2

    # Fuzzy morphological / camelCase query (`normalizing` <-> `normalizeZScore`) matches #1!
    res = idx.search("normalizing zscore", link_fn=lambda p: f"/d/{p}")
    assert res and res[0].call_name == "stats.zscore"
    assert res[0].maxsim_score > 0.7
    assert "$stats.zscore" in res._repr_html_() and "<a " not in res._repr_html_()

    # Folder prefix filters cleanly
    res_io = idx.search("parse", prefix="io")
    assert len(res_io) == 1 and res_io[0].call_name == "io.parse_csv"
    assert len(idx.search("parse", prefix="stats")) == 0

    # Strong name-token match (`positive` <-> `pos` in `clean_pos`) surfaces even in a 3-word query with no notes!
    write_notebook(
        messages_to_notebook(
            [{"msg_type": "code", "content": "out = [x for x in raw if x > 0]\n%return out"}],
            inputs_spec="raw",
        ),
        tmp_path / "notebooks" / "qa" / "clean_pos.ipynb",
    )
    write_notebook(
        messages_to_notebook([{"msg_type": "code", "content": "%return x + 100"}], inputs_spec="x"),
        tmp_path / "notebooks" / "qa" / "outer.ipynb",
    )
    res_pos = idx.search("filter positive numbers", prefix="qa")
    assert res_pos and res_pos[0].call_name == "qa.clean_pos"
    # Dotted exact query `$"qa.outer"` AND `$qa."outer"` must NOT match `clean_pos` just because it has a local var `out`!
    res_exact = idx.search("qa.outer")
    assert [h.call_name for h in res_exact] == ["qa.outer"]
    assert [h.call_name for h in idx.search("outer", prefix="qa")] == ["qa.outer"]
    # Name prefix match (`out` -> `outer`) must outrank an exact local variable `out` in `clean_pos`!
    assert idx.search("out", prefix="qa")[0].call_name == "qa.outer"
    # Unrelated query still returns 0 hits (no noise!)
    assert len(idx.search("completely unrelated query", prefix="qa")) == 0

    # `_`-prefixed folders stay hidden from bare `$"..."`, but explicit `$_prefix."..."` & `$_prefix.` Tab completion opt in!
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Move or rename sub-notebooks safely."},
                {"msg_type": "code", "content": "%return None"},
            ],
            inputs_spec="src, dst",
        ),
        tmp_path / "notebooks" / "_litlib" / "mv.ipynb",
    )
    write_notebook(
        messages_to_notebook([{"msg_type": "code", "content": "%return None"}]),
        tmp_path / "notebooks" / "_litlib" / "_dev.ipynb",
    )
    idx.refresh(force=True)
    assert not any(h.call_name.startswith("_litlib") for h in idx.search("move"))
    priv_hits = idx.search("move", prefix="_litlib")
    assert [h.call_name for h in priv_hits] == ["_litlib.mv"]
    # `_dev.ipynb` inside `_litlib/` stays private even under explicit `$_litlib.` search/completion!
    assert [h.call_name for h in idx.search("", prefix="_litlib")] == ["_litlib.mv"]
    rt = LitlibRuntime(root_dir=tmp_path)
    assert not any(seg.startswith("_") for seg, _ in rt.complete_dollar("$")[1])
    _, priv_comps = rt.complete_dollar("$_litlib.")
    assert ("mv", "function") in priv_comps and all(seg != "_dev" for seg, _ in priv_comps)


# ---------------------------------------------------------------------------
# 4. Full Inline Frame Lifecycle Tests (Mock SolveIt + IPython)
# ---------------------------------------------------------------------------


def _setup_mock_solveit(tmp_path: Path, **cfg_kwargs: Any) -> tuple[MockIPython, MockDialogHelper, LitlibRuntime]:
    ip = MockIPython()
    dh = MockDialogHelper()
    rt = load_ipython_extension(ip)
    rt.root_dir = tmp_path.resolve()
    rt.config = LitlibConfig(**cfg_kwargs).validate()
    rt.index = NotebookIndex(tmp_path, notebooks_dir=rt.config.notebooks_dir)
    rt.dh._dh = dh
    return ip, dh, rt


def test_inline_create_strict_scope_literate_save_and_collapse_vs_delete(tmp_path: Path) -> None:
    ip, dh, rt = _setup_mock_solveit(tmp_path, on_return="collapse")

    # Parent dialog has context note + user variables
    m_note = dh.add_msg("Parent context note", msg_type="note")
    m_setup = dh.add_msg("parent_secret = 999\nraw = [1, -2, 3, -4]", msg_type="code")
    dh.current_id = m_setup
    ip.run_cell("parent_secret = 999\nraw = [1, -2, 3, -4]")

    # 1. Run `cleaned = $clean_pos(raw)` -> unfolds inline frame
    m_call = dh.add_msg("cleaned = $clean_pos(raw)", msg_type="code")
    dh.current_id = m_call
    ip.run_cell("cleaned = $clean_pos(raw)")

    # Parent messages always stay visible & unskipped (SolveIt default)
    assert dh.read_msg(id=m_note)["skipped"] == 0  # type: ignore[index]
    assert dh.read_msg(id=m_setup)["skipped"] == 0  # type: ignore[index]

    # Strict Python RAM isolation: `raw` is bound live, `parent_secret` is hidden, SolveIt baseline `add_msg` preserved!
    assert ip.user_ns["raw"] == [1, -2, 3, -4]
    assert "parent_secret" not in ip.user_ns
    assert "add_msg" in ip.user_ns
    with pytest.raises(NameError):
        ip.run_cell("parent_secret + 1")

    # Unfolded cells (default `inputs_style="meta"`): 3 clean cells — header + blank body + closing bookend
    assert len(dh.msgs) == 3 + 3
    header_m, body_m, footer_m = dh.msgs[3:6]
    assert header_m["msg_type"] == "note" and "$clean_pos(raw)" in header_m["content"]
    assert body_m["content"] == ""
    assert footer_m["msg_type"] == "note" and footer_m["content"] == "#### ↰ `$clean_pos(raw)`"
    # Focus JS waits for the last inserted cell (closing bookend) and aligns the caller `$` cell to the top
    assert dh.browser_scripts
    focus_js = dh.browser_scripts[-1]
    assert f'"{body_m["id"]}"' in focus_js
    assert f'"{footer_m["id"]}"' in focus_js
    assert f'"{m_call}"' in focus_js and 'block: "start"' in focus_js
    assert "const recordFrameKey = true;" in focus_js

    # Author inline: add a SolveIt AI prompt + exploratory check + exported implementation + %return cell
    m_prompt = dh.add_msg("Filter positives cleanly", msg_type="prompt", msgid=body_m["id"], output="Use a list comp.")
    dh.update_msg(body_m["id"], content="out = [x for x in raw if x > 0]", exported=1)
    dh.current_id = body_m["id"]
    ip.run_cell("out = [x for x in raw if x > 0]")

    ret_mid = dh.add_msg("%return out", msg_type="code", msgid=m_prompt, position="after")
    dh.current_id = ret_mid
    ret_val = ip.run_cell("%return out")
    assert ret_val == [1, 3]

    # Parent RAM restored AND `cleaned` bound directly!
    assert ip.user_ns["parent_secret"] == 999
    assert ip.user_ns["cleaned"] == [1, 3]
    assert "out" not in ip.user_ns  # child temp var did NOT leak to parent!

    # `on_return="collapse"` folded header & skipped all builder cells (reusing closing bookend as boundary!)
    assert dh.msgs[-2]["id"] == ret_mid
    assert dh.msgs[-1]["id"] == footer_m["id"]
    assert dh.msgs[2]["id"] == m_call and not dh.msgs[2]["skipped"]
    assert dh.read_msg(id=header_m["id"])["heading_collapsed"] == 1  # type: ignore[index]
    assert dh.read_msg(id=header_m["id"])["skipped"] == 1  # type: ignore[index]
    assert dh.read_msg(id=m_prompt)["i_collapsed"] == 1 and dh.read_msg(id=m_prompt)["skipped"] == 1  # type: ignore[index]

    # Saved `.ipynb` kept full literate history (including prompt!) and NEVER saved the header/footer bookends!
    saved_nb = read_notebook(tmp_path / "notebooks" / "clean_pos.ipynb")
    saved_msgs = notebook_to_messages(saved_nb)
    assert any(m["msg_type"] == "prompt" for m in saved_msgs)
    assert not any("↰ end" in m["content"] for m in saved_msgs)
    assert ip.run_cell("$clean_pos([10, -5, 20])") == [10, 20]

    # 2. Now test `$!clean_pos` edit + `%return --delete` (with a trailing cell to verify focus advances past caller!)
    before_count = len(dh.msgs)
    m_edit = dh.add_msg("res2 = $!clean_pos([-1, 4, 5])", msg_type="code")
    m_after = dh.add_msg("print(res2)", msg_type="code")
    dh.current_id = m_edit
    ip.run_cell("res2 = $!clean_pos([-1, 4, 5])")
    assert len(dh.msgs) > before_count + 2  # unfolded exact existing cells including prompt!
    assert any(m["msg_type"] == "prompt" for m in dh.msgs[before_count + 1 : -1])

    edit_frame_id = rt._frame_stack[-1].frame_id
    last_ret = dh.msgs[-3]  # `[..., %return, footer, m_after]`
    dh.update_msg(last_ret["id"], content="%return --delete [x * 10 for x in raw if x > 0]")
    dh.current_id = last_ret["id"]
    ip.run_cell("%return --delete [x * 10 for x in raw if x > 0]")

    # Builder cells were completely deleted, and focus advances to `m_after` on Shift+Enter (stays on `m_edit` on Ctrl+Enter!)
    assert len(dh.msgs) == before_count + 2
    ret_js = dh.browser_scripts[-1]
    assert f'const frameId = "{edit_frame_id}";' in ret_js
    assert "const recordFrameKey = false;" in ret_js
    assert f'defaultId = "_" + "{m_after}"' in ret_js
    assert f'stayId = "{m_edit}"' in ret_js
    assert ip.user_ns["res2"] == [40, 50]
    assert ip.run_cell("$clean_pos([2, -3])") == [20]

    unload_ipython_extension(ip)


def test_inline_auto_unfold_on_error_including_nested_calls(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ip, dh, rt = _setup_mock_solveit(tmp_path)

    # Create `$inner(n)` that fails on 0, and `$outer(n)` that calls `$inner(n)`
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "code", "content": "# inputs: n"},
                {"msg_type": "code", "content": "val = 100 / n"},
                {"msg_type": "code", "content": "%return val"},
            ]
        ),
        tmp_path / "notebooks" / "inner.ipynb",
    )
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "code", "content": "# inputs: n"},
                {"msg_type": "code", "content": "res = $inner(n)"},
                {"msg_type": "code", "content": "%return res + 1"},
            ]
        ),
        tmp_path / "notebooks" / "outer.ipynb",
    )

    assert ip.run_cell("$outer(4)") == 26.0

    # Calling `$outer(0)` crashes inside `$inner(0)` -> auto-unfolds `$inner` ONCE with `n = 0` bound!
    m_call = dh.add_msg("$outer(0)", msg_type="code")
    dh.current_id = m_call
    ip.run_cell("$outer(0)")

    assert len(rt._frame_stack) == 1
    assert rt._frame_stack[0].call_name == "inner"
    assert ip.user_ns["n"] == 0
    assert any("↳ `$inner(n)`" in m["content"] for m in dh.msgs)
    # Error card attaches directly to the failing unfolded cell (`val = 100 / n`), NOT as clutter on `$outer(0)`!
    failing_cell = next(m for m in dh.msgs if "val = 100 / n" in m["content"])
    assert "ZeroDivisionError" in failing_cell["output"] and "$inner, cell 2, line 1" in failing_cell["output"]
    assert "----> 1" in failing_cell["output"]
    assert dh.browser_scripts and json.dumps(failing_cell["id"]) in dh.browser_scripts[-1]


def test_revert_full_slice_and_crash_recovery(tmp_path: Path) -> None:
    ip, dh, rt = _setup_mock_solveit(tmp_path)

    ip.run_cell("val = 42")
    m_above = dh.add_msg("Parent context", msg_type="note")
    m_call = dh.add_msg("$step_x(val)", msg_type="code")
    dh.current_id = m_call
    ip.run_cell("$step_x(val)")

    assert dh.read_msg(id=m_above)["skipped"] == 0  # type: ignore[index]
    assert len(dh.msgs) == 2 + 3  # caller + above + [header, body, footer]

    # 1. Running `%revert` from the `body` cell must delete ALL frame cells including header & footer!
    body_m = dh.msgs[3]
    dh.update_msg(body_m["id"], content="%revert")
    dh.current_id = body_m["id"]
    ip.run_cell("%revert")
    assert len(rt._frame_stack) == 0
    assert len(dh.msgs) == 2  # header, body (%revert), AND footer ALL removed!

    # 2. Simulate kernel restart (wipe in-memory stack!) -> `%revert` recovers cleanly from disk checkpoint!
    dh.current_id = m_call
    ip.run_cell("$step_x(val)")
    assert len(dh.msgs) == 5
    rt._frame_stack.clear()
    ip.run_cell("%revert")
    assert len(dh.msgs) == 2  # builder cells removed cleanly


def test_cli_init_craft_notebook_and_flags(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["init", str(tmp_path), "--inputs-style", "magic"])
    assert rc == 0
    human_out = capsys.readouterr().out
    assert "using ./notebooks" in human_out and "Created CRAFT.ipynb" in human_out and "{" not in human_out
    assert (tmp_path / "notebooks").is_dir()
    assert (tmp_path / "CRAFT.ipynb").is_file()

    # Re-running `litlib init` when nothing changed must NOT claim "Updated CRAFT.ipynb" or ".gitignore"!
    assert cli_main(["init", str(tmp_path)]) == 0
    re_out = capsys.readouterr().out
    assert "using ./notebooks" in re_out
    assert "CRAFT.ipynb" not in re_out
    assert ".gitignore" not in re_out

    # Existing partial `.gitignore` appends ONLY missing entries (preserving existing lines & normalizing `/`)
    gi_proj = tmp_path / "gi_partial"
    gi_proj.mkdir()
    (gi_proj / ".gitignore").write_text("__pycache__/\n.litlib_cache\n", encoding="utf-8")
    assert cli_main(["init", str(gi_proj)]) == 0
    gi_out = capsys.readouterr().out
    assert "Updated .gitignore (added .litlib_index/, CRAFT.ipynb)" in gi_out
    gi_text = (gi_proj / ".gitignore").read_text(encoding="utf-8")
    assert gi_text.startswith("__pycache__/\n.litlib_cache\n")
    assert ".litlib_index/" in gi_text and "CRAFT.ipynb" in gi_text
    assert gi_text.count(".litlib_cache") == 1  # not duplicated!

    # `--verbose` / `--json` prints full JSON details with `action == "unchanged"`
    assert cli_main(["init", str(tmp_path), "--verbose"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["craft"]["action"] == "unchanged"
    assert out["craft_written"] is False

    cfg = load_config(tmp_path)
    assert cfg.inputs_style == "magic" and cfg.on_return == "delete" and cfg.autoreload is True

    craft_src = "\n".join(c.source for c in read_notebook(tmp_path / "CRAFT.ipynb").cells)
    assert "%autoreload 2" in craft_src
    assert "%load_ext litlib" in craft_src

    # Verify `--no-autoreload --force-craft` omits autoreload cleanly
    assert cli_main(["init", str(tmp_path), "--no-autoreload", "--force-craft"]) == 0
    capsys.readouterr()
    craft_min = "\n".join(c.source for c in read_notebook(tmp_path / "CRAFT.ipynb").cells)
    assert "%autoreload 2" not in craft_min
    assert "%load_ext litlib" in craft_min


def test_async_dialoghelper_bridge_unwraps_via_run_sync(tmp_path: Path) -> None:
    """Verify `async def` `dialoghelper.core` APIs: inline frames await them; sync `search()` links unwrap via `run_sync`."""
    import asyncio

    inner = MockDialogHelper()

    class AsyncMockDialogHelper:
        @staticmethod
        def run_sync(coro: Any) -> Any:
            return asyncio.run(coro)

        async def read_msg(self, *a: Any, **kw: Any) -> Any:
            return inner.read_msg(*a, **kw)

        async def find_msgs(self, *a: Any, **kw: Any) -> Any:
            return inner.find_msgs(*a, **kw)

        async def add_msg(self, *a: Any, **kw: Any) -> Any:
            return inner.add_msg(*a, **kw)

        async def update_msg(self, *a: Any, **kw: Any) -> Any:
            return inner.update_msg(*a, **kw)

        async def del_msgs(self, *a: Any, **kw: Any) -> Any:
            return inner.del_msgs(*a, **kw)

        async def dialog_link(self, rel_path: str) -> str:
            return f'<a href="/d/{rel_path}">Open</a>'

    ip = MockIPython()
    rt = load_ipython_extension(ip)
    rt.root_dir = tmp_path.resolve()
    rt.index = NotebookIndex(tmp_path)
    rt.dh._dh = AsyncMockDialogHelper()

    ip.run_cell("x = 21")
    m_call = inner.add_msg("y = $double(x)", msg_type="code")
    inner.current_id = m_call
    ip.run_cell("y = $double(x)")
    assert ip.user_ns["x"] == 21
    assert len(inner.msgs) == 4  # caller + [header, body, footer] (meta inputs!)

    ret_m = inner.msgs[-2]
    inner.update_msg(ret_m["id"], content="%return x * 2")
    inner.current_id = ret_m["id"]
    assert ip.run_cell("%return x * 2") == 42
    assert ip.user_ns["y"] == 42
    assert "$double" in rt.search("double")._repr_html_() and "<a " not in rt.search("double")._repr_html_()


def test_default_delete_body_focus_and_multi_dollar_pause_auto_resume(tmp_path: Path) -> None:
    """Default `on_return='delete'`, body-cell focus on unfold, and multi-`$` silent pause + auto-resume."""
    assert LitlibConfig().on_return == "delete"

    ip, dh, rt = _setup_mock_solveit(tmp_path)  # uses default on_return="delete"
    ip.run_cell("x = 5")

    # 1. Multi-`$` cell: `a = $step1(x)\nb = $step2(a)` — `$step1` is missing
    multi_src = "a = $step1(x)\nb = $step2(a)"
    m_call = dh.add_msg(multi_src, msg_type="code")
    dh.current_id = m_call
    ip.run_cell(multi_src)

    # `_LitlibPause` silently halted before line 2: ONLY `$step1` unfolded, NOT `$step2`!
    assert len(rt._frame_stack) == 1
    assert rt._frame_stack[0].call_name == "step1"
    assert rt._frame_stack[0].replay_caller is True

    # Visual order is [caller, header, body, footer] (3 builder cells with meta inputs!),
    # AND `body` was added LAST + focused in edit mode!
    assert len(dh.msgs) == 4
    header_m, body_m, footer_m = dh.msgs[1], dh.msgs[2], dh.msgs[3]
    assert "$step1(x)" in header_m["content"]
    assert body_m["content"] == ""
    assert footer_m["content"] == "#### ↰ `$step1(x)`"
    assert dh.last_added_id == body_m["id"]
    assert dh.browser_scripts and json.dumps(body_m["id"]) in dh.browser_scripts[-1]
    assert "const wantEdit = true;" in dh.browser_scripts[-1]

    # Finish `$step1` directly in `body_m`: default `on_return='delete'` removes all 3 builder cells, stores `inputs="x"` in metadata,
    # AND automatically replays `m_call` right inside post-run -> unfolding `$step2(15)` immediately!
    dh.update_msg(body_m["id"], content="%return x + 10")
    dh.current_id = body_m["id"]
    assert ip.run_cell("%return x + 10") == 15
    assert read_notebook(tmp_path / "notebooks" / "step1.ipynb").metadata["litlib"]["inputs"] == "x"
    assert dh.run_cells_calls == []
    assert len(rt._frame_stack) == 1
    assert rt._frame_stack[0].call_name == "step2"
    assert ip.user_ns["a"] == 15

    ret2 = dh.msgs[-2]
    dh.update_msg(ret2["id"], content="%return a * 2")
    dh.current_id = ret2["id"]
    assert ip.run_cell("%return a * 2") == 30
    assert len(dh.msgs) == 1
    assert len(rt._frame_stack) == 0
    assert ip.user_ns["a"] == 15
    assert ip.user_ns["b"] == 30


def test_nested_return_explicit_edit_chains_back_to_parent(tmp_path: Path) -> None:
    """From `res = $!step1()`, `%return $!step2()` -> `%return $!step3()` -> `%return 42` unwinds the whole chain directly."""
    ip, dh, rt = _setup_mock_solveit(tmp_path)  # default on_return="delete"

    # Pre-create existing `step1`, `step2`, and `step3`
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "code", "content": "# inputs:"},
                {"msg_type": "code", "content": "%return $!step2()"},
            ]
        ),
        tmp_path / "notebooks" / "step1.ipynb",
    )
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "code", "content": "# inputs:"},
                {"msg_type": "code", "content": "%return $!step3()"},
            ]
        ),
        tmp_path / "notebooks" / "step2.ipynb",
    )
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "code", "content": "# inputs:"},
                {"msg_type": "code", "content": "%return 10"},
            ]
        ),
        tmp_path / "notebooks" / "step3.ipynb",
    )

    # 1. Top-level `res = $!step1()` unfolds `step1` with `replay_caller=False` (no infinite loop!)
    m_top = dh.add_msg("res = $!step1()", msg_type="code")
    dh.current_id = m_top
    ip.run_cell("res = $!step1()")
    assert len(rt._frame_stack) == 1
    assert rt._frame_stack[0].call_name == "step1"
    assert rt._frame_stack[0].replay_caller is False

    # 2. Inside `step1`, execute `%return $!step2()` -> unfolds `step2` with `direct_parent_return=True`
    step1_ret_m = dh.msgs[-2]
    dh.current_id = step1_ret_m["id"]
    ip.run_cell(step1_ret_m["content"])
    assert len(rt._frame_stack) == 2
    assert rt._frame_stack[-1].call_name == "step2"
    assert rt._frame_stack[-1].direct_parent_return is True

    # 3. Inside `step2`, execute `%return $!step3()` -> unfolds `step3` with `direct_parent_return=True`
    step2_ret_m = [m for m in dh.msgs if m["content"] == "%return $!step3()"][0]
    dh.current_id = step2_ret_m["id"]
    ip.run_cell(step2_ret_m["content"])
    assert len(rt._frame_stack) == 3
    assert rt._frame_stack[-1].call_name == "step3"
    assert rt._frame_stack[-1].direct_parent_return is True

    # 4. Edit `step3` to return `42` and run `%return 42` -> directly unwinds step3 -> step2 -> step1 in ONE shot!
    step3_ret_m = [m for m in dh.msgs if m["content"] == "%return 10"][0]
    dh.update_msg(step3_ret_m["id"], content="%return 42")
    dh.current_id = step3_ret_m["id"]
    assert ip.run_cell("%return 42") == 42

    # All 3 frames popped, all builder cells deleted, zero `run_cells` needed, `res == 42` bound in top-level RAM!
    assert len(rt._frame_stack) == 0
    assert len(dh.msgs) == 1
    assert dh.run_cells_calls == []
    assert ip.user_ns["res"] == 42

    # Saved `step1.ipynb` and `step2.ipynb` PRESERVE `%return $!step2()` / `%return $!step3()` for future `$!edit`,
    # while compiled `$step1()` strips `_edit=True` and returns 42 directly without unfolding!
    s1_msgs = notebook_to_messages(read_notebook(tmp_path / "notebooks" / "step1.ipynb"))
    assert s1_msgs[-1]["content"] == "%return $!step2()"
    assert ip.run_cell("$step1()") == 42


def test_edit_updates_mismatched_inputs_and_preserves_matching_defaults(tmp_path: Path) -> None:
    """`$!fn()` updates `# inputs:` when call signature mismatches, and preserves annotations/defaults when it binds."""
    ip, dh, rt = _setup_mock_solveit(tmp_path)

    # 1. `step_a` previously took `# inputs: a` -> calling `$!step_a()` with 0 args updates inputs cell to `# inputs:`
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "code", "content": "# inputs: a"},
                {"msg_type": "code", "content": "%return 99"},
            ]
        ),
        tmp_path / "notebooks" / "step_a.ipynb",
    )
    m1 = dh.add_msg("$!step_a()", msg_type="code")
    dh.current_id = m1
    ip.run_cell("$!step_a()")
    assert dh.msgs[2]["content"] == "# inputs:"
    ret1 = dh.msgs[-2]
    dh.current_id = ret1["id"]
    assert ip.run_cell("%return 99") == 99
    # Now plain `$step_a()` works with 0 args without TypeError!
    assert ip.run_cell("$step_a()") == 99

    # 2. `step_def` has `# inputs: a: int, b: int = 10` -> calling `$!step_def(5)` binds cleanly & preserves defaults/types
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "code", "content": "# inputs: a: int, b: int = 10"},
                {"msg_type": "code", "content": "%return a + b"},
            ]
        ),
        tmp_path / "notebooks" / "step_def.ipynb",
    )
    m2 = dh.add_msg("$!step_def(5)", msg_type="code")
    dh.current_id = m2
    ip.run_cell("$!step_def(5)")
    assert dh.msgs[-3]["content"] == "# inputs: a: int, b: int = 10"
    assert ip.user_ns["a"] == 5 and ip.user_ns["b"] == 10
    ip.run_cell("%revert")


def test_detect_workspace_root_prefers_local_project_over_jupygate_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A project subfolder with `.litlib.toml` wins over `JUPYGATE_ROOT`."""
    from litlib.config import detect_workspace_root

    proj = tmp_path / "my_proj"
    proj.mkdir()
    assert cli_main(["init", str(proj)]) == 0
    monkeypatch.setenv("JUPYGATE_ROOT", str(tmp_path))
    monkeypatch.setenv("JUPYGATE_KERNEL_PATH", "my_proj/work.ipynb")
    monkeypatch.chdir(tmp_path)
    assert detect_workspace_root() == proj.resolve()


def test_managed_craft_merge_upgrade_sync_remove_and_cache_versioning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Existing `CRAFT.ipynb` merges managed cells safely, auto-syncs on upgrade, and removes cleanly."""
    from nbformat.v4 import new_code_cell, new_markdown_cell, new_notebook

    from litlib.cli import _cell_hash, sync_craft_on_load
    from litlib.config import PACKAGE_VERSION

    # 1. Pre-existing user `CRAFT.ipynb` with custom note + custom `%autoreload 2` cell
    proj = tmp_path / "proj"
    proj.mkdir()
    craft = proj / "CRAFT.ipynb"
    write_notebook(
        new_notebook(
            cells=[
                new_markdown_cell("# My Team Notes\nDo not overwrite me!"),
                new_code_cell("%load_ext autoreload\n%autoreload 2\nimport math"),
            ]
        ),
        craft,
    )

    # Running `litlib init` merges managed cells WITHOUT overwriting user cells or duplicating `%autoreload`!
    assert cli_main(["init", str(proj), "--json"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["craft"]["action"] == "merged"
    assert res["craft"]["user_cells_preserved"] == 2

    nb = read_notebook(craft)
    sources = [c.source for c in nb.cells]
    assert any("Do not overwrite me!" in s for s in sources)
    assert sum("%autoreload 2" in s for s in sources) == 1  # not duplicated!
    assert any("%load_ext litlib" in s for s in sources)
    assert any("litlib (composable sub-notebooks)" in s for s in sources)
    assert any("&litlib_extract" in s for s in sources)

    # 2. Simulate an older package version (`0.0.1`) in managed cells -> `sync_craft_on_load` auto-updates ONLY unedited managed cells!
    #    Also hand-edit the `setup` cell and verify our sha256 eject preserves the hand-edit!
    for c in nb.cells:
        if (c.metadata.get("litlib") or {}).get("managed"):
            c.metadata["litlib"]["version"] = "0.0.1"
            if c.metadata["litlib"]["role"] == "guide":
                c.source = "OLD OUTDATED GUIDE"
                c.metadata["litlib"]["sha256"] = _cell_hash(c.source)  # simulates unedited older guide
            elif c.metadata["litlib"]["role"] == "setup":
                c.source = "%load_ext litlib  # custom hand-edited setup"
    write_notebook(nb, craft)

    cfg = load_config(proj)
    assert sync_craft_on_load(proj, cfg, version=PACKAGE_VERSION) == "synced"
    nb_after = read_notebook(craft)
    assert any("Do not overwrite me!" in c.source for c in nb_after.cells)
    assert not any("OLD OUTDATED GUIDE" in c.source for c in nb_after.cells)
    assert any("%revert" in c.source for c in nb_after.cells)
    assert any("custom hand-edited setup" in c.source for c in nb_after.cells)
    # Re-running `litlib init` also preserves the hand-edited setup cell!
    assert cli_main(["init", str(proj), "--verbose"]) == 0
    reinit = json.loads(capsys.readouterr().out)
    assert "setup" in reinit["craft"]["customized_preserved"]
    assert any("custom hand-edited setup" in c.source for c in read_notebook(craft).cells)
    # Second sync call is a clean no-op
    assert sync_craft_on_load(proj, cfg, version=PACKAGE_VERSION) == "ok"

    # 3. `--remove-craft` removes ONLY managed cells, leaving both user cells untouched!
    assert cli_main(["init", str(proj), "--remove-craft", "--json"]) == 0
    rem = json.loads(capsys.readouterr().out)
    assert rem["craft"]["removed"] == 2
    nb_rem = read_notebook(craft)
    assert len(nb_rem.cells) == 2
    assert "Do not overwrite me!" in nb_rem.cells[0].source

    # 4. Uninitialized directory prints 1-line `litlib init` tip on `%load_ext` without modifying files!
    uninit = tmp_path / "fresh_dir"
    uninit.mkdir()
    monkeypatch.chdir(uninit)
    monkeypatch.delenv("JUPYGATE_ROOT", raising=False)
    monkeypatch.delenv("JUPYGATE_KERNEL_PATH", raising=False)
    ip = MockIPython()
    capsys.readouterr()
    load_ipython_extension(ip)
    tip = capsys.readouterr().out
    assert "litlib init" in tip
    assert not (uninit / "CRAFT.ipynb").exists()
    unload_ipython_extension(ip)

    # 5. Compiler version & index schema version auto-invalidate stale caches
    nb_p = proj / "notebooks" / "ver_test.ipynb"
    write_notebook(messages_to_notebook([{"msg_type": "code", "content": "%return 7"}]), nb_p)
    comp1 = compile_notebook(nb_p, proj)
    # Tamper compiled file to look like an unversioned v0.1 cache -> must auto-recompile!
    comp1.py_path.write_text("# Auto-compiled\n# litlib-source-hash: old_v1\ndef _litlib_entry(*, __litlib__=None):\n    return 0\n", encoding="utf-8")
    comp2 = compile_notebook(nb_p, proj)
    assert load_compiled_entry(comp2)() == 7

    idx = NotebookIndex(proj)
    idx.refresh()
    idx.index_file.write_text(json.dumps({"version": 1, "entries": {"stale": {"call_name": "stale", "rel_path": "x"}}}), encoding="utf-8")
    idx2 = NotebookIndex(proj)
    assert idx2.entries == {}  # old schema_version=1 ignored cleanly!


def test_git_clean_return_and_cli_clean(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import nbformat
    from nbformat.v4 import new_code_cell, new_markdown_cell, new_notebook

    # 1. `messages_to_notebook` (used by `%return`) strips code outputs, uses deterministic cell IDs,
    #    writes sparse metadata, and preserves AI `prompt` replies + `exported=1` + `litlib.inputs`!
    msgs = [
        {"msg_type": "note", "content": "Overview note", "output": ""},
        {"msg_type": "prompt", "content": "Explain zscore", "output": "Subtract mean, divide by std."},
        {"msg_type": "code", "content": "   \n", "output": ""},  # unused blank body cell -> pruned!
        {"msg_type": "code", "content": "out = [x * 2 for x in xs]", "output": "noisy stdout 0x7f1234", "exported": 1},
        {"msg_type": "code", "content": "%return out", "output": "[2, 4]"},
    ]
    p = tmp_path / "notebooks" / "clean_demo.ipynb"
    write_notebook(messages_to_notebook(msgs, inputs_spec="xs"), p)
    raw1 = p.read_text(encoding="utf-8")

    # Re-saving identical messages is 100% byte-identical (zero UUID or metadata churn!)
    write_notebook(messages_to_notebook(msgs, inputs_spec="xs"), p)
    raw2 = p.read_text(encoding="utf-8")
    assert raw1 == raw2

    nb = read_notebook(p)
    assert [c.id for c in nb.cells] == ["c000", "c001", "c002", "c003"]
    # Note cell has no redundant solveit metadata at all
    assert nb.cells[0].metadata == {}
    # Prompt cell preserves `msg_type: "prompt"` and AI reply `output`
    assert nb.cells[1].metadata["solveit"] == {"msg_type": "prompt", "output": "Subtract mean, divide by std."}
    # Code cells have outputs stripped, execution_count=None, and sparse metadata (`exported: 1` only where set)
    assert nb.cells[2].outputs == [] and nb.cells[2].execution_count is None
    assert nb.cells[2].metadata["solveit"] == {"exported": 1}
    assert nb.cells[3].outputs == [] and nb.cells[3].execution_count is None
    assert nb.cells[3].metadata == {}
    assert nb.metadata == {"litlib": {"version": 1, "inputs": "xs"}}

    # Round-trip back to SolveIt messages restores prompt reply + exported flag cleanly
    rt_msgs = notebook_to_messages(nb)
    assert rt_msgs[0]["msg_type"] == "note" and rt_msgs[0]["output"] == ""
    assert rt_msgs[1]["msg_type"] == "prompt" and rt_msgs[1]["output"] == "Subtract mean, divide by std."
    assert rt_msgs[2]["msg_type"] == "code" and rt_msgs[2]["exported"] == 1 and rt_msgs[2]["output"] == ""

    # 2. `litlib clean` cleans a dirty notebook edited outside `%return` without losing `litlib` or `prompt` data!
    dirty_p = tmp_path / "notebooks" / "dirty.ipynb"
    c_prompt = new_markdown_cell("Ask AI")
    c_prompt.metadata["solveit"] = {"msg_type": "prompt", "output": "AI answer here", "exported": 0, "pinned": 0}
    c_code = new_code_cell("y = x + 1")
    c_code.execution_count = 42
    c_code.outputs = [nbformat.v4.new_output("stream", name="stdout", text="temp print\n")]
    c_code.metadata["solveit"] = {"msg_type": "code", "exported": 1, "skipped": 0, "output": "temp print\n"}
    c_code.metadata["exported"] = 1  # SolveIt native top-level metadata must be preserved too!
    c_code.metadata["solveit_ai"] = {"custom": True}
    c_code.metadata["execution"] = {"iopub.status.busy": "2026-01-01T00:00:00Z"}
    dirty_nb = new_notebook(
        cells=[c_prompt, c_code],
        metadata={
            "litlib": {"version": 1, "inputs": "x"},
            "solveit": {"dialog_mode": "learning"},
            "kernelspec": {"name": "python3", "display_name": "Python 3"},
        },
    )
    write_notebook(dirty_nb, dirty_p)

    assert cli_main(["clean", "--dir", str(tmp_path)]) == 0
    out1 = capsys.readouterr().out
    assert "Cleaned 1 of 2" in out1  # only dirty.ipynb needed cleaning!

    # Second run is a clean 0-change no-op
    assert cli_main(["clean", "--dir", str(tmp_path)]) == 0
    assert "Cleaned 0 of 2" in capsys.readouterr().out

    cleaned = read_notebook(dirty_p)
    assert [c.id for c in cleaned.cells] == ["c000", "c001"]
    assert cleaned.metadata == {"litlib": {"version": 1, "inputs": "x"}, "solveit": {"dialog_mode": "learning"}}
    assert cleaned.cells[0].metadata["solveit"] == {"msg_type": "prompt", "output": "AI answer here"}
    assert cleaned.cells[1].outputs == [] and cleaned.cells[1].execution_count is None
    assert cleaned.cells[1].metadata == {"solveit": {"exported": 1}, "exported": 1, "solveit_ai": {"custom": True}}


def test_private_underscore_and_archive_restore(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ip, dh, rt = _setup_mock_solveit(tmp_path)

    # 1. `_`-prefixed folders and files are hidden from `iter_notebooks` & search, yet directly callable!
    write_notebook(
        messages_to_notebook([{"msg_type": "note", "content": "Public clean helper"}, {"msg_type": "code", "content": "%return x + 1"}], inputs_spec="x"),
        tmp_path / "notebooks" / "qa" / "step_a.ipynb",
    )
    write_notebook(
        messages_to_notebook([{"msg_type": "note", "content": "Unique beta multiplier"}, {"msg_type": "code", "content": "%return $qa.step_a(x) * 2"}], inputs_spec="x"),
        tmp_path / "notebooks" / "qa" / "step_b.ipynb",
    )
    write_notebook(
        messages_to_notebook([{"msg_type": "note", "content": "Secret private helper"}, {"msg_type": "code", "content": "%return x * 10"}], inputs_spec="x"),
        tmp_path / "notebooks" / "qa" / "_secret.ipynb",
    )
    write_notebook(
        messages_to_notebook([{"msg_type": "note", "content": "Draft experiment"}, {"msg_type": "code", "content": "%return 42"}]),
        tmp_path / "notebooks" / "_drafts" / "exp1.ipynb",
    )
    write_notebook(
        messages_to_notebook([{"msg_type": "code", "content": "%return $qa.step_a(x) + 5"}], inputs_spec="x"),
        tmp_path / "notebooks" / "live_caller.ipynb",
    )

    idx = NotebookIndex(tmp_path)
    assert idx.refresh() == 3  # ONLY qa/step_a, qa/step_b, live_caller (skips _secret.ipynb & _drafts/!)
    assert len(idx.search("secret private")) == 0
    assert len(idx.search("draft experiment")) == 0
    # Explicit calls to `_`-prefixed notebooks still execute normally
    assert ip.run_cell("$qa._secret(3)") == 30
    assert ip.run_cell("$_drafts.exp1()") == 42

    # Compile `qa.step_a` & `qa.step_b` so we can verify compiled cache pruning on archive
    assert ip.run_cell("$qa.step_b(4)") == 10
    assert (tmp_path / ".litlib_cache" / "compiled" / "qa" / "step_a.py").is_file()
    assert (tmp_path / ".litlib_cache" / "compiled" / "qa" / "step_b.py").is_file()

    # 2. `--dry-run` previews without moving, and live-caller check blocks `qa.step_a` (called by `live_caller`)!
    assert cli_main(["archive", "qa/*", "--dry-run", "--dir", str(tmp_path)]) == 0
    dry_out = capsys.readouterr().out
    assert "qa/step_b.ipynb -> _archive/qa/step_b.ipynb" in dry_out
    assert "Skipped $qa.step_a (referenced by: live_caller" in dry_out
    assert (tmp_path / "notebooks" / "qa" / "step_b.ipynb").is_file()  # untouched by dry-run

    # 3. Actual archive (dotted pattern `qa.*`) moves `step_b`, blocks `step_a`, prunes compiled cache & index!
    assert cli_main(["archive", "qa.*", "--dir", str(tmp_path)]) == 0
    arch_out = capsys.readouterr().out
    assert "Archived 1 notebook(s)." in arch_out
    assert (tmp_path / "notebooks" / "_archive" / "qa" / "step_b.ipynb").is_file()
    assert not (tmp_path / "notebooks" / "qa" / "step_b.ipynb").exists()
    assert not (tmp_path / ".litlib_cache" / "compiled" / "qa" / "step_b.py").exists()
    assert (tmp_path / "notebooks" / "qa" / "step_a.ipynb").is_file()  # protected by live_caller!
    assert len(NotebookIndex(tmp_path).search("Unique beta multiplier")) == 0

    # 4. `--force` archives `qa.step_a` even with live caller
    assert cli_main(["archive", "qa.step_a", "--force", "--dir", str(tmp_path)]) == 0
    assert "Archived 1 notebook(s)." in capsys.readouterr().out
    assert (tmp_path / "notebooks" / "_archive" / "qa" / "step_a.ipynb").is_file()
    assert not (tmp_path / ".litlib_cache" / "compiled" / "qa" / "step_a.py").exists()

    # 5. Collision safety: re-creating and archiving `qa/step_a` again writes a timestamped copy (no overwrite!)
    write_notebook(
        messages_to_notebook([{"msg_type": "code", "content": "%return 999"}]),
        tmp_path / "notebooks" / "qa" / "step_a.ipynb",
    )
    assert cli_main(["archive", "qa/step_a", "--force", "--dir", str(tmp_path)]) == 0
    capsys.readouterr()
    archived_step_a = sorted((tmp_path / "notebooks" / "_archive" / "qa").glob("step_a*.ipynb"))
    assert len(archived_step_a) == 2

    # 6. `--restore` brings `qa/step_b` back into `notebooks/qa/` and re-indexes it!
    assert cli_main(["archive", "--restore", "qa/step_b", "--dir", str(tmp_path)]) == 0
    assert "Restored 1 notebook(s)." in capsys.readouterr().out
    assert (tmp_path / "notebooks" / "qa" / "step_b.ipynb").is_file()
    assert not (tmp_path / "notebooks" / "_archive" / "qa" / "step_b.ipynb").exists()
    assert len(NotebookIndex(tmp_path).search("Unique beta multiplier")) == 1

    unload_ipython_extension(ip)


def test_inferred_kwarg_defaults_and_multiline_inputs_sync(tmp_path: Path) -> None:
    ip, dh, rt = _setup_mock_solveit(tmp_path)

    # 1. Calling a brand-new `$scale(xs, factor=2)` infers `factor=2` default automatically!
    ip.run_cell("xs = [1, 2, 3]")
    m_call = dh.add_msg("scaled = $scale(xs, factor=2)", msg_type="code")
    dh.current_id = m_call
    ip.run_cell("scaled = $scale(xs, factor=2)")
    header_m = dh.msgs[1]
    assert "$scale(xs, factor=2)" in header_m["content"]

    ret_m = dh.msgs[-2]
    dh.update_msg(ret_m["id"], content="%return [x * factor for x in xs]")
    dh.current_id = ret_m["id"]
    ip.run_cell("%return [x * factor for x in xs]")

    assert ip.user_ns["scaled"] == [2, 4, 6]
    # Calling without `factor` now uses inferred default `2`!
    assert ip.run_cell("$scale([4, 5])") == [8, 10]
    assert ip.run_cell("$scale([4, 5], factor=10)") == [40, 50]

    # 2. Variable kwarg (`f = 2; $scale_var(xs, factor=f)`) stays required — NEVER freezes a variable's value as a default!
    ip.run_cell("f = 2")
    m_var = dh.add_msg("v = $scale_var(xs, factor=f)", msg_type="code")
    dh.current_id = m_var
    ip.run_cell("v = $scale_var(xs, factor=f)")
    assert "$scale_var(xs, factor)" in dh.msgs[-3]["content"]
    ip.run_cell("%revert")

    # 3. Preserves exact call order (never silently reorders kwargs!)
    bound, spec, _ = rt._bind_arguments(
        (1,),
        {"factor": 2, "data": [10, 20]},
        existing_inputs=None,
        arg_names=("x",),
        kw_literals=("factor",),
    )
    assert bound == {"x": 1, "factor": 2, "data": [10, 20]}
    assert spec == "x, factor, data"

    # 4. Call-boundary arg & type errors raise clean TypeError with `$!` hint and do NOT auto-unfold!
    with pytest.raises(TypeError) as ei_arg:
        ip.run_cell("$scale(xs, x=1)")
    assert "$scale(xs, factor=2)" in str(ei_arg.value)
    assert "$!scale(...)" in str(ei_arg.value)
    assert len(rt._frame_stack) == 0  # did NOT unfold!

    # Explicit `$!scale(xs, x=1)` DOES unfold and adds `x=1` to the inputs (only 1 saved cell since empty blank body was pruned!)
    m_add_kw = dh.add_msg("$!scale(xs, x=1)", msg_type="code")
    dh.current_id = m_add_kw
    ip.run_cell("$!scale(xs, x=1)")
    assert "$scale(xs, x=1)" in dh.msgs[-3]["content"]
    ip.run_cell("%revert")

    # `$!fn(xs, factor=2)` upgrades `(xs, factor)` -> `(xs, factor=2)` when `factor` had no default,
    # while `$!scale(xs, factor=10)` preserves an existing default `factor=2`!
    write_notebook(
        messages_to_notebook([{"msg_type": "code", "content": "%return [x * factor for x in xs]"}], inputs_spec="xs, factor"),
        tmp_path / "notebooks" / "no_dflt.ipynb",
    )
    m_up = dh.add_msg("$!no_dflt(xs, factor=2)", msg_type="code")
    dh.current_id = m_up
    ip.run_cell("$!no_dflt(xs, factor=2)")
    assert "$no_dflt(xs, factor=2)" in dh.msgs[-3]["content"]
    dh.current_id = dh.msgs[-2]["id"]
    ip.run_cell("%return [x * factor for x in xs]")
    assert ip.run_cell("$no_dflt([1, 2])") == [2, 4]

    m_dbg = dh.add_msg("$!no_dflt(xs, factor=10)", msg_type="code")
    dh.current_id = m_dbg
    ip.run_cell("$!no_dflt(xs, factor=10)")
    assert "$no_dflt(xs, factor=2)" in dh.msgs[-3]["content"]
    assert ip.user_ns["factor"] == 10
    ip.run_cell("%revert")

    # 5. Type annotation check catches wrong type at call boundary without unfolding,
    #    and `# inputs:` sharing a cell with body code preserves lines 2+ on `$!` arity mismatch!
    nb_p = tmp_path / "notebooks" / "combo.ipynb"
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "code", "content": "# inputs: xs: list[float], factor: float = 2.0\nscaled = [x * factor for x in xs]"},
                {"msg_type": "code", "content": "%return scaled"},
            ]
        ),
        nb_p,
    )
    with pytest.raises(TypeError) as ei_type:
        ip.run_cell("$combo(xs, factor='two')")
    assert "argument 'factor' expected float, got str" in str(ei_type.value)
    assert "$!combo(...)" in str(ei_type.value)
    assert len(rt._frame_stack) == 0  # did NOT unfold!
    # Valid `int` passes `float` annotation cleanly
    assert ip.run_cell("$combo([1, 2], factor=3)") == [3, 6]

    # Unnamed positional literals must error (never invent `arg0`/`arg2`) when creating or adding parameters!
    with pytest.raises(ValueError, match=r"arguments must be named"):
        ip.run_cell("$brand_new(42)")
    assert len(rt._frame_stack) == 0
    with pytest.raises(ValueError, match=r"arguments must be named"):
        ip.run_cell("$!combo(xs, 3, 99)")
    assert len(rt._frame_stack) == 0

    ip.run_cell("extra = 99")
    m_edit = dh.add_msg("$!combo(xs, 3, extra)", msg_type="code")
    dh.current_id = m_edit
    ip.run_cell("$!combo(xs, 3, extra)")
    unfolded_in = dh.msgs[-3]["content"]
    assert unfolded_in == "# inputs: xs: list[float], factor: float, extra\nscaled = [x * factor for x in xs]"
    ip.run_cell("%revert")

    unload_ipython_extension(ip)


def test_return_type_checking_in_frame_and_compiled(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ip, dh, rt = _setup_mock_solveit(tmp_path)

    # 1. Inside an open frame, `%return "oops" -> int` raises TypeError AND keeps the frame open & unsaved!
    ip.run_cell("n = 5")
    m_call = dh.add_msg("res = $checked_fn(n)", msg_type="code")
    dh.current_id = m_call
    ip.run_cell("res = $checked_fn(n)")
    assert len(rt._frame_stack) == 1
    ret_m = dh.msgs[-2]

    dh.update_msg(ret_m["id"], content="%return 'oops' -> int")
    dh.current_id = ret_m["id"]
    with pytest.raises(TypeError, match=r"\$checked_fn: return value expected int, got str"):
        ip.run_cell("%return 'oops' -> int")
    # Typo in type name (`-> flo`) or non-type (`-> 123`) also yells immediately and keeps the frame open!
    with pytest.raises(TypeError, match=r"invalid return type 'flo'"):
        ip.run_cell("%return 1.5 -> flo")
    with pytest.raises(TypeError, match=r"'123' is not a valid type annotation"):
        ip.run_cell("%return 1.5 -> 123")
    # Frame stayed OPEN, cells were NOT deleted, notebook was NOT saved, and `n` is still bound!
    assert len(rt._frame_stack) == 1
    assert ip.user_ns["n"] == 5
    assert not (tmp_path / "notebooks" / "checked_fn.ipynb").exists()

    # Now fix it so positive `n` returns `int` (passes!) while negative `n` returns `None` (violates `-> int` later!)
    dh.update_msg(ret_m["id"], content="%return (n * 2 if n > 0 else None) -> int")
    ip.run_cell("%return (n * 2 if n > 0 else None) -> int")
    assert len(rt._frame_stack) == 0
    assert ip.user_ns["res"] == 10
    assert ip.run_cell("$checked_fn(7)") == 14

    # 2. On a compiled call, returning the wrong type (`None` for `-> int`) AUTO-UNFOLDS `$checked_fn` inline!
    m_bad = dh.add_msg("bad = $checked_fn(-3)", msg_type="code")
    dh.current_id = m_bad
    ip.run_cell("bad = $checked_fn(-3)")
    assert len(rt._frame_stack) == 1
    assert rt._frame_stack[0].call_name == "checked_fn"
    assert ip.user_ns["n"] == -3
    assert any("↳ `$checked_fn(n)" in m["content"] for m in dh.msgs)
    failing_ret = next(m for m in dh.msgs if "%return (n * 2" in m["content"])
    assert "TypeError" in failing_ret["output"]
    ip.run_cell("%revert")

    unload_ipython_extension(ip)


def test_multiline_setup_no_replay_and_async_multi_dollar_replay(tmp_path: Path) -> None:
    """Setup lines before a single trailing `$` call need no replay; multi-`$` cells replay via `ip.run_cell_async`."""
    import ast
    import asyncio
    import inspect

    ip, dh, rt = _setup_mock_solveit(tmp_path)

    # 1. Setup line + single trailing `$` / `$!` call must NOT trigger `replay_caller` or `dh.run_cells`!
    src = "xs = [1, 2, 3]\nscaled = $qa.scale(xs, factor=2)"
    m_call = dh.add_msg(src, msg_type="code")
    dh.current_id = m_call
    ip.run_cell(src)
    assert len(rt._frame_stack) == 1
    assert rt._frame_stack[0].replay_caller is False
    ret_m = dh.msgs[-2]
    dh.update_msg(ret_m["id"], content="%return [x * factor for x in xs]")
    dh.current_id = ret_m["id"]
    ip.run_cell("%return [x * factor for x in xs]")
    assert ip.user_ns["scaled"] == [2, 4, 6]
    assert dh.run_cells_calls == []

    # Same for `$!qa.scale(xs, factor=2)` with setup line above!
    src_edit = "xs = [1, 2, 3]\nscaled = $!qa.scale(xs, factor=2)"
    m_edit = dh.add_msg(src_edit, msg_type="code")
    dh.current_id = m_edit
    ip.run_cell(src_edit)
    assert len(rt._frame_stack) == 1
    assert rt._frame_stack[0].replay_caller is False
    ret_m2 = dh.msgs[-2]
    dh.current_id = ret_m2["id"]
    ip.run_cell("%return [x * factor for x in xs]")
    assert ip.user_ns["scaled"] == [2, 4, 6]
    assert dh.run_cells_calls == []

    # 2. Genuine multi-`$` cell on an async IPython shell (`run_cell_async`) replays via `ip.run_cell_async`
    #    (never calling `dh.run_cells`, which in SolveIt bypasses `input_transformers_cleanup`!).
    async def run_cell_async(raw_source: str) -> Any:
        code = raw_source
        for tf in ip.input_transformers_cleanup + ip.input_transformers_post:
            code = "".join(tf(code.splitlines(keepends=True)))
        tree = ast.parse(code, mode="exec")
        try:
            res = eval(compile(tree, "<cell>", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT), ip.user_ns, ip.user_ns)
            if inspect.iscoroutine(res):
                await res
        except BaseException as exc:
            handler = ip._custom_exc.get(type(exc))
            if handler is not None:
                handler(ip, type(exc), exc, exc.__traceback__)
            else:
                raise
        await rt.aflush_post_run()

    ip.run_cell_async = run_cell_async  # type: ignore[attr-defined]

    async def _run_multi() -> None:
        multi = "n = 5\ns1 = $qa.double(n)\ns2 = $qa.add_ten(s1)"
        m_multi = dh.add_msg(multi, msg_type="code")
        dh.current_id = m_multi
        await run_cell_async(multi)
        assert len(rt._frame_stack) == 1 and rt._frame_stack[0].call_name == "qa.double"

        ret1 = dh.msgs[-2]
        dh.update_msg(ret1["id"], content="%return n * 2")
        dh.current_id = ret1["id"]
        await run_cell_async("%return n * 2")

        # Automatically replayed via `ip.run_cell_async` -> `$qa.add_ten` unfolded right away, zero `dh.run_cells`!
        assert dh.run_cells_calls == []
        assert len(rt._frame_stack) == 1 and rt._frame_stack[0].call_name == "qa.add_ten"
        assert ip.user_ns["s1"] == 10

        ret2 = dh.msgs[-2]
        dh.update_msg(ret2["id"], content="%return s1 + 10")
        dh.current_id = ret2["id"]
        await run_cell_async("%return s1 + 10")
        assert len(rt._frame_stack) == 0
        assert ip.user_ns["s1"] == 10 and ip.user_ns["s2"] == 20
        assert dh.run_cells_calls == []

        # 3. Multi-`$!` edit cell (`s1 = $!qa.double(n)\ns2 = $!qa.add_ten(s1)`): must unfold `double`, then `add_ten`,
        #    and finish cleanly WITHOUT ping-ponging back into `$!qa.double`!
        multi_edit = "n = 5\ns1 = $!qa.double(n)\ns2 = $!qa.add_ten(s1)"
        m_me = dh.add_msg(multi_edit, msg_type="code")
        dh.current_id = m_me
        await run_cell_async(multi_edit)
        assert len(rt._frame_stack) == 1 and rt._frame_stack[0].call_name == "qa.double"

        ret_e1 = dh.msgs[-2]
        dh.update_msg(ret_e1["id"], content="%return n * 3")
        dh.current_id = ret_e1["id"]
        await run_cell_async("%return n * 3")
        assert len(rt._frame_stack) == 1 and rt._frame_stack[0].call_name == "qa.add_ten"
        assert ip.user_ns["s1"] == 15

        ret_e2 = dh.msgs[-2]
        dh.update_msg(ret_e2["id"], content="%return s1 + 100")
        dh.current_id = ret_e2["id"]
        await run_cell_async("%return s1 + 100")
        assert len(rt._frame_stack) == 0
        assert ip.user_ns["s1"] == 15 and ip.user_ns["s2"] == 115
        assert rt._replay_return_values == {}

    asyncio.run(_run_multi())
    unload_ipython_extension(ip)


def test_named_arguments_matrix_create_call_and_edit(tmp_path: Path) -> None:
    """Exhaustive matrix: variables/attrs/kwargs vs unnamed literals/exprs across create, call, and `$!` edit."""
    from types import SimpleNamespace

    ip, dh, rt = _setup_mock_solveit(tmp_path)
    ip.user_ns["SimpleNamespace"] = SimpleNamespace
    ip.run_cell("xs = [1, 2]; f = 3; extra = 99; obj = SimpleNamespace(vals=[10, 20])")

    # --- A. Creating a brand-new notebook: unnamed positional literals/expressions MUST error ---
    for bad_call in (
        "$fresh(42)",
        "$fresh([1, 2])",
        "$fresh('hi')",
        "$fresh(f + 1)",
        "$fresh(len(xs))",
        "$fresh(xs, 99)",
    ):
        before_msgs = len(dh.msgs)
        with pytest.raises(ValueError, match=r"arguments must be named"):
            ip.run_cell(bad_call)
        assert len(rt._frame_stack) == 0
        assert len(dh.msgs) == before_msgs  # zero stray cells inserted!

    # Positional variable, attribute, keyword literal, and keyword variable ALL succeed on create!
    for good_call, expected_sig in (
        ("$c_var(xs)", "(xs)"),
        ("$c_attr(obj.vals)", "(vals)"),
        ("$c_kwlit(factor=2)", "(factor=2)"),
        ("$c_kwvar(factor=f)", "(factor)"),
        ("$c_mix(xs, factor=2)", "(xs, factor=2)"),
    ):
        m = dh.add_msg(good_call, msg_type="code")
        dh.current_id = m
        ip.run_cell(good_call)
        assert expected_sig in dh.msgs[-3]["content"], f"{good_call} -> {dh.msgs[-3]['content']}"
        ip.run_cell("%revert")
        assert len(rt._frame_stack) == 0

    # --- B. Calling an ALREADY-EXISTING notebook: unnamed positional literals & expressions MUST work ---
    write_notebook(
        messages_to_notebook([{"msg_type": "code", "content": "%return [x * factor for x in xs]"}], inputs_spec="xs, factor=2"),
        tmp_path / "notebooks" / "existing_fn.ipynb",
    )
    assert ip.run_cell("$existing_fn([1, 2], 1 + 2)") == [3, 6]
    assert ip.run_cell("$existing_fn([1, 2])") == [2, 4]

    # --- C. `$!` editing an existing notebook ---
    # 1. Existing positions accept unnamed literals (reusing existing param names `xs`, `factor`)
    m_e1 = dh.add_msg("$!existing_fn([5, 6], 4)", msg_type="code")
    dh.current_id = m_e1
    ip.run_cell("$!existing_fn([5, 6], 4)")
    assert "$existing_fn(xs, factor=2)" in dh.msgs[-3]["content"]
    assert ip.user_ns["xs"] == [5, 6] and ip.user_ns["factor"] == 4
    ip.run_cell("%revert")

    # 2. Adding a NEW parameter with an unnamed positional literal/expr MUST error
    for bad_add in ("$!existing_fn(xs, 3, 99)", "$!existing_fn(xs, 3, f + 1)"):
        with pytest.raises(ValueError, match=r"arguments must be named"):
            ip.run_cell(bad_add)
        assert len(rt._frame_stack) == 0

    # 3. Adding a NEW parameter via positional variable, keyword literal, or keyword variable MUST work
    for good_add, expected_sig in (
        ("$!existing_fn(xs, 3, extra)", "(xs, factor, extra)"),
        ("$!existing_fn(xs, 3, extra=99)", "(xs, factor=2, extra=99)"),
        ("$!existing_fn(xs, 3, extra=f)", "(xs, factor, extra)"),
    ):
        m = dh.add_msg(good_add, msg_type="code")
        dh.current_id = m
        ip.run_cell(good_add)
        assert expected_sig in dh.msgs[-3]["content"], f"{good_add} -> {dh.msgs[-3]['content']}"
        ip.run_cell("%revert")

    # 4. Shrinking arity with a positional literal on an existing position reuses the existing param name (`xs`)
    write_notebook(
        messages_to_notebook([{"msg_type": "code", "content": "%return xs"}], inputs_spec="xs, factor"),
        tmp_path / "notebooks" / "shrink_fn.ipynb",
    )
    m_sh = dh.add_msg("$!shrink_fn([7, 8])", msg_type="code")
    dh.current_id = m_sh
    ip.run_cell("$!shrink_fn([7, 8])")
    assert "$shrink_fn(xs)" in dh.msgs[-3]["content"]
    assert ip.user_ns["xs"] == [7, 8]
    ip.run_cell("%revert")

    unload_ipython_extension(ip)


def test_dollar_tab_completion_and_ipython_completer(tmp_path: Path) -> None:
    write_notebook(
        messages_to_notebook([{"msg_type": "code", "content": "%return 1"}]),
        tmp_path / "notebooks" / "top_fn.ipynb",
    )
    write_notebook(
        messages_to_notebook([{"msg_type": "code", "content": "%return 2"}]),
        tmp_path / "notebooks" / "qa" / "clean_pos.ipynb",
    )
    write_notebook(
        messages_to_notebook([{"msg_type": "code", "content": "%return 3"}]),
        tmp_path / "notebooks" / "qa" / "scale.ipynb",
    )
    write_notebook(
        messages_to_notebook([{"msg_type": "code", "content": "%return 4"}]),
        tmp_path / "notebooks" / "qa" / "sub" / "deep.ipynb",
    )
    # `_`-prefixed private notebooks must NOT pollute completions
    write_notebook(
        messages_to_notebook([{"msg_type": "code", "content": "%return 5"}]),
        tmp_path / "notebooks" / "_archive" / "old.ipynb",
    )

    rt = LitlibRuntime(root_dir=tmp_path)
    assert rt.complete_dollar("plain_var") is None
    assert rt.complete_dollar('$') == ("", [("top_fn", "function"), ("qa.", "module")])
    assert rt.complete_dollar("res = $qa.") == ("", [("clean_pos", "function"), ("scale", "function"), ("sub.", "module")])
    assert rt.complete_dollar("res = $qa.cl") == ("cl", [("clean_pos", "function")])
    assert rt.complete_dollar("$!qa.s") == ("s", [("scale", "function"), ("sub.", "module")])
    assert rt.complete_dollar("$qa.sub.") == ("", [("deep", "function")])

    # Also exercise real IPython `IPCompleter.completions(...)` when IPython is installed!
    try:
        from IPython.core.completer import provisionalcompleter
        from IPython.core.interactiveshell import InteractiveShell
    except ImportError:
        return
    shell = InteractiveShell()
    try:
        rt_ip = load_ipython_extension(shell)
        rt_ip.root_dir = tmp_path.resolve()
        rt_ip.index = NotebookIndex(tmp_path)
        with provisionalcompleter():
            c_root = [(c.start, c.end, c.text, c.type) for c in shell.Completer.completions("$", 1)]
            assert c_root == [(1, 1, "top_fn", "function"), (1, 1, "qa.", "module")]
            c_qa = [(c.start, c.end, c.text, c.type) for c in shell.Completer.completions("x = $qa.cl", 10)]
            assert c_qa == [(8, 10, "clean_pos", "function")]
            c_edit = [(c.start, c.end, c.text, c.type) for c in shell.Completer.completions("$!qa.", 5)]
            assert [(c.text, c.type) for c in shell.Completer.completions("$!qa.", 5)] == [
                ("clean_pos", "function"),
                ("scale", "function"),
                ("sub.", "module"),
            ]
            assert c_edit[0][:2] == (5, 5)
            # Empty namespace (`$empty.` or `$qa.zzz`) must return ZERO suggestions (no file/Jedi fallback noise!)
            shell.user_ns["empty"] = {"a": 1}
            assert list(shell.Completer.completions("$empty.", 7)) == []
            assert list(shell.Completer.completions("$qa.zzz", 7)) == []
    finally:
        unload_ipython_extension(shell)


def test_litlib_extract_atomic_refactor_and_rollback(tmp_path: Path) -> None:
    import asyncio

    ip, dh, rt = _setup_mock_solveit(tmp_path)
    litlib_extract = ip.user_ns["litlib_extract"]

    # Parent dialog has setup cell + 3 cells to refactor + trailing cell
    m_top = dh.add_msg("raw = [1, -2, 3, -4]", msg_type="code")
    m1 = dh.add_msg("Filter out non-positive integers.", msg_type="note")
    m2 = dh.add_msg("positives = [x for x in raw if x > 0]", msg_type="code", output="noisy stdout", exported=1)
    m3 = dh.add_msg("assert len(positives) >= 0", msg_type="code", exported=0)
    m_end = dh.add_msg("print(cleaned)", msg_type="code")

    # 1. Extract `[m1, m2, m3]` -> `$stats.clean_pos(raw: list[int]) -> list[int]`
    summary = asyncio.run(
        litlib_extract(
            "stats.clean_pos",
            [m1, m2, m3],
            inputs="raw: list[int]",
            return_expr="positives",
            return_type="list[int]",
            assign="cleaned",
        )
    )
    assert "$stats.clean_pos(raw: list[int]) -> list[int]" in summary
    assert "cleaned = $stats.clean_pos(raw)" in summary

    # Dialog cells `[m1, m2, m3]` were atomically replaced in-place between `m_top` and `m_end`!
    assert len(dh.msgs) == 3
    assert dh.msgs[0]["id"] == m_top
    assert dh.msgs[1]["content"] == "cleaned = $stats.clean_pos(raw)"
    assert dh.msgs[2]["id"] == m_end

    # Saved `.ipynb` is git-clean, searchable, and immediately callable with selective export & return type!
    nb = read_notebook(tmp_path / "notebooks" / "stats" / "clean_pos.ipynb")
    assert nb.metadata["litlib"]["inputs"] == "raw: list[int]"
    assert [c.id for c in nb.cells] == ["c000", "c001", "c002", "c003", "c004"]
    assert nb.cells[1].source == "# inputs: raw: list[int]"
    assert nb.cells[2].outputs == []
    assert ip.run_cell("$stats.clean_pos([5, -1, 8])") == [5, 8]
    assert "stats.clean_pos" in ip.user_ns["litlib_search"]("non-positive integers", prefix="stats")

    # 2. Overwrite guard refuses to clobber existing `$stats.clean_pos` unless `overwrite=True`
    with pytest.raises(FileExistsError):
        asyncio.run(litlib_extract("stats.clean_pos", [m_top]))

    # 3. SyntaxError rollback: broken code rolls back file creation and leaves dialog cells untouched!
    m_bad = dh.add_msg("def broken(:\n    pass", msg_type="code")
    before_len = len(dh.msgs)
    with pytest.raises(SyntaxError):
        asyncio.run(litlib_extract("stats.broken_fn", [m_bad], return_expr="1"))
    assert len(dh.msgs) == before_len
    assert not (tmp_path / "notebooks" / "stats" / "broken_fn.ipynb").exists()

    # 4. Managed `CRAFT.ipynb` guide exposes `&litlib_extract` and omits raw `view_dlg`
    from litlib.cli import init_workspace
    init_workspace(tmp_path)
    craft_txt = "\n".join(c.source for c in read_notebook(tmp_path / "CRAFT.ipynb").cells)
    assert "&litlib_extract" in craft_txt and "&litlib_search" in craft_txt and "&litlib_read" in craft_txt
    assert "view_dlg" not in craft_txt

    unload_ipython_extension(ip)


def test_caller_output_preserved_on_replay_print_and_bare_expr(tmp_path: Path) -> None:
    """Replayed `print(...)` after `$fn(...)` and bare `$fn(...)` expressions write their output to the caller cell."""
    ip, dh, _rt = _setup_mock_solveit(tmp_path)

    # 1. Multi-line caller with `print(...)` after `$pair(x)` -> stdout lands in caller cell's `output`!
    ip.user_ns["x"] = 3
    m_call = dh.add_msg('a, b = $pair(x)\nprint(f"pair={a},{b}")', msg_type="code")
    dh.current_id = m_call
    ip.run_cell('a, b = $pair(x)\nprint(f"pair={a},{b}")')

    body_m = dh.msgs[-2]
    dh.update_msg(body_m["id"], content="%return (x, x * 2)")
    dh.current_id = body_m["id"]
    ip.run_cell("%return (x, x * 2)")

    caller_after = dh.read_msgid(m_call)
    assert caller_after is not None
    out1 = json.loads(caller_after.get("output") or "[]")
    assert out1 == [{"output_type": "stream", "name": "stdout", "text": "pair=3,6\n"}]
    assert ip.user_ns["a"] == 3 and ip.user_ns["b"] == 6

    # 2. Bare `$inc(x)` expression (no assignment) -> Jupyter `execute_result` lands in caller cell's `output`!
    m_bare = dh.add_msg("$inc(x)", msg_type="code")
    dh.current_id = m_bare
    ip.run_cell("$inc(x)")
    body_m2 = dh.msgs[-2]
    dh.update_msg(body_m2["id"], content="%return x + 1")
    dh.current_id = body_m2["id"]
    ip.run_cell("%return x + 1")

    bare_after = dh.read_msgid(m_bare)
    assert bare_after is not None
    out2 = json.loads(bare_after.get("output") or "[]")
    assert out2[0]["output_type"] == "execute_result"
    assert out2[0]["data"]["text/plain"] == "4"

    unload_ipython_extension(ip)


def test_copyable_call_snippet_tuple_types_and_strict_input_typing(tmp_path: Path) -> None:
    """Click-to-copy strips types/`-> T`, fixed tuples validate elements, and `%return` enforces `# inputs:` strictly."""
    import asyncio
    from litlib.transform import format_call_snippet

    # 1. Runnable call snippet formatting (display keeps full signature, click-to-copy stays valid Python!)
    assert format_call_snippet("clean_pos", "(xs) -> list[int]") == "$clean_pos(xs)"
    assert (
        format_call_snippet("qa.scale", "(xs: list[float], factor: float = 2.0) -> list[float]")
        == "$qa.scale(xs, factor=2.0)"
    )
    assert format_call_snippet("ml.fit_line", "(xs, ys) -> tuple[float, float]") == "$ml.fit_line(xs, ys)"
    assert format_call_snippet("no_args", "() -> int") == "$no_args()"

    ip, dh, rt = _setup_mock_solveit(tmp_path)

    # 2. Fixed-length `tuple[float, float]` validation vs variadic `tuple[int, ...]`
    assert rt._matches_annotation((1.5, 2), tuple[float, float]) is True
    assert rt._matches_annotation((1.5, "bad"), tuple[float, float]) is False
    assert rt._matches_annotation((1.5, 2.0, 3.0), tuple[float, float]) is False
    assert rt._matches_annotation((1, 2, 3), tuple[int, ...]) is True

    # 3. Typo in `# inputs:` (`flo`) raises TypeError on `%return` and keeps frame open!
    ip.user_ns["xs"] = [1, 2, 3]
    m_call = dh.add_msg("res = $scale(xs, factor=2.0)", msg_type="code")
    dh.current_id = m_call
    ip.run_cell("res = $scale(xs, factor=2.0)")
    body_m = dh.msgs[-2]
    dh.update_msg(body_m["id"], content="# inputs: xs: list[int], factor: flo = 2.0\nout = [x * factor for x in xs]")
    dh.current_id = body_m["id"]
    ip.run_cell("out = [x * factor for x in xs]")
    ret_mid = dh.add_msg("%return out -> list[float]", msg_type="code", msgid=body_m["id"], position="after")
    dh.current_id = ret_mid
    with pytest.raises(TypeError, match="invalid input type 'flo'"):
        ip.run_cell("%return out -> list[float]")
    assert len(rt._frame_stack) == 1  # frame stayed open!

    # Fix typo -> succeeds and saves cleanly
    dh.update_msg(body_m["id"], content="# inputs: xs: list[int], factor: float = 2.0\nout = [x * float(factor) for x in xs]")
    dh.current_id = body_m["id"]
    ip.run_cell("out = [x * float(factor) for x in xs]")
    dh.current_id = ret_mid
    assert ip.run_cell("%return out -> list[float]") == [2.0, 4.0, 6.0]
    assert len(rt._frame_stack) == 0

    # Verify search card displays full `-> list[float]` yet `onclick` copies runnable `$scale(xs, factor=2.0)`!
    sr_html = rt.search("scale")._repr_html_()
    assert "list[float]" in sr_html
    assert 'writeText(&quot;$scale(xs, factor=2.0)&quot;)' in sr_html

    # 4. `$!scale(xs, factor="3")` unfolds with mismatch warning; `%return` rejects stale `float` until widened!
    m_edit = dh.add_msg('res2 = $!scale(xs, factor="3")', msg_type="code")
    dh.current_id = m_edit
    ip.run_cell('res2 = $!scale(xs, factor="3")')
    hdr_m = next(m for m in dh.msgs if (m.get("meta") or {}).get("litlib_role") == "header" and "$scale" in m["content"])
    assert "Type mismatch" in hdr_m["content"] and "`factor`" in hdr_m["content"]

    edit_body = next(m for m in dh.msgs if "# inputs: xs: list[int], factor: float = 2.0" in m["content"])
    edit_ret = next(m for m in dh.msgs if m["content"].strip().startswith("%return out"))
    dh.current_id = edit_body["id"]
    ip.run_cell("out = [x * float(factor) for x in xs]")
    dh.current_id = edit_ret["id"]
    with pytest.raises(TypeError, match="doesn't match annotation 'float'"):
        ip.run_cell("%return out -> list[float]")
    assert len(rt._frame_stack) == 1  # frame stayed open!

    # Widen `# inputs:` -> succeeds and `$scale(xs, factor="4")` now works directly!
    dh.update_msg(
        edit_body["id"],
        content="# inputs: xs: list[int], factor: float | str = 2.0\nout = [x * float(factor) for x in xs]",
    )
    dh.current_id = edit_ret["id"]
    assert ip.run_cell("%return out -> list[float]") == [3.0, 6.0, 9.0]
    assert ip.run_cell('$scale([1, 2], factor="4")') == [4.0, 8.0]

    # 5. Metadata-only typed notebook (e.g. from `&litlib_extract`) surfaces `# inputs:` on `$!`,
    #    and deleting that `# inputs:` cell drops the annotations cleanly!
    litlib_extract = ip.user_ns["litlib_extract"]
    m_src = dh.add_msg("y = [v + 1 for v in scores]", msg_type="code")
    asyncio.run(litlib_extract("bump", [m_src], inputs="scores: list[int]", return_expr="y", replace=False))
    ip.user_ns["scores"] = [10, 20]
    m_bump_edit = dh.add_msg("$!bump(scores)", msg_type="code")
    dh.current_id = m_bump_edit
    ip.run_cell("$!bump(scores)")
    surfaced = [m for m in dh.msgs if m["content"].strip() == "# inputs: scores: list[int]"]
    assert len(surfaced) == 1
    # Delete the surfaced `# inputs:` cell -> `%return` clears annotations so `$bump("hi")` (or tuple) isn't blocked by `list[int]`!
    dh.del_msgs([surfaced[0]["id"]])
    bump_ret = next(m for m in dh.msgs if m["content"].strip() == "%return y")
    dh.current_id = bump_ret["id"]
    ip.run_cell("y = [v + 1 for v in scores]")
    assert ip.run_cell("%return y") == [11, 21]
    saved_bump = read_notebook(tmp_path / "notebooks" / "bump.ipynb")
    assert saved_bump.metadata.get("litlib", {}).get("inputs") == "scores"

    unload_ipython_extension(ip)


def test_inline_call_site_type_annotations(tmp_path: Path) -> None:
    """`$fn(xs: list[float], factor: float = 2.0)` creates typed helpers, `$` asserts match, and `$!` updates types."""
    # 1. Transform preserves slices, dicts, lambdas, and walrus while stripping inline call-site input & return annotations
    t1 = transform_source("scaled = $tyqa.scale(xs: list[float], factor: float = 2.0) -> list[float]")
    assert "_arg_types=('list[float]',)" in t1
    assert "_kw_types={'factor': 'float'}" in t1
    assert "_kw_literals=('factor',)" in t1
    assert "_return_type='list[float]'" in t1
    # `%return $child(x) -> float` binds `-> float` to `%return`, NOT `$child`!
    t_ret = transform_source("%return $child(x) -> float")
    assert "return_type='float'" in t_ret and "_return_type=" not in t_ret
    t2 = transform_source("res = $fn(arr[1:3], {'a': 1}, lambda z: z + 1)")
    assert "_arg_types" not in t2 and "_kw_types" not in t2 and "_return_type" not in t2

    ip, dh, rt = _setup_mock_solveit(tmp_path)
    ip.user_ns["xs"] = [1.0, 2.0, 3.0]

    # 2. Typo or runtime mismatch on inline call-site input/return annotation fails fast BEFORE unfolding!
    with pytest.raises(TypeError, match="invalid input type 'flo'"):
        ip.run_cell("$bad_typo(xs: flo)")
    assert len(rt._frame_stack) == 0
    with pytest.raises(TypeError, match="invalid return type 'flo'"):
        ip.run_cell("$bad_ret(xs) -> flo")
    assert len(rt._frame_stack) == 0
    with pytest.raises(TypeError, match="doesn't match annotation 'int'"):
        ip.run_cell("$bad_val(xs: int)")
    assert len(rt._frame_stack) == 0

    # 3. Create new helper with inline input + `-> ReturnType`: header shows `-> list[float]`,
    #    scaffold stays clean `%return `, and `%return <expr>` automatically inherits & persists `-> list[float]`!
    m_new = dh.add_msg("scaled = $scale(xs: list[float], factor: float = 2.0) -> list[float]", msg_type="code")
    dh.current_id = m_new
    ip.run_cell("scaled = $scale(xs: list[float], factor: float = 2.0) -> list[float]")
    assert len(rt._frame_stack) == 1
    assert rt._frame_stack[0].inputs_spec == "xs: list[float], factor: float = 2.0"
    hdr_new = next(m for m in dh.msgs if (m.get("meta") or {}).get("litlib_role") == "header")
    assert "-> list[float]" in hdr_new["content"]
    # Clean 3-cell new scaffold: header + blank body + footer (no empty `%return ` clutter!)
    body_new = next(m for m in dh.msgs if (m.get("meta") or {}).get("litlib_role") == "body")
    assert body_new["content"] == ""
    dh.update_msg(body_new["id"], content="%return [x * float(factor) for x in xs]")
    dh.current_id = body_new["id"]
    assert ip.run_cell("%return [x * float(factor) for x in xs]") == [2.0, 4.0, 6.0]
    saved_scale = read_notebook(tmp_path / "notebooks" / "scale.ipynb")
    assert any("-> list[float]" in c.source for c in saved_scale.cells)
    # Typed inputs always persist `# inputs: ...` on first save (symmetric with `-> ReturnType`)!
    assert any(c.source.strip() == "# inputs: xs: list[float], factor: float = 2.0" for c in saved_scale.cells)

    # 4. Calling existing `$scale(...)`:
    #    - Plain call without annotations works & enforces types
    assert ip.run_cell("$scale([2.0, 3.0])") == [4.0, 6.0]
    #    - Matching call-site input + return annotations pass cleanly (whitespace-insensitive!)
    assert ip.run_cell("$scale(xs: list[float], factor: float = 3.0) -> list[float]") == [3.0, 6.0, 9.0]
    #    - Diverging input annotation raises TypeError with `$!` hint and does NOT unfold!
    with pytest.raises(TypeError, match="does not match existing 'xs: list\\[float\\]'"):
        ip.run_cell("$scale(xs: list[int], factor=2.0)")
    #    - Diverging return annotation raises TypeError with `$!` hint and does NOT unfold!
    with pytest.raises(TypeError, match="call-site return annotation '-> tuple\\[float, ...\\]' does not match"):
        ip.run_cell("$scale(xs) -> tuple[float, ...]")
    assert len(rt._frame_stack) == 0

    # 5. `$!` with inline input + `-> ReturnType` UPDATES both input types and unfolded `%return` line!
    m_edit = dh.add_msg('scaled2 = $!scale(xs, factor: float | str = "3") -> tuple[float, ...]', msg_type="code")
    dh.current_id = m_edit
    ip.run_cell('scaled2 = $!scale(xs, factor: float | str = "3") -> tuple[float, ...]')
    assert len(rt._frame_stack) == 1
    assert rt._frame_stack[0].inputs_spec == "xs: list[float], factor: float | str = 2.0"
    ret_m2 = next(m for m in dh.msgs if m["content"].strip().startswith("%return [x * float(factor)"))
    assert ret_m2["content"].endswith("-> tuple[float, ...]")
    # Update expression to actually return a tuple matching `-> tuple[float, ...]`
    dh.update_msg(ret_m2["id"], content="%return tuple(x * float(factor) for x in xs) -> tuple[float, ...]")
    dh.current_id = ret_m2["id"]
    assert ip.run_cell("%return tuple(x * float(factor) for x in xs) -> tuple[float, ...]") == (3.0, 6.0, 9.0)
    # Now both plain call and matching `-> tuple[float, ...]` pass!
    assert ip.run_cell('$scale([1.0, 2.0], factor="4")') == (4.0, 8.0)
    assert ip.run_cell('$scale(xs, factor: float|str = "5") -> tuple[float, ...]') == (5.0, 10.0, 15.0)

    unload_ipython_extension(ip)


def test_compiled_module_level_hoisting_preserves_class_identity_and_dollar_methods(tmp_path: Path) -> None:
    """Hoisted `import`/`class`/`def` preserve class identity (`is`/`isinstance`), allow `$` in methods, and keep closures safe."""
    ip, dh, rt = _setup_mock_solveit(tmp_path)

    # 1. Create `$toy.scale(xs, factor=2.0)` helper
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "code", "content": "%return [x * factor for x in xs]"},
            ],
            inputs_spec="xs: list[float], factor: float = 2.0",
        ),
        tmp_path / "notebooks" / "toy" / "scale.ipynb",
    )

    # 2. Create pure-`$` class notebook `RunningStats = $toy.RunningStats()` with method calling `$toy.scale(...)`!
    write_notebook(
        messages_to_notebook(
            [
                {
                    "msg_type": "code",
                    "content": (
                        "from dataclasses import dataclass, field\n\n"
                        "@dataclass\n"
                        "class RunningStats:\n"
                        "    values: list[float] = field(default_factory=list)\n\n"
                        "    def add(self, x: float) -> None:\n"
                        "        self.values.append(x)\n\n"
                        "    def scaled(self, factor: float = 2.0) -> list[float]:\n"
                        "        return $toy.scale(self.values, factor=factor)"
                    ),
                    "exported": 1,
                },
                {"msg_type": "code", "content": "assert RunningStats([1.0]).values == [1.0]"},
                {"msg_type": "code", "content": "%return RunningStats"},
            ],
            inputs_spec="",
        ),
        tmp_path / "notebooks" / "toy" / "RunningStats.ipynb",
    )

    cls1 = ip.run_cell("$toy.RunningStats()")
    cls2 = ip.run_cell("$toy.RunningStats()")
    assert cls1 is cls2  # exact same class object across calls!
    rs1 = cls1([1.0, 2.0])
    rs2 = cls2([3.0])
    assert isinstance(rs1, cls2) and type(rs1) is type(rs2)
    rs1.add(4.0)
    assert rs1.scaled(factor=3.0) == [3.0, 6.0, 12.0]

    # 3. Closure safety: helper `def` referencing an input parameter stays inside `_litlib_entry` (not hoisted!)
    write_notebook(
        messages_to_notebook(
            [
                {
                    "msg_type": "code",
                    "content": "from typing import Sequence\ndef add_offset(v: float) -> float:\n    return v + offset",
                },
                {"msg_type": "code", "content": "%return [add_offset(v) for v in xs]"},
            ],
            inputs_spec="xs: Sequence[float], offset: float = 1.0",
        ),
        tmp_path / "notebooks" / "toy" / "shift.ipynb",
    )
    assert ip.run_cell("$toy.shift([10.0, 20.0], offset=5.0)") == [15.0, 25.0]
    compiled_shift = (tmp_path / ".litlib_cache" / "compiled" / "toy" / "shift.py").read_text(encoding="utf-8")
    assert "from typing import Sequence" in compiled_shift.split("def _litlib_entry")[0]  # import hoisted!
    assert "def add_offset" in compiled_shift.split("def _litlib_entry")[1]  # closure NOT hoisted!

    unload_ipython_extension(ip)


def test_move_notebooks_token_safe_and_live_dialog(tmp_path: Path) -> None:
    """`move_notebooks`, `litlib mv`, and `&litlib_mv` rewrite `$` calls + `$prefix."q"` token-safely."""
    import asyncio

    from litlib.resolver import archive_notebooks, move_notebooks, rewrite_call_refs

    # 1. Token-safe `rewrite_call_refs` skips strings/comments and rewrites nested calls + prefixed searches
    sample = (
        'doc = "$_toy.scale(xs) and $_toy.\\"scale\\""\n'
        "raw = '''$!_toy.scale(xs)'''\n"
        '# comment: $_toy.scale(xs) $_toy."scale"\n'
        "a = $_toy.scale(xs)\n"
        "b = $!_toy.scale(xs)\n"
        "c = $outer($_toy.scale(xs), '$_toy.scale(xs)')\n"
        's1 = $_toy."scale"\n'
        "s2 = $_toy.sub.'norm'\n"
    )
    rewritten = rewrite_call_refs(
        sample,
        {"_toy.scale": "toy.scale"},
        tmp_path,
        prefix_map={"_toy": "toy"},
    )
    assert 'doc = "$_toy.scale(xs) and $_toy.\\"scale\\""' in rewritten
    assert "raw = '''$!_toy.scale(xs)'''" in rewritten
    assert '# comment: $_toy.scale(xs) $_toy."scale"' in rewritten
    assert "a = $toy.scale(xs)" in rewritten
    assert "b = $!toy.scale(xs)" in rewritten
    assert "c = $outer($toy.scale(xs), '$_toy.scale(xs)')" in rewritten
    assert 's1 = $toy."scale"' in rewritten
    assert "s2 = $toy.sub.'norm'" in rewritten

    # 2. Folder move (`_toy` -> `toy`) updates disk callers, prunes stale cache, preserves strings/comments
    scale_nb = tmp_path / "notebooks" / "_toy" / "scale.ipynb"
    norm_nb = tmp_path / "notebooks" / "_toy" / "normalize.ipynb"
    caller_nb = tmp_path / "notebooks" / "pipeline.ipynb"
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Scale values by factor."},
                {"msg_type": "code", "content": "%return [x * factor for x in xs]"},
            ],
            inputs_spec="xs, factor=2.0",
        ),
        scale_nb,
    )
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Normalize using sibling scale helper."},
                {"msg_type": "code", "content": "s = $.scale(xs, factor=1.0)\n%return [x / sum(s) for x in s]"},
            ],
            inputs_spec="xs",
        ),
        norm_nb,
    )
    write_notebook(
        messages_to_notebook(
            [
                {
                    "msg_type": "code",
                    "content": (
                        "# note $_toy.scale(xs)\n"
                        'label = "$_toy.scale(xs)"\n'
                        'hits = $_toy."scale"\n'
                        "%return $_toy.normalize(xs)"
                    ),
                }
            ],
            inputs_spec="xs",
        ),
        caller_nb,
    )
    stale_cache = tmp_path / ".litlib_cache" / "compiled" / "_toy" / "scale.py"
    stale_cache.parent.mkdir(parents=True, exist_ok=True)
    stale_cache.write_text("# stale\n", encoding="utf-8")

    # Dry run leaves files intact
    dry = move_notebooks(tmp_path, "_toy", "toy", dry_run=True)
    assert len(dry["moved"]) == 2
    assert scale_nb.is_file()
    assert stale_cache.is_file()

    # Real folder move
    res = move_notebooks(tmp_path, "_toy", "toy")
    assert len(res["moved"]) == 2
    assert not scale_nb.exists()
    assert (tmp_path / "notebooks" / "toy" / "scale.ipynb").is_file()
    assert (tmp_path / "notebooks" / "toy" / "normalize.ipynb").is_file()
    assert not stale_cache.exists()

    caller_src = read_notebook(caller_nb).cells[0].source
    assert "# note $_toy.scale(xs)" in caller_src
    assert 'label = "$_toy.scale(xs)"' in caller_src
    assert 'hits = $toy."scale"' in caller_src
    assert "%return $toy.normalize(xs)" in caller_src

    # Moving the whole folder `_toy` -> `toy` preserves sibling relative `$.scale(...)`!
    norm_src = read_notebook(tmp_path / "notebooks" / "toy" / "normalize.ipynb").cells[1].source
    assert "$.scale(xs, factor=1.0)" in norm_src

    # 3. Token-safe `_find_live_callers`: string/comment mentions must NOT block archiving
    mention_only = tmp_path / "notebooks" / "notes_only.ipynb"
    write_notebook(
        messages_to_notebook(
            [{"msg_type": "code", "content": '# $math.scale(xs)\ns = "$math.scale(xs)"\n%return s'}],
            inputs_spec="",
        ),
        mention_only,
    )
    # Move `toy.scale` -> `math.scale` via CLI `litlib mv`
    assert cli_main(["mv", "toy.scale", "math.scale", "--dir", str(tmp_path)]) == 0
    assert (tmp_path / "notebooks" / "math" / "scale.ipynb").is_file()
    assert "$math.scale(xs, factor=1.0)" in read_notebook(tmp_path / "notebooks" / "toy" / "normalize.ipynb").cells[1].source

    # Archiving `math.scale` is blocked by `toy.normalize`, NOT `notes_only`
    arch_dry = archive_notebooks(tmp_path, ["math.scale"], dry_run=True)
    assert arch_dry["blocked"] == {"math.scale": ["toy.normalize"]}

    # 4. Live dialog `&litlib_mv` (`rt.amove`) rewrites live cells via dialoghelper & refreshes index
    dh = MockDialogHelper()
    dev_nb_path = tmp_path / "notebooks" / "litlib" / "_dev.ipynb"
    write_notebook(
        messages_to_notebook([{"msg_type": "code", "content": "$math.scale([1, 2])"}]),
        dev_nb_path,
    )
    mid_call = dh.add_msg('$math.scale(xs)\n# keep $math.scale(xs)\nmsg = "$math.scale(xs)"', msg_type="code")
    mid_search = dh.add_msg('$math."scale"', msg_type="code")

    ip = MockIPython()
    rt = LitlibRuntime(root_dir=tmp_path, ip=ip, dialoghelper=dh)
    rt._current_dialog_path = lambda: str(dev_nb_path)  # type: ignore[method-assign]

    out = asyncio.run(rt.amove("math", "vec"))
    assert "Moved 1 notebook(s)." in out
    assert "Updated 2 cell(s) in current dialog live via dialoghelper" in out
    assert (tmp_path / "notebooks" / "vec" / "scale.ipynb").is_file()
    # Live dialog cells were updated via dialoghelper (not overwritten on disk)
    assert "$vec.scale(xs)" in dh.read_msg(id=mid_call)["content"]
    assert "# keep $math.scale(xs)" in dh.read_msg(id=mid_call)["content"]
    assert 'msg = "$math.scale(xs)"' in dh.read_msg(id=mid_call)["content"]
    assert dh.read_msg(id=mid_search)["content"] == '$vec."scale"'
    assert "$math.scale([1, 2])" in read_notebook(dev_nb_path).cells[0].source
    # Index refreshed to point at `vec.scale`
    hits = rt.index.search("scale", prefix="vec")
    assert any(h.call_name == "vec.scale" for h in hits.hits)


def test_craft_and_spec_stay_in_sync() -> None:
    """Guard against drift: CLI subcommands, `&litlib_*` AI tools, and modules stay synced in CRAFT + LITLIB_SPEC."""
    import argparse

    from litlib.cli import build_craft_notebook, build_parser

    # 1. Inspect every registered CLI subcommand from `build_parser()`
    parser = build_parser()
    subcommands: set[str] = set()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            subcommands.update(action.choices.keys())
    assert subcommands

    # 2. Inspect every `litlib_*` tool injected by `load_ipython_extension`
    ip = MockIPython()
    load_ipython_extension(ip)
    ai_tools = {k for k in ip.user_ns if k.startswith("litlib_") and callable(ip.user_ns[k])}
    unload_ipython_extension(ip)
    assert ai_tools

    # 3. Verify `CRAFT.ipynb` managed guide documents every CLI subcommand + AI tool & stays compact
    craft_nb = build_craft_notebook(LitlibConfig())
    guide = next(c.source for c in craft_nb.cells if c.cell_type == "markdown")
    assert len(guide) <= 4000, f"CRAFT.ipynb guide grew too large ({len(guide)} chars); keep user context lean!"
    for cmd in subcommands:
        assert f"litlib {cmd}" in guide, f"CLI subcommand `litlib {cmd}` missing from CRAFT.ipynb guide"
    for tool in ai_tools:
        assert f"&{tool}" in guide, f"AI tool `&{tool}` missing from CRAFT.ipynb guide"

    # 4. If `LITLIB_SPEC.md` is present at repo root, verify CLI subcommands, AI tools, and src/litlib/*.py modules
    repo_root = Path(__file__).resolve().parent.parent
    spec_path = repo_root / "LITLIB_SPEC.md"
    if spec_path.is_file():
        spec = spec_path.read_text(encoding="utf-8")
        for cmd in subcommands:
            assert f"litlib {cmd}" in spec, f"CLI subcommand `litlib {cmd}` missing from LITLIB_SPEC.md"
        for tool in ai_tools:
            assert f"&{tool}" in spec, f"AI tool `&{tool}` missing from LITLIB_SPEC.md"
        for mod_py in sorted((repo_root / "src" / "litlib").glob("*.py")):
            assert f"`{mod_py.name}`" in spec, f"Module `{mod_py.name}` missing from LITLIB_SPEC.md"
        for sub_dir in sorted(p for p in (repo_root / "src" / "litlib").iterdir() if p.is_dir() and (p / "__init__.py").is_file()):
            assert f"`{sub_dir.name}/`" in spec or f"`{sub_dir.name}.py`" in spec, (
                f"Subpackage `{sub_dir.name}/` missing from LITLIB_SPEC.md"
            )


def test_explicit_relative_dollar_syntax(tmp_path: Path) -> None:
    """Explicit `$.` / `$..` / `$!.` relative calls, `$."q"` searches, `$.` completions, and compile-time binding."""
    from litlib.resolver import move_notebooks, resolve_relative_prefix

    # 1. Transform tests for relative calls, edits, and searches
    assert "__litlib__.call('.scale', xs" in transform_source("$.scale(xs)")
    assert "__litlib__.call('.sub.fn', xs" in transform_source("$.sub.fn(xs)")
    assert "__litlib__.call('..util', xs" in transform_source("$..util(xs)")
    rw_edit = transform_source("$!.scale(xs)")
    assert "__litlib__.call('.scale', xs" in rw_edit and "_edit=True" in rw_edit
    assert transform_source('$."linear"') == "__litlib__.search('linear', prefix='.')" or (
        transform_source('$."linear"') == '__litlib__.search("linear", prefix=\'.\')'
    )
    assert transform_source('$.sub."deep"') == '__litlib__.search("deep", prefix=\'.sub\')'
    assert transform_source('$.."top"') == '__litlib__.search("top", prefix=\'..\')'

    # 2. Build `notebooks/toy/scale.ipynb`, `notebooks/toy/normalize.ipynb` (calling `$.scale`), and `notebooks/toy/sub/deep.ipynb`
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Scale numbers by factor."},
                {"msg_type": "code", "content": "%return [x * factor for x in xs]"},
            ],
            inputs_spec="xs, factor=2.0",
        ),
        tmp_path / "notebooks" / "toy" / "scale.ipynb",
    )
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Normalize via relative $.scale."},
                {"msg_type": "code", "content": "s = $.scale(xs, factor=1.0)\n%return [x / sum(s) for x in s]"},
            ],
            inputs_spec="xs",
        ),
        tmp_path / "notebooks" / "toy" / "normalize.ipynb",
    )
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Deep helper calling parent $..scale."},
                {"msg_type": "code", "content": "%return $..scale(xs, factor=3.0)"},
            ],
            inputs_spec="xs",
        ),
        tmp_path / "notebooks" / "toy" / "sub" / "deep.ipynb",
    )

    # 3. Calling `$toy.normalize` and `$toy.sub.deep` from a DIFFERENT folder (`notebooks/litlib/_dev.ipynb`)
    #    binds relative `$.scale` / `$..scale` to the defining notebook's own folder at compile time!
    ip = MockIPython()
    rt = load_ipython_extension(ip)
    rt.root_dir = tmp_path
    rt.index = NotebookIndex(tmp_path)
    rt._current_dialog_path = lambda: str(tmp_path / "notebooks" / "litlib" / "_dev.ipynb")  # type: ignore[method-assign]

    assert ip.run_cell("$toy.normalize([1.0, 3.0])") == [0.25, 0.75]
    assert ip.run_cell("$toy.sub.deep([2.0, 4.0])") == [6.0, 12.0]

    # 4. Relative autocomplete & search inside `notebooks/toy/_dev.ipynb` and `notebooks/toy/sub/_dev.ipynb`
    rt._current_dialog_path = lambda: str(tmp_path / "notebooks" / "toy" / "_dev.ipynb")  # type: ignore[method-assign]
    assert rt.complete_dollar("$.") == ("", [("normalize", "function"), ("scale", "function"), ("sub.", "module")])
    assert rt.complete_dollar("$!.sc") == ("sc", [("scale", "function")])
    assert rt.complete_dollar("$.sub.") == ("", [("deep", "function")])
    assert rt.complete_dollar("$..") == ("", [("toy.", "module")])
    assert rt.complete_dollar("$...") == ("", [])  # escapes above notebooks/ -> empty cleanly

    write_notebook(
        messages_to_notebook(
            [{"msg_type": "note", "content": "Unrelated scale helper in other folder."}, {"msg_type": "code", "content": "%return xs"}],
            inputs_spec="xs",
        ),
        tmp_path / "notebooks" / "other" / "scale_other.ipynb",
    )

    hits_cur = rt.search("scale", prefix=".")
    assert hits_cur.hits and hits_cur.hits[0].call_name == "toy.scale"
    assert all(h.call_name.startswith("toy.") for h in hits_cur.hits)
    hits_sub = rt.search("deep", prefix=".sub")
    assert [h.call_name for h in hits_sub.hits] == ["toy.sub.deep"]
    with pytest.raises(ValueError, match="escapes above"):
        resolve_relative_prefix("...", tmp_path, current_dialog=tmp_path / "notebooks" / "toy" / "_dev.ipynb")

    # 5. Moving ONLY the caller (`toy.normalize` -> `other.normalize`) rewrites `$.scale` -> `$toy.scale`!
    mv_res = move_notebooks(tmp_path, "toy.normalize", "other.normalize")
    assert len(mv_res["moved"]) == 1
    moved_norm = read_notebook(tmp_path / "notebooks" / "other" / "normalize.ipynb").cells[1].source
    assert "$toy.scale(xs, factor=1.0)" in moved_norm

    # 6. Regression: `%magic` + `$call` in the same cell still awaits top-level calls, and relative `JUPYGATE_KERNEL_PATH`
    #    joins `JUPYGATE_ROOT` (instead of duplicating the project folder name under `root_dir`)!
    from litlib.transform import ipython_input_transformer

    mixed = "".join(ipython_input_transformer(["%reload_ext litlib\n", "$.scale(xs)\n"]))
    assert "(await __litlib__.acall('.scale', xs" in mixed

    proj_dir = tmp_path / "subproj"
    write_notebook(
        messages_to_notebook([{"msg_type": "code", "content": "%return 77"}]),
        proj_dir / "notebooks" / "_qa" / "reset.ipynb",
    )
    import os

    old_jr, old_jp = os.environ.get("JUPYGATE_ROOT"), os.environ.get("JUPYGATE_KERNEL_PATH")
    try:
        os.environ["JUPYGATE_ROOT"] = str(tmp_path)
        os.environ["JUPYGATE_KERNEL_PATH"] = "subproj/notebooks/_qa/run_qa.ipynb"
        rt_sub = LitlibRuntime(root_dir=proj_dir)
        assert rt_sub.call(".reset") == 77
    finally:
        if old_jr is None:
            os.environ.pop("JUPYGATE_ROOT", None)
        else:
            os.environ["JUPYGATE_ROOT"] = old_jr
        if old_jp is None:
            os.environ.pop("JUPYGATE_KERNEL_PATH", None)
        else:
            os.environ["JUPYGATE_KERNEL_PATH"] = old_jp

    unload_ipython_extension(ip)


def test_ai_scratchpad_prompt_and_caching(tmp_path: Path) -> None:
    """`$?"..."` unfolds a SolveIt Prompt cell, promotes `exported=1` cells on `%return`, caches by `(context_hash, prompt)`, and `$?!"..."` forces refresh."""
    assert "__litlib__.prompt('explain x')" in transform_source("$?'explain x'")
    assert "_force=True" in transform_source('$?!"explain x"')
    assert "_force=True" in transform_source('$!?"explain x"')  # alias still accepted
    assert "_force=True" in transform_source('$?!(msg)')
    assert "_assign='ans'" in transform_source('ans = $?"explain x"')
    assert "_implicit_none=True" in transform_source("%return")

    ip, dh, rt = _setup_mock_solveit(tmp_path)
    ip.user_ns["xs"] = [1, 2, 3]
    dh.add_msg("xs = [1, 2, 3]", msg_type="code")
    m_call = dh.add_msg('ans = $?"summarize xs"', msg_type="code")
    dh.current_id = m_call

    # 1. First run unfolds an ephemeral AI scratchpad frame and triggers SolveIt's Prompt cell
    ip.run_cell('ans = $?"summarize xs"')
    assert len(rt._frame_stack) == 1
    assert rt._frame_stack[0].is_ai_scratch is True
    prompt_m = next(m for m in dh.msgs if m.get("msg_type") == "prompt")
    assert prompt_m["content"] == "summarize xs"
    assert [prompt_m["id"]] in dh.run_cells_calls

    # Simulate SolveIt AI answering with raw tool-call JSON + usage JSON (just like live SolveIt prompt outputs!)
    dh.update_msg(
        prompt_m["id"],
        output=(
            '{\n  "id": "toolu_01ABC",\n  "name": "py",\n  "args": {"code": "xs"},\n  "result": "[1, 2, 3]"\n}\n'
            "List `xs` has 3 integers summing to 6.\n\n"
            '{"model":"claude-opus","prompt_tokens":100,"completion_tokens":20,"total_tokens":120,"cost":0.001}\n'
        ),
    )
    ip.user_ns["temp_debug"] = 999
    assert ip.user_ns["xs"] == [1, 2, 3]  # live parent RAM visible inside scratchpad!

    # 2. Bare `%return` approves & returns the cleaned AI Markdown reply (stripping tool-call & usage JSON!),
    #    caches by `(context_hash, prompt)`, folds the frame out of the dialog, and cleans up `temp_debug`!
    ret_m = next(m for m in dh.msgs if any(ln.strip() == "%return" for ln in m["content"].splitlines()))
    assert "# Bare %return" in ret_m["content"]
    dh.current_id = ret_m["id"]
    out = ip.run_cell(ret_m["content"])
    assert str(out) == "List `xs` has 3 integers summing to 6."
    assert "temp_debug" not in ip.user_ns  # temp var did NOT leak!
    assert str(ip.user_ns["ans"]) == "List `xs` has 3 integers summing to 6."
    assert len(rt._frame_stack) == 0
    assert len(dh.msgs) == 2  # frame cells deleted cleanly!

    # 3. Repeating `$?"summarize xs"` with unchanged context hits cache instantly (no unfold!)
    dh.current_id = m_call
    ip.run_cell('ans2 = $?"summarize xs"')
    cached = ip.user_ns["ans2"]
    assert len(rt._frame_stack) == 0
    assert str(cached) == "List `xs` has 3 integers summing to 6."
    assert getattr(cached, "cached", False) is True
    assert "cached `$?` result" in cached._repr_markdown_()

    # 4. `$?!"summarize xs"` at the SAME context REOPENS the saved scratchpad inline WITHOUT auto-running the prompt!
    run_calls_before = len(dh.run_cells_calls)
    dh.current_id = m_call
    ip.run_cell('ans = $?!"summarize xs"')
    assert len(rt._frame_stack) == 1
    assert len(dh.run_cells_calls) == run_calls_before  # did NOT auto-burn an LLM call!
    reopened_prompt = next(m for m in dh.msgs if m.get("msg_type") == "prompt")
    assert "List `xs` has 3 integers summing to 6." in reopened_prompt["output"]  # prior AI reply preserved!
    # `%revert` closes the reopened scratchpad cleanly without disturbing the cache!
    ip.run_cell("%revert")
    assert len(rt._frame_stack) == 0
    assert len(dh.msgs) == 2

    # 5. Reopen again to iterate: add an unexported scratch cell + promoted `exported=1` Note & Code cells,
    #    update `%return` to return a JSON dict, and approve with `%return`!
    dh.current_id = m_call
    ip.run_cell('val = $?!"summarize xs"')
    assert len(rt._frame_stack) == 1
    prompt_m2 = next(m for m in dh.msgs if m.get("msg_type") == "prompt")
    m_tmp = dh.add_msg("# scratch check\nscratch_only = 999\nxs = ['rebound_in_scratch']", msg_type="code", msgid=prompt_m2["id"], position="after", exported=0)
    m_prom_note = dh.add_msg("Summary note promoted to main dialog.", msg_type="note", msgid=m_tmp, position="after", exported=1)
    m_prom_code = dh.add_msg("#| export\ntotal = sum(xs)\ndef doubled_total():\n    return total * 2", msg_type="code", msgid=m_prom_note, position="after", exported=0)
    # Run the exported cell first (seeing parent `xs`), then the unexported scratch cell (which creates `scratch_only` & rebinds `xs`)
    ip.run_cell("#| export\ntotal = sum(xs)\ndef doubled_total():\n    return total * 2")
    ip.run_cell("scratch_only = 999\nxs = ['rebound_in_scratch']")
    ret_m2 = next(m for m in dh.msgs if any(ln.strip() == "%return" for ln in m["content"].splitlines()))
    dh.update_msg(ret_m2["id"], content="%return {'count': 3, 'sum': 6}")
    dh.current_id = ret_m2["id"]
    assert ip.run_cell("%return {'count': 3, 'sum': 6}") == {"count": 3, "sum": 6}
    assert ip.user_ns["val"] == {"count": 3, "sum": 6}
    # Exported bindings (`total`, `doubled_total`) carry forward into main RAM; unexported vars/rebindings stay contained!
    assert ip.user_ns["total"] == 6
    assert ip.user_ns["doubled_total"]() == 12
    assert "scratch_only" not in ip.user_ns
    assert ip.user_ns["xs"] == [1, 2, 3]
    remaining_ids = {m["id"] for m in dh.msgs}
    assert m_prom_note in remaining_ids and m_prom_code in remaining_ids
    assert m_tmp not in remaining_ids and prompt_m2["id"] not in remaining_ids

    # Cached JSON result round-trips on the next non-forced `$?"summarize xs"` at the same context!
    dh.current_id = m_call
    assert ip.run_cell('$?"summarize xs"') == {"count": 3, "sum": 6}
    assert len(rt._frame_stack) == 0

    unload_ipython_extension(ip)


def test_export_pure_dollar_package_and_safe_overwrite(tmp_path: Path) -> None:
    """`litlib export` generates a zero-`litlib` standalone package (functions + hoisted classes) and guards hand-edited files."""
    import os
    import subprocess
    import sys

    from litlib.exporter import export_namespace

    # Build a 4-notebook `toy` library: function, relative caller, hoisted dataclass, and nested subpackage
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Scale values by factor."},
                {"msg_type": "code", "content": "# inputs: xs: list[float], factor: float = 2.0"},
                {"msg_type": "code", "content": "%return [x * factor for x in xs] -> list[float]"},
            ],
            inputs_spec="xs: list[float], factor: float = 2.0",
        ),
        tmp_path / "notebooks" / "toy" / "scale.ipynb",
    )
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Normalize a list using relative $.scale."},
                {"msg_type": "code", "content": "#| export\ntotal = sum(xs)\nscaled = $.scale(xs: list[float], factor=1.0 / total) if total else list(xs)"},
                {"msg_type": "code", "content": "assert len(xs) >= 0"},
                {"msg_type": "code", "content": "%return scaled -> list[float]"},
            ],
            inputs_spec="xs: list[float]",
        ),
        tmp_path / "notebooks" / "toy" / "normalize.ipynb",
    )
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Running statistics container."},
                {
                    "msg_type": "code",
                    "content": (
                        "#| export\n"
                        "from dataclasses import dataclass, field\n\n"
                        "@dataclass\n"
                        "class RunningStats:\n"
                        "    values: list[float] = field(default_factory=list)\n\n"
                        "    def add(self, x: float) -> None:\n"
                        "        self.values.append(x)\n\n"
                        "    def scaled(self, factor: float = 2.0) -> list[float]:\n"
                        "        return $toy.scale(self.values, factor=factor)"
                    ),
                },
                {"msg_type": "code", "content": "%return RunningStats"},
            ],
            inputs_spec="",
        ),
        tmp_path / "notebooks" / "toy" / "RunningStats.ipynb",
    )
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Use RunningStats from a subpackage."},
                {"msg_type": "code", "content": "RunningStats = $..RunningStats()\nrs = RunningStats(list(xs))\n%return rs.scaled(factor=3.0)"},
            ],
            inputs_spec="xs: list[float]",
        ),
        tmp_path / "notebooks" / "toy" / "sub" / "triple.ipynb",
    )

    # Also test `SimpleNamespace` named module bundles (inline `.attr`, named destructuring, and module-object style)
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Named math bundle exported via SimpleNamespace."},
                {
                    "msg_type": "code",
                    "content": (
                        "#| export\n"
                        "from types import SimpleNamespace\n\n"
                        "OFFSET = 10\n"
                        "def add_offset(x: float) -> float:\n"
                        "    return x + OFFSET\n"
                        "def mul2(x: float) -> float:\n"
                        "    return x * 2\n"
                    ),
                },
                {"msg_type": "code", "content": "%return SimpleNamespace(OFFSET=OFFSET, add_offset=add_offset, mul2=mul2)"},
            ],
            inputs_spec="",
        ),
        tmp_path / "notebooks" / "toy" / "math_bundle.ipynb",
    )
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Consume SimpleNamespace bundle by name (zero positional tuple indices)."},
                {
                    "msg_type": "code",
                    "content": (
                        "#| export\n"
                        "OFFSET = $.math_bundle().OFFSET\n"
                        "_mb = $.math_bundle()\n"
                        "add_offset = _mb.add_offset\n"
                        "mb_mod = $.math_bundle()\n"
                    ),
                },
                {"msg_type": "code", "content": "%return mb_mod.mul2(add_offset(x)) + OFFSET"},
            ],
            inputs_spec="x: float",
        ),
        tmp_path / "notebooks" / "toy" / "use_bundle.ipynb",
    )

    out_dir = tmp_path / "exported_toy"
    # Pre-seed a hand-written README.md to verify it is never clobbered
    out_dir.mkdir()
    (out_dir / "README.md").write_text("# Hand-written README\n", encoding="utf-8")

    res = export_namespace(tmp_path, "toy", out_dir)
    assert res["package"] == "toy"
    assert res["modules"]["toy.RunningStats"]["kind"] == "symbol"
    assert res["modules"]["toy.math_bundle"]["kind"] == "symbol"
    assert res["modules"]["toy.scale"]["kind"] == "function"
    assert (out_dir / "pyproject.toml").is_file()
    assert (out_dir / "README.md").read_text(encoding="utf-8") == "# Hand-written README\n"
    # Unused `SimpleNamespace` import is stripped cleanly from the exported module!
    assert "from types import SimpleNamespace" not in (out_dir / "src" / "toy" / "math_bundle.py").read_text(encoding="utf-8")
    # Repeat export without edits reports every file unchanged (no pointless mtime churn!)
    res_noop = export_namespace(tmp_path, "toy", out_dir)
    assert len(res_noop["unchanged"]) == len(res_noop["written"])

    # Zero `litlib` dependency in any generated file!
    for pyf in (out_dir / "src" / "toy").rglob("*.py"):
        src = pyf.read_text(encoding="utf-8")
        assert "__litlib__" not in src and "import litlib" not in src

    # Execute exported package in a fresh Python subprocess with ONLY `exported_toy/src` on PYTHONPATH!
    env = dict(os.environ)
    env["PYTHONPATH"] = str(out_dir / "src")
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, toy\n"
                "assert 'litlib' not in sys.modules\n"
                "assert toy.scale([1.0, 2.0], factor=3.0) == [3.0, 6.0]\n"
                "assert toy.normalize([1.0, 3.0]) == [0.25, 0.75]\n"
                "assert toy.use_bundle(5.0) == 40.0\n"
                "rs = toy.RunningStats([1.0, 2.0])\n"
                "rs.add(4.0)\n"
                "assert isinstance(rs, toy.RunningStats) and rs.scaled(2.0) == [2.0, 4.0, 8.0]\n"
                "assert toy.sub.triple([2.0, 5.0]) == [6.0, 15.0]\n"
                "print('STANDALONE_OK')\n"
            ),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "STANDALONE_OK" in proc.stdout

    # Hand-edited `.py` without AUTO_EXPORT_MARKER must NOT be clobbered unless `force=True`
    scale_py = out_dir / "src" / "toy" / "scale.py"
    scale_py.write_text("# hand-edited\ndef scale(xs): return xs\n", encoding="utf-8")
    with pytest.raises(FileExistsError, match="hand-maintained"):
        export_namespace(tmp_path, "toy", out_dir)
    # CLI `--force` overwrites cleanly and prunes stale auto-exported files
    stale_auto = out_dir / "src" / "toy" / "old_removed.py"
    stale_auto.write_text("# Auto-exported by litlib from notebooks/toy/old.ipynb\n", encoding="utf-8")
    assert cli_main(["export", "toy", "--out", str(out_dir), "--force", "--dir", str(tmp_path)]) == 0
    assert not stale_auto.exists()


def test_docs_spec_sync_html_and_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`litlib docs` emits plug-and-play `fastship` Markdown + `ship.toml` + `llms.txt`, auto-syncs specs, and renders Markdown preview."""
    from litlib.docs import SPEC_END_MARKER, SPEC_START_MARKER, build_docs, preview_docs, sync_spec_file

    write_notebook(
        messages_to_notebook([{"msg_type": "note", "content": "# Toy Library\nTiny pure-$ demo library."}]),
        tmp_path / "notebooks" / "toy" / "_index.ipynb",
    )
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Scale numbers by factor."},
                {"msg_type": "code", "content": "#| export\nout = [x * factor for x in xs]"},
                {"msg_type": "code", "content": "assert len(out) == len(xs)"},
                {"msg_type": "code", "content": "%return out -> list[float]"},
            ],
            inputs_spec="xs: list[float], factor: float = 2.0",
        ),
        tmp_path / "notebooks" / "toy" / "scale.ipynb",
    )
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Double numbers via $.scale."},
                {"msg_type": "code", "content": "%return $.scale(xs, factor=2.0) -> list[float]"},
            ],
            inputs_spec="xs: list[float]",
        ),
        tmp_path / "notebooks" / "toy" / "double.ipynb",
    )

    docs_out = tmp_path / "ship"
    spec_file = tmp_path / "TOY_SPEC.md"
    spec_file.write_text(
        f"# Custom Intro\nKeep me!\n\n{SPEC_START_MARKER}\nold\n{SPEC_END_MARKER}\n\n## Footer\nKeep footer!\n",
        encoding="utf-8",
    )

    # `--check` fails before sync
    assert cli_main(["docs", "toy", "--spec", str(spec_file), "--check", "--dir", str(tmp_path)]) == 1
    # Sync updates ONLY the managed block while emitting `fastship` Markdown tree + `ship.toml` + `llms.txt`
    res = build_docs(tmp_path, "toy", docs_out, spec_out=spec_file)
    assert res["pages"] == 3  # index + scale + double
    assert (docs_out / "ship.toml").is_file()
    ship_toml_txt = (docs_out / "ship.toml").read_text(encoding="utf-8")
    assert 'title = "toy"' in ship_toml_txt and 'ship-path = "."' in ship_toml_txt
    assert "Toy Library" in (docs_out / "index.md").read_text(encoding="utf-8")
    assert "[`$toy.scale" in (docs_out / "llms.txt").read_text(encoding="utf-8")
    scale_md = (docs_out / "scale.md").read_text(encoding="utf-8")
    assert "**Called by:** [`$toy.double`](double.md)" in scale_md
    assert "## Examples & Checks" in scale_md

    spec_txt = spec_file.read_text(encoding="utf-8")
    assert "Keep me!" in spec_txt and "Keep footer!" in spec_txt and "$toy.scale" in spec_txt
    # `--check` now passes cleanly!
    assert sync_spec_file(tmp_path, "toy", spec_file, check=True)["in_sync"] is True
    assert cli_main(["docs", "toy", "--spec", str(spec_file), "--check", "--dir", str(tmp_path)]) == 0

    # SolveIt native-Markdown preview renders overview and single-helper pages cleanly
    # (emitting `/dialog_?name=...` links when `JUPYGATE_ROOT` is set, and never dead `.md` URLs!)
    monkeypatch.setenv("JUPYGATE_ROOT", str(tmp_path.parent))
    prev = preview_docs(tmp_path, "toy")
    assert "Toy Library" in prev._repr_markdown_() and "$toy.scale" in prev._repr_markdown_()
    assert "/dialog_?name=" in prev._repr_markdown_() and "scale.md" not in prev._repr_markdown_()
    prev_item = preview_docs(tmp_path, "toy", item="scale")
    assert "# `$toy.scale`" in prev_item._repr_markdown_() and "## Implementation" in prev_item._repr_markdown_()
    assert "/dialog_?name=" in prev_item._repr_markdown_() and "double.md" not in prev_item._repr_markdown_()

    # Wildcard `*` / omitted namespace documents ALL public notebooks across folders (using repo folder name as title)
    write_notebook(
        messages_to_notebook([{"msg_type": "note", "content": "Root ping helper."}, {"msg_type": "code", "content": "%return 'pong'"}]),
        tmp_path / "notebooks" / "ping.ipynb",
    )
    all_out = tmp_path / "ship_all"
    all_res = build_docs(tmp_path, "*", all_out)
    assert all_res["namespace"] == "*"
    assert (all_out / "ping.md").is_file() and (all_out / "toy" / "scale.md").is_file()
    assert (all_out / "toy" / "index.md").is_file()
    assert "$ping" in (all_out / "llms.txt").read_text(encoding="utf-8")
    assert "$toy.scale" in (all_out / "llms.txt").read_text(encoding="utf-8")
    assert "$ping" in preview_docs(tmp_path, "*")._repr_markdown_()

    # CLI omitted namespace defaults to `*`, and missing `ship-preview` prints a friendly hint instead of FileNotFoundError
    import shutil

    monkeypatch.setattr(shutil, "which", lambda _cmd: None)
    assert cli_main(["docs", "--out", str(tmp_path / "ship_cli"), "--preview", "--dir", str(tmp_path)]) == 1
    out_msg = capsys.readouterr().out
    assert 'pip install "litlib[docs]"' in out_msg
    assert (tmp_path / "ship_cli" / "ping.md").is_file()


def test_publish_and_builtin_litlib_commands(tmp_path: Path) -> None:
    """`litlib publish` scaffolds workflows + tests export, and built-in `$_litlib.*` works via unified `$` syntax."""
    write_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Add two numbers."},
                {"msg_type": "code", "content": "%return a + b -> int"},
            ],
            inputs_spec="a: int, b: int = 1",
        ),
        tmp_path / "notebooks" / "calc" / "add.ipynb",
    )

    ip, dh, rt = _setup_mock_solveit(tmp_path)
    # 1. Built-in `$_litlib."..."` search & `$_litlib.` Tab completion work (hidden from bare `$` / `$"..."`)
    assert not any(h.call_name.startswith("_litlib") for h in rt.search("export"))
    sys_hits = rt.search("export", prefix="_litlib")
    assert any(h.call_name == "_litlib.export" for h in sys_hits)
    _, comps = rt.complete_dollar("$_litlib.")
    comp_names = {c[0] for c in comps}
    assert {"search", "read", "extract", "mv", "archive", "clean", "export", "docs", "publish"} <= comp_names

    # 2. Invoke built-in commands directly through `$` syntax (`$_litlib.export`, `$_litlib.docs`, `$_litlib.read`, `$_litlib.publish`)
    assert "Add two numbers." in ip.run_cell('$_litlib.read("calc.add")')
    pub_out = tmp_path / "published_calc"
    pub_res = ip.run_cell(f'$_litlib.publish("calc", {str(pub_out)!r}, pypi=True)')
    assert pub_res["package"] == "calc"
    assert (pub_out / "src" / "calc" / "add.py").is_file()
    assert (pub_out / "ship" / "index.md").is_file()
    assert (pub_out / "ship" / "ship.toml").is_file()
    assert (pub_out / "ship" / "llms.txt").is_file()
    assert (pub_out / ".github" / "workflows" / "publish.yml").is_file()
    assert (pub_out / ".github" / "workflows" / "pages.yml").is_file()
    assert pub_res["pypi_pending_publisher"]["workflow_name"] == "publish.yml"

    # `$_litlib.docs()` / `$_litlib.docs("*")` / `$_litlib.docs("calc")` return clean native-Markdown `DocsPreview`!
    prev = ip.run_cell('$_litlib.docs("calc")')
    assert "$calc.add" in prev._repr_markdown_()
    assert "$calc.add" in ip.run_cell("$_litlib.docs()")._repr_markdown_()
    assert "$calc.add" in ip.run_cell('$_litlib.docs("*")')._repr_markdown_()

    # CLI `litlib publish --dry-run` works cleanly
    assert cli_main(["publish", "calc", "--out", str(tmp_path / "dry_pub"), "--pypi", "--dry-run", "--dir", str(tmp_path)]) == 0
    assert not (tmp_path / "dry_pub").exists()

    unload_ipython_extension(ip)


def test_selfhost_fixed_point_and_spec_sync(tmp_path: Path) -> None:
    """When `notebooks/litlib/` is present, Stage-1 == Stage-2 export fixed point & auto-synced `LITLIB_SPEC.md` hold."""
    import os
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parent.parent
    selfhost_dir = repo_root / "notebooks" / "litlib"
    if not (selfhost_dir / "config" / "LitlibConfig.ipynb").is_file():
        pytest.skip("Self-hosted notebooks/litlib/ not present on this branch")

    # 1. Auto-synced `LITLIB_SPEC.md` drift check passes!
    spec_path = repo_root / "LITLIB_SPEC.md"
    assert cli_main(["docs", "litlib", "--spec", str(spec_path), "--check", "--dir", str(repo_root)]) == 0

    # 2. Freshness check + Stage-1 == Stage-2 fixed point (byte-for-byte identity!)
    stage1 = tmp_path / "stage1"
    stage2 = tmp_path / "stage2"
    assert cli_main(["export", "litlib", "--out", str(stage1), "--force", "--dir", str(repo_root)]) == 0

    repo_src_files = sorted(p.relative_to(repo_root / "src").as_posix() for p in (repo_root / "src" / "litlib").rglob("*.py"))
    s1_files = sorted(p.relative_to(stage1 / "src").as_posix() for p in (stage1 / "src").rglob("*.py"))
    assert repo_src_files == s1_files, "src/litlib/ drifted from notebooks/litlib/: run `litlib export litlib --out .`"
    for rel in s1_files:
        assert (repo_root / "src" / rel).read_text(encoding="utf-8") == (stage1 / "src" / rel).read_text(encoding="utf-8"), (
            f"src/{rel} drifted from notebooks/litlib/: run `litlib export litlib --out .`"
        )

    env = dict(os.environ)
    env["PYTHONPATH"] = str(stage1 / "src")
    subprocess.run(
        [sys.executable, "-m", "litlib.cli", "export", "litlib", "--out", str(stage2), "--force", "--dir", str(repo_root)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    s2_files = sorted(p.relative_to(stage2 / "src").as_posix() for p in (stage2 / "src").rglob("*.py"))
    assert s1_files == s2_files and len(s1_files) >= 30
    for rel in s1_files:
        assert (stage1 / "src" / rel).read_bytes() == (stage2 / "src" / rel).read_bytes(), f"Stage-1 != Stage-2 on {rel}"

    # 3. Stage-1 also builds `fastship` Markdown docs + `llms.txt` for `notebooks/litlib/` cleanly!
    docs_out = tmp_path / "ship"
    subprocess.run(
        [sys.executable, "-m", "litlib.cli", "docs", "litlib", "--out", str(docs_out), "--dir", str(repo_root)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert (docs_out / "ship.toml").is_file()
    assert (docs_out / "llms.txt").is_file()
    ship_toml = (docs_out / "ship.toml").read_text(encoding="utf-8")
    assert (
        'ship-path = "."' in ship_toml
        and 'logo = "assets/icon-dark.png"' in ship_toml
        and 'favicon = "assets/icon.png"' in ship_toml
        and "nav-links" in ship_toml
    )
    assert (docs_out / "home.css").is_file()
    assert (docs_out / "getting_started.md").is_file()
    assert (docs_out / "walkthrough.md").is_file()
    assert (docs_out / "api" / "index.md").is_file()
    assert "Build a live, composable, self-hosted library" in (docs_out / "index.md").read_text(encoding="utf-8")

    # 4. Stage-1 executes every self-hosted notebook live via `$` AND reloads nested subpackage leaves cleanly!
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from pathlib import Path\n"
                "import litlib\n"
                "from litlib.resolver import iter_prefix_notebooks, call_name_from_path\n"
                "root = Path(" + repr(str(repo_root)) + ")\n"
                "rt = litlib.LitlibRuntime(root_dir=root)\n"
                "nbs = iter_prefix_notebooks(root, 'litlib')\n"
                "assert len(nbs) >= 25\n"
                "for p in nbs:\n"
                "    rt.call(call_name_from_path(p, root))\n"
                "litlib._reload_submodules()\n"
                "assert litlib.LitlibRuntime is __import__('litlib.runtime', fromlist=['LitlibRuntime']).LitlibRuntime\n"
                "# Also simulate IPython `%reload_ext litlib` (unload -> importlib.reload(litlib) -> load) and verify leaf+compiled eviction!\n"
                "import importlib, sys, types\n"
                "class _MiniIP:\n"
                "    input_transformers_cleanup = []\n"
                "    user_ns = {}\n"
                "    def find_line_magic(self, _): return None\n"
                "ip = _MiniIP()\n"
                "sys.modules['_litlib_compiled_dummy_0000'] = types.ModuleType('_litlib_compiled_dummy_0000')\n"
                "litlib.unload_ipython_extension(ip)\n"
                "old_rt_cls = litlib.LitlibRuntime\n"
                "importlib.reload(litlib)\n"
                "litlib.load_ipython_extension(ip)\n"
                "assert '_litlib_compiled_dummy_0000' not in sys.modules\n"
                "assert litlib.LitlibRuntime is not old_rt_cls\n"
                "print('STAGE1_LIVE_AND_RELOAD_OK')\n"
            ),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )


def test_builtin_paths_resolve_from_workspace_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`$_litlib.export` / `docs` / `publish` / `clean` resolve relative paths from workspace root even inside a subfolder cwd."""
    from litlib.resolver import clean_notebook, messages_to_notebook, write_notebook

    pkg_dir = tmp_path / "notebooks" / "toy"
    pkg_dir.mkdir(parents=True)
    nb = clean_notebook(
        messages_to_notebook(
            [
                {"msg_type": "note", "content": "Double a number."},
                {"msg_type": "code", "content": "#| export\n# inputs: x\n%return x * 2", "exported": 1},
            ]
        )
    )
    write_notebook(nb, pkg_dir / "double.ipynb")

    # Simulate running inside a SolveIt dialog under `notebooks/toy/`
    import sys

    monkeypatch.chdir(pkg_dir)
    orig_sys_path = list(sys.path)
    try:
        rt = LitlibRuntime(root_dir=tmp_path)

        # 1. `$_litlib.export("toy")` (default ".") and explicit "." both write to `<root>/src/toy/`, NOT `notebooks/toy/src/toy/`
        res_default = rt.call("_litlib.export", "toy")
        assert Path(res_default["out_dir"]).resolve() == tmp_path.resolve()
        assert (tmp_path / "src" / "toy" / "double.py").is_file()
        assert not (pkg_dir / "src").exists()

        res_dot = rt.call("_litlib.export", "toy", ".")
        assert Path(res_dot["out_dir"]).resolve() == tmp_path.resolve()

        # 2. Absolute `out_dir` is respected as-is
        abs_out = tmp_path / "external_pkg"
        res_abs = rt.call("_litlib.export", "toy", str(abs_out))
        assert Path(res_abs["out_dir"]).resolve() == abs_out.resolve()
        assert (abs_out / "src" / "toy" / "double.py").is_file()

        # 3. `$_litlib.docs` relative `out_dir` & `spec_out` resolve from workspace root
        docs_res = rt.call("_litlib.docs", "toy", "ship_out", "TOY_SPEC.md")
        assert Path(docs_res["out_dir"]).resolve() == (tmp_path / "ship_out").resolve()
        assert (tmp_path / "ship_out" / "index.md").is_file()
        assert (tmp_path / "TOY_SPEC.md").is_file()
        assert not (pkg_dir / "ship_out").exists()
        assert not (pkg_dir / "TOY_SPEC.md").exists()

        # 4. `$_litlib.publish` defaults `out_dir` to workspace root and respects relative subdir
        pub_res = rt.call("_litlib.publish", "toy", "pub_out", with_docs=True, run_tests=False)
        assert Path(pub_res["out_dir"]).resolve() == (tmp_path / "pub_out").resolve()
        assert (tmp_path / "pub_out" / "src" / "toy" / "double.py").is_file()
        assert not (pkg_dir / "pub_out").exists()

        # 5. `$_litlib.clean` resolves relative notebook paths from workspace root
        dirty = read_notebook(pkg_dir / "double.ipynb")
        dirty["cells"][1]["execution_count"] = 7
        write_notebook(dirty, pkg_dir / "double.ipynb")
        clean_res = rt.call("_litlib.clean", "notebooks/toy/double.ipynb")
        assert clean_res == {"cleaned": 1, "total": 1}

        # 6. CLI `litlib export` and `litlib publish` default `--out` to workspace root (`--dir`)
        assert cli_main(["export", "toy", "--dir", str(tmp_path)]) == 0
        assert (tmp_path / "src" / "toy" / "double.py").is_file()
        assert cli_main(["publish", "toy", "--no-docs", "--dir", str(tmp_path)]) == 0
    finally:
        sys.path[:] = orig_sys_path


def test_export_makes_package_immediately_importable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`$_litlib.export` adds `<out>/src` to `sys.path` and invalidates import caches so `import <pkg>` works on the next cell."""
    import importlib
    import sys

    from litlib.resolver import clean_notebook, messages_to_notebook, write_notebook

    pkg_dir = tmp_path / "notebooks" / "minstats_live"
    pkg_dir.mkdir(parents=True)
    write_notebook(
        clean_notebook(
            messages_to_notebook(
                [
                    {"msg_type": "note", "content": "Z-score normalize a list of floats."},
                    {"msg_type": "code", "content": "# inputs: xs: list[float]"},
                    {
                        "msg_type": "code",
                        "content": (
                            "#| export\n"
                            "mu = sum(xs) / len(xs)\n"
                            "var = sum((x - mu) ** 2 for x in xs) / len(xs)\n"
                            "std = var ** 0.5\n"
                            "%return [0.0 for _ in xs] if std == 0 else [(x - mu) / std for x in xs]"
                        ),
                        "exported": 1,
                    },
                ]
            )
        ),
        pkg_dir / "zscore.ipynb",
    )

    monkeypatch.chdir(pkg_dir)
    orig_sys_path = list(sys.path)
    try:
        # Initially no `src/` exists, so `sys.path` is untouched
        rt = LitlibRuntime(root_dir=tmp_path)
        assert str((tmp_path / "src").resolve()) not in sys.path

        # Export -> `<root>/src` is added automatically and `minstats_live` imports immediately!
        res = rt.call("_litlib.export", "minstats_live")
        expected_src = str((tmp_path / "src").resolve())
        assert res["importable_from"] == expected_src
        assert expected_src in sys.path

        mod = importlib.import_module("minstats_live")
        assert mod.zscore([5.0, 5.0, 5.0]) == [0.0, 0.0, 0.0]
        zs = mod.zscore([1.0, 2.0, 3.0])
        assert abs(zs[1]) < 1e-9 and zs[0] < 0 < zs[2]

        # Adding a second notebook and re-exporting makes the new submodule immediately importable too
        write_notebook(
            clean_notebook(
                messages_to_notebook(
                    [
                        {"msg_type": "note", "content": "Arithmetic mean."},
                        {"msg_type": "code", "content": "# inputs: xs: list[float]"},
                        {"msg_type": "code", "content": "#| export\n%return sum(xs) / len(xs)", "exported": 1},
                    ]
                )
            ),
            pkg_dir / "mean.ipynb",
        )
        rt.call("_litlib.export", "minstats_live")
        mean_mod = importlib.import_module("minstats_live.mean")
        assert mean_mod.mean([2.0, 4.0, 6.0]) == 4.0

        # A fresh runtime opened in a workspace that already has `src/` also auto-registers `src/` on init
        sys.path[:] = orig_sys_path
        LitlibRuntime(root_dir=tmp_path)
        assert expected_src in sys.path
    finally:
        sys.path[:] = orig_sys_path
        for k in [k for k in sys.modules if k == "minstats_live" or k.startswith("minstats_live.")]:
            sys.modules.pop(k, None)


def test_prompt_between_return_and_footer_folds_cleanly(tmp_path: Path) -> None:
    """A Prompt cell placed between `%return` and `#### ↰ end` (so AI sees the whole frame) is saved and cleaned up on `%return`."""
    import asyncio

    dh = MockDialogHelper()
    caller_mid = dh.add_msg("y = $demo_fn(x)", msg_type="code")
    dh.current_id = caller_mid
    ip = MockIPython()
    ip.user_ns["x"] = 5
    rt = LitlibRuntime(root_dir=tmp_path, ip=ip, dialoghelper=dh)

    async def _run() -> None:
        await rt.acall("demo_fn", 5, _arg_names=("x",), _assign="y")
        # Write `%return` in the scaffolded body cell, then place a Prompt cell AFTER it and BEFORE `#### ↰ end`
        ret_mid = next(m["id"] for m in dh.find_msgs(include_skipped=True) if (m.get("meta") or {}).get("litlib_role") == "body")
        dh.update_msg(ret_mid, content="%return x * 10")
        prompt_mid = dh.add_msg(
            "Check the implementation and `%return` above.",
            msg_type="prompt",
            msgid=ret_mid,
            position="after",
            output="Looks great — returns x * 10.",
        )
        assert prompt_mid in [m["id"] for m in dh.find_msgs(include_skipped=True)]

        dh.current_id = ret_mid
        val = await rt.aemit(50, _return_msgid=ret_mid)
        assert val == 50

        # The main dialog must have ONLY the caller cell left (Prompt + footer folded cleanly!)
        remaining_ids = [m["id"] for m in dh.find_msgs(include_skipped=True)]
        assert remaining_ids == [caller_mid]

        # And the saved notebook preserves the Prompt cell while still compiling/running cleanly!
        saved = read_notebook(tmp_path / "notebooks" / "demo_fn.ipynb")
        saved_msgs = notebook_to_messages(saved)
        assert any(m["msg_type"] == "prompt" and "Looks great" in m["output"] for m in saved_msgs)
        assert rt.call("demo_fn", 7) == 70

    asyncio.run(_run())


def test_isolated_scope_nameerror_hint(tmp_path: Path) -> None:
    """Referencing a parent-scope variable inside an active inline frame attaches a helpful isolated-scope note to `NameError`."""
    ip, dh, rt = _setup_mock_solveit(tmp_path)
    ip.user_ns["xs"] = [1.0, 2.0, 3.0]
    ip.user_ns["scale"] = 2.0

    # Outside any inline frame -> no isolated-scope hint
    outside_err = NameError("name 'scale' is not defined", name="scale")
    assert rt._format_isolated_scope_hint(outside_err) is None

    # Open inline frame `$stats.zscore(xs)` (`scale` is hidden in parent `saved_ns`)
    m_call = dh.add_msg("$stats.zscore(xs)", msg_type="code")
    dh.current_id = m_call
    ip.run_cell("$stats.zscore(xs)")
    assert len(rt._frame_stack) == 1

    # Missing var that exists in parent scope -> actionable hint with `$!stats.zscore(xs, scale)`!
    shown: list[tuple[Any, ...]] = []

    class _FakeShell:
        def showtraceback(self, exc_info: tuple[Any, ...], tb_offset: int | None = None) -> None:
            shown.append(exc_info)

    parent_err = NameError("name 'scale' is not defined", name="scale")
    rt._handle_custom_exc(_FakeShell(), NameError, parent_err, None)
    assert len(shown) == 1
    notes = getattr(parent_err, "__notes__", [])
    assert len(notes) == 1
    assert "isolated scope" in notes[0]
    assert "`scale`" in notes[0]
    assert "`%arg scale`" in notes[0]

    # Genuine typo NOT in parent scope -> no misleading isolated-scope note!
    typo_err = NameError("name 'totally_unknown' is not defined", name="totally_unknown")
    rt._handle_custom_exc(_FakeShell(), NameError, typo_err, None)
    assert not getattr(typo_err, "__notes__", [])

    # `_LitlibPause` remains completely silent (does not call `showtraceback`)
    from litlib.runtime.bridge import _LitlibPause

    shown.clear()
    rt._handle_custom_exc(_FakeShell(), _LitlibPause, _LitlibPause(), None)
    assert shown == []


def test_percent_arg_pulls_parent_var_updates_signature_and_caller(tmp_path: Path) -> None:
    """`%arg name[: Type][= default]` binds parent vars live, validates types, strips `%arg` on save, and patches caller on `%return`."""
    from litlib.transform.rewriter import append_args_to_dollar_call

    # 1. Token-safe caller patching handles positional, keyword, typed, and already-present args cleanly
    assert append_args_to_dollar_call("res = $stats.zscore(xs)", "stats.zscore", ["scale"]) == "res = $stats.zscore(xs, scale)"
    assert (
        append_args_to_dollar_call("res = $stats.zscore(xs, eps=1e-8)", "stats.zscore", ["scale"])
        == "res = $stats.zscore(xs, eps=1e-8, scale=scale)"
    )
    assert (
        append_args_to_dollar_call("res = $stats.zscore(xs: list[float]) -> list[float]", "stats.zscore", ["scale"])
        == "res = $stats.zscore(xs: list[float], scale) -> list[float]"
    )
    assert append_args_to_dollar_call("res = $stats.zscore(xs, scale)", "stats.zscore", ["scale"]) == "res = $stats.zscore(xs, scale)"

    ip, dh, rt = _setup_mock_solveit(tmp_path)
    ip.user_ns["xs"] = [1.0, 2.0, 3.0]
    ip.user_ns["scale"] = 10.0

    # 2. `%arg` outside an active frame raises RuntimeError cleanly
    with pytest.raises(RuntimeError, match="active inline"):
        ip.run_cell("%arg scale")

    # 3. Unfold new typed helper `$stats.scale_xs(xs: list[float]) -> list[float]`
    caller_src = "res = $stats.scale_xs(xs: list[float]) -> list[float]"
    m_call = dh.add_msg(caller_src, msg_type="code")
    dh.current_id = m_call
    ip.run_cell(caller_src)
    assert "scale" not in ip.user_ns

    # Type mismatch on `%arg` is rejected immediately without mutating signature
    with pytest.raises(TypeError, match="doesn't match annotation 'str'"):
        ip.run_cell("%arg scale: str")
    assert "scale" not in ip.user_ns

    # Pull `scale: float` from parent scope AND add a brand-new defaulted `offset: float = 1.0`
    body_m = next(m for m in dh.msgs if (m.get("meta") or {}).get("litlib_role") == "body")
    dh.update_msg(body_m["id"], content="%arg scale: float, offset: float = 1.0")
    dh.current_id = body_m["id"]
    card = ip.run_cell("%arg scale: float, offset: float = 1.0")
    assert "scale: float" in str(card)
    assert ip.user_ns["scale"] == 10.0
    assert ip.user_ns["offset"] == 1.0

    # Header & footer bookends both updated live symmetrically with the new signature!
    hdr = next(m for m in dh.msgs if (m.get("meta") or {}).get("litlib_role") == "header")
    ftr = next(m for m in dh.msgs if (m.get("meta") or {}).get("litlib_role") == "footer")
    assert hdr["content"] == "#### ↳ `$stats.scale_xs(xs: list[float], scale: float, offset: float = 1.0) -> list[float]`"
    assert ftr["content"] == "#### ↰ `$stats.scale_xs(xs: list[float], scale: float, offset: float = 1.0) -> list[float]`"

    # Finish with `%return` in a second cell (and also test inline `%arg` stripping!)
    ret_mid = dh.add_msg("%return [x * scale + offset for x in xs]", msg_type="code", msgid=body_m["id"], position="after")
    dh.current_id = ret_mid
    val = ip.run_cell("%return [x * scale + offset for x in xs]")
    assert val == [11.0, 21.0, 31.0]
    assert ip.user_ns["res"] == [11.0, 21.0, 31.0]

    # Caller cell automatically updated with `scale` (and NOT defaulted `offset`), while `%arg` cell was stripped from saved `.ipynb`!
    caller_after = dh.read_msgid(m_call)
    assert caller_after is not None
    assert caller_after["content"] == "res = $stats.scale_xs(xs: list[float], scale) -> list[float]"

    saved = read_notebook(tmp_path / "notebooks" / "stats" / "scale_xs.ipynb")
    all_src = "\n".join(c.source for c in saved.cells)
    assert "%arg" not in all_src
    assert "# inputs: xs: list[float], scale: float, offset: float = 1.0" in all_src
    assert ip.run_cell("$stats.scale_xs([1.0, 2.0], 5.0)") == [6.0, 11.0]
    assert ip.run_cell("$stats.scale_xs([1.0, 2.0], 5.0, offset=2.0)") == [7.0, 12.0]

    # 4. `%revert` after `%arg` leaves the caller cell untouched!
    m_rev = dh.add_msg("r2 = $stats.tmp_fn(xs)", msg_type="code")
    dh.current_id = m_rev
    ip.run_cell("r2 = $stats.tmp_fn(xs)")
    ip.run_cell("%arg scale")
    ip.run_cell("%revert")
    assert dh.read_msgid(m_rev)["content"] == "r2 = $stats.tmp_fn(xs)"  # type: ignore[index]


def test_return_submitted_from_bottom_composer_below_footer_saves_and_cleans(tmp_path: Path) -> None:
    """Submitting code + `%return` via SolveIt's bottom composer (appended below `#### ↰`) saves cleanly and removes the cell."""
    ip, dh, rt = _setup_mock_solveit(tmp_path)
    caller_src = "xs = [1.0, 2.0, 3.0]\n$stats.zscore(xs)"
    m_call = dh.add_msg(caller_src, msg_type="code")
    dh.current_id = m_call
    ip.run_cell(caller_src)
    assert len(rt._frame_stack) == 1

    # Simulate SolveIt's bottom composer appending a new cell at the VERY END (below `#### ↰`)
    impl_src = (
        "mu = sum(xs) / len(xs)\n"
        "std = (sum((x - mu) ** 2 for x in xs) / len(xs)) ** 0.5\n"
        "%return [(x - mu) / std for x in xs]"
    )
    m_bottom = dh.add_msg(impl_src, msg_type="code")  # appended after footer!
    dh.current_id = m_bottom
    val = ip.run_cell(impl_src)
    assert len(val) == 3 and abs(val[1]) < 1e-9

    # Caller cell is the ONLY cell remaining (header, blank body, footer, AND bottom-composer cell all removed!)
    assert [m["id"] for m in dh.msgs] == [m_call]

    # Saved notebook contains the real implementation (and NOT the unused blank scaffold cell) and runs cleanly!
    saved = read_notebook(tmp_path / "notebooks" / "stats" / "zscore.ipynb")
    assert len(saved.cells) == 1
    assert "mu = sum(xs) / len(xs)" in saved.cells[0].source
    res2 = ip.run_cell("$stats.zscore([10.0, 20.0, 30.0])")
    assert len(res2) == 3 and abs(res2[1]) < 1e-9


def test_error_unfold_traceback_maps_to_notebook_lines(tmp_path: Path) -> None:
    """Auto-unfold error tracebacks hide runtime/cache paths and point directly to the notebook cell & line (including `%return`)."""
    from litlib.resolver import clean_notebook, messages_to_notebook, write_notebook

    nb_dir = tmp_path / "notebooks" / "ml"
    nb_dir.mkdir(parents=True)
    write_notebook(
        clean_notebook(
            messages_to_notebook(
                [
                    {
                        "msg_type": "code",
                        "content": (
                            "import math\n"
                            "exps = [math.exp(x) for x in logits]\n"
                            "%return [round(e / sum(exps), 3) for e in exps]"
                        ),
                    }
                ],
                inputs_spec="logits",
            )
        ),
        nb_dir / "softmax.ipynb",
    )

    rt = LitlibRuntime(root_dir=tmp_path)
    from litlib.runtime.bridge import _LitlibPendingUnfold

    with pytest.raises(_LitlibPendingUnfold) as ei:
        rt.call("ml.softmax", [1000.0, 1001.0])
    tb = ei.value.tb
    assert "in $ml.softmax, line 2:" in tb
    assert "exps = [math.exp(x) for x in logits]" in tb
    assert "LitlibRuntime.py" not in tb
    assert ".litlib_cache" not in tb
    assert "_litlib_entry" not in tb
    assert ei.value.error_cell_idx == 1


def test_error_unfold_seeds_debug_crash_locals(tmp_path: Path) -> None:
    """Auto-unfolding on error seeds `%debug`-style crash-time locals (hoisted imports + intermediate vars + rebound inputs)."""
    from litlib.resolver import clean_notebook, messages_to_notebook, write_notebook

    nb_dir = tmp_path / "notebooks" / "ml"
    nb_dir.mkdir(parents=True)
    write_notebook(
        clean_notebook(
            messages_to_notebook(
                [
                    {
                        "msg_type": "code",
                        "content": (
                            "import math\n"
                            "def _helper(v):\n"
                            "    return v * 2\n"
                            "logits = [x + 1.0 for x in logits]\n"
                            "peak = max(logits)"
                        ),
                    },
                    {
                        "msg_type": "code",
                        "content": (
                            "exps = [math.exp(x) for x in logits]\n"
                            "%return [round(e / sum(exps), 3) for e in exps]"
                        ),
                    },
                ],
                inputs_spec="logits",
            )
        ),
        nb_dir / "softmax_debug.ipynb",
    )

    ip, dh, rt = _setup_mock_solveit(tmp_path)
    ip.user_ns["parent_only"] = "stay_hidden"
    m_call = dh.add_msg("$ml.softmax_debug([1000.0, 1001.0])", msg_type="code")
    dh.current_id = m_call
    ip.run_cell("$ml.softmax_debug([1000.0, 1001.0])")

    assert len(rt._frame_stack) == 1
    # Crash-time `%debug` state is live in isolated RAM:
    assert "math" in ip.user_ns and ip.user_ns["math"].exp(0) == 1.0
    assert callable(ip.user_ns["_helper"]) and ip.user_ns["_helper"](5) == 10
    assert ip.user_ns["peak"] == 1002.0
    assert ip.user_ns["logits"] == [1001.0, 1002.0]  # crash-time rebound value
    # Internal compiler plumbing and parent-scope variables stay hidden:
    assert "_litlib_entry" not in ip.user_ns
    assert "parent_only" not in ip.user_ns
    # Error card attached to cell 2 (the failing cell), NOT cell 1 or caller!
    code_cells = [m for m in dh.msgs if m["id"] != m_call and m["msg_type"] == "code"]
    assert len(code_cells) == 2
    assert not code_cells[0].get("output")
    err_outputs = json.loads(code_cells[1].get("output") or "[]")
    assert len(err_outputs) == 1 and err_outputs[0]["output_type"] == "error"
    assert err_outputs[0]["ename"] == "OverflowError"
    assert err_outputs[0]["evalue"] == "math range error"
    assert any("$ml.softmax_debug, cell 2, line 1" in ln for ln in err_outputs[0]["traceback"])
    assert any("----> 1" in ln for ln in err_outputs[0]["traceback"])
    assert any("\x1b[0;31m" in ln for ln in err_outputs[0]["traceback"])
    assert code_cells[1]["id"] in dh.browser_scripts[-1]

    # `%revert` cleanly restores parent scope and clears crash locals
    ip.run_cell("%revert")
    assert len(rt._frame_stack) == 0
    assert ip.user_ns["parent_only"] == "stay_hidden"
    assert "peak" not in ip.user_ns
    assert "_helper" not in ip.user_ns
    unload_ipython_extension(ip)


















