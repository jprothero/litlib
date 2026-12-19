from __future__ import annotations

from pathlib import Path
import pytest


def test_frame_and_resolve_path(tmp_path: Path) -> None:
    from litlib.core.Frame import Frame
    from litlib.core.resolve_path import resolve_path

    f = Frame(call_name="ml.softmax", nb_path=Path("notebooks/ml/softmax.ipynb"))
    assert f.call_name == "ml.softmax" and f.inputs == {} and f.extra == {}

    p = resolve_path("$ml.softmax", tmp_path)
    assert p.call_name == "ml.softmax"
    assert p.nb_path == (tmp_path / "notebooks" / "ml" / "softmax.ipynb").resolve()
    assert p.py_path == (tmp_path / "src" / "ml" / "softmax.py").resolve()
    assert p.module_name == "ml.softmax" and p.symbol_name == "softmax"
    assert p.is_private is False

    # Private names still get a real `py_path`: whether they reach `src/` is decided by `export_nb` (by reference)
    priv = resolve_path("_scratch.try_it", tmp_path)
    assert priv.is_private is True and priv.py_path == (tmp_path / "src" / "_scratch" / "try_it.py").resolve()

    with pytest.raises(ValueError, match="Relative"):
        resolve_path(".local", tmp_path)


def test_transform_source_slice1() -> None:
    import litlib.syntax as syntax_pkg
    from litlib.syntax._extract_arg_names import _extract_arg_names
    from litlib.syntax._find_close_paren import _find_close_paren
    from litlib.syntax._scan_trivia import _scan_trivia
    from litlib.syntax.transform_source import transform_source

    # Public API of `litlib.syntax` exposes ONLY `transform_source` (private `_` helpers stay internal!)
    assert syntax_pkg.__all__ == ["transform_source"]

    # 0. Composed syntax primitives
    s = "'a\\'b' + x"
    trivia = _scan_trivia(s, 0)
    assert trivia == ("'a\\'b'", 6) and s[trivia[1] :] == " + x"
    assert _scan_trivia("# comment\nx", 0) == ("# comment", 9)
    assert _find_close_paren("f(')', (1, 2)) + 1", 1) == 13
    assert _extract_arg_names("logits, # comment\n cfg.temp, clip=True") == ("logits", "temp")

    # 1. Core call, assignment, edit, return, revert
    assert (
        transform_source("$ml.softmax(logits)\n")
        == "__litlib__.call('ml.softmax', logits, _arg_names=('logits',))\n"
    )
    assert (
        transform_source("probs = $ml.softmax(logits, temp=1.0)\n")
        == "probs = __litlib__.call('ml.softmax', logits, temp=1.0, _assign='probs', _arg_names=('logits',))\n"
    )
    assert (
        transform_source("$!ml.softmax(logits)\n")
        == "__litlib__.call('ml.softmax', logits, _edit=True, _arg_names=('logits',))\n"
    )
    assert transform_source("%return probs\n") == "await __litlib__.emit(probs)\n"
    assert transform_source("%return\n") == "await __litlib__.emit(None)\n"
    assert transform_source("%revert\n") == "await __litlib__.revert()\n"

    # 2. Nested & multi-line calls (including trailing comma!) + `%return $...`
    ml_out = transform_source("y = $ml.outer(\n    $ml.inner(x),\n)\n")
    assert ml_out == "y = __litlib__.call('ml.outer', __litlib__.call('ml.inner', x, _arg_names=('x',)), _assign='y')\n"
    assert (
        transform_source("%return $ml.softmax(logits)\n")
        == "await __litlib__.emit(__litlib__.call('ml.softmax', logits, _arg_names=('logits',)))\n"
    )

    # 3. Safety: strings (including multi-line triple quotes), comments, !shell, %%cell magics stay untouched
    safe_src = 'msg = """\n$ml.softmax(1)\n%return x\n"""  # $ignored(2)\n!echo $HOME\n'
    assert transform_source(safe_src) == safe_src
    assert transform_source("%%bash\necho $ml.softmax(1)\n") == "%%bash\necho $ml.softmax(1)\n"


def test_nb_save_read_roundtrip(tmp_path: Path) -> None:
    import litlib.nb as nb_pkg
    from litlib.nb._clean_cell import _clean_cell
    from litlib.nb.read_nb import read_nb
    from litlib.nb.save_nb import save_nb

    # Public API of `litlib.nb` hides every private `_` helper
    assert nb_pkg.__all__ == ["export_nb", "export_package", "read_nb", "save_nb"]

    # 0. One message -> one sparse, git-clean cell (or None when empty)
    assert _clean_cell({"msg_type": "code", "content": "  \n"}, "c000") is None
    assert _clean_cell({"msg_type": "note", "content": ""}, "c000") is None
    code = _clean_cell({"msg_type": "code", "content": "x = 1\ny = 2", "output": "noise", "pinned": 0, "skipped": 1}, "c007")
    assert code == {
        "cell_type": "code", "execution_count": None, "id": "c007",
        "metadata": {"solveit": {"skipped": 1}}, "outputs": [], "source": ["x = 1\n", "y = 2"],
    }
    prompt = _clean_cell({"msg_type": "prompt", "content": "", "output": "AI reply"}, "c001")
    assert prompt is not None and prompt["cell_type"] == "markdown"
    assert prompt["metadata"] == {"solveit": {"msg_type": "prompt", "output": "AI reply"}}

    # 1. save_nb: gapless deterministic IDs, LF-only, trailing newline; read_nb inverts it
    msgs = [
        {"msg_type": "note", "content": "`(x: int) -> int`"},
        {"msg_type": "code", "content": ""},
        {"msg_type": "code", "content": "#| export\ny = x * 2", "exported": 1},
        {"msg_type": "code", "content": "%return y"},
    ]
    p = save_nb(msgs, tmp_path / "deep" / "dbl.ipynb")
    raw = p.read_bytes()
    assert raw.endswith(b"}\n") and b"\r" not in raw
    back = read_nb(p)
    assert [m["content"] for m in back] == ["`(x: int) -> int`", "#| export\ny = x * 2", "%return y"]
    assert back[1] == {"content": "#| export\ny = x * 2", "msg_type": "code", "exported": 1}

    # 2. Fixture round-trip: every litlib notebook re-saves byte-for-byte (modulo autocrlf checkout)
    nb_root = Path(__file__).resolve().parent.parent / "notebooks" / "litlib"
    fixtures = [*sorted(nb_root.rglob("*.ipynb")), nb_root.parent.parent / "CRAFT.ipynb"]
    assert len(fixtures) >= 10
    for f in fixtures:
        before = f.read_text(encoding="utf-8").replace("\r\n", "\n")
        after = save_nb(read_nb(f), tmp_path / "rt.ipynb").read_text(encoding="utf-8")
        assert after == before, f.name


def test_render_py_rules() -> None:
    from litlib.nb._hoist_imports import _hoist_imports
    from litlib.nb._render_py import _render_py
    from litlib.nb._rewrite_dollars import _rewrite_dollars

    # 0. `$` calls -> plain calls (nested too); strings and comments untouched
    assert _rewrite_dollars("y = $ml.outer($!ml.inner(x), '$no(1)')  # $no(2)") == (
        "y = outer(inner(x), '$no(1)')  # $no(2)",
        ["ml.outer", "ml.inner"],
    )
    assert _hoist_imports("from __future__ import annotations\n\nimport re\n# keep me\nx = re.compile('a')") == (
        "from __future__ import annotations\n\nimport re",
        "# keep me\nx = re.compile('a')",
    )

    # 1. Cell 0 is the only source of the signature; absolute import across packages
    body = [{"msg_type": "code", "content": "import math\ny = $ml.scale(x) * 2"}, {"msg_type": "code", "content": "%return y"}]
    src, refs = _render_py([{"msg_type": "note", "content": "`(x)`"}, *body], "app.double")
    assert refs == ["ml.scale"] and "from ml.scale import scale" in src
    assert "def double(x):\n    y = scale(x) * 2\n    return y" in src
    with pytest.raises(ValueError, match="no backticked signature"):
        _render_py(body, "app.double")
    with pytest.raises(ValueError, match="invalid signature"):
        _render_py([{"msg_type": "note", "content": "`(x`"}, *body], "app.double")

    # 2. Self-calls get no import; `%return <own name>` keeps a class at module level with Cell 0 docstring
    rec = [
        {"msg_type": "note", "content": "`(n: int) -> int`\n\nFactorial."},
        {"msg_type": "code", "content": "r = 1 if n < 2 else n * $pkg.fact(n - 1)\n%return r"},
    ]
    src, refs = _render_py(rec, "pkg.fact")
    assert refs == [] and "import" not in src and src.startswith("# Auto-exported by litlib from pkg.fact")
    assert 'def fact(n: int) -> int:\n    """Factorial."""' in src
    cls = [{"msg_type": "note", "content": "`() -> type[Box]`\n\nA box."}, {"msg_type": "code", "content": "class Box:\n    x = 1"}, {"msg_type": "code", "content": "%return Box"}]
    assert 'class Box:\n    """A box."""\n    x = 1' in _render_py(cls, "pkg.Box")[0]


def test_export_nb_self_export(tmp_path: Path) -> None:
    import os
    import shutil
    import subprocess
    import sys

    from litlib.nb.export_nb import export_nb
    from litlib.nb.export_package import export_package
    from litlib.nb.save_nb import save_nb

    # 0. litlib builds itself: exactly `src/litlib/`, file by file, and so does the copy that came out of it
    def files(root: Path) -> dict[str, str]:
        return {p.relative_to(root / "src").as_posix(): p.read_text(encoding="utf-8") for p in (root / "src" / "litlib").rglob("*.py")}

    repo = Path(__file__).resolve().parent.parent
    built, rebuilt = tmp_path / "built", tmp_path / "rebuilt"
    for root in (built, rebuilt):
        shutil.copytree(repo / "notebooks" / "litlib", root / "notebooks" / "litlib")
    export_package("litlib", built)
    real, mine = files(repo), files(built)
    assert sorted(mine) == sorted(real) and [name for name in real if mine[name] != real[name]] == []
    assert export_package("litlib", built) == []
    script = "import sys, litlib; from litlib.nb import export_package; export_package('litlib', sys.argv[1]); print(litlib.__file__, 'nbformat' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", script, str(rebuilt)], env={**os.environ, "PYTHONPATH": str(built / "src")}, cwd=tmp_path, capture_output=True, text=True, encoding="utf-8")
    assert out.returncode == 0 and out.stdout.split() == [str(built / "src" / "litlib" / "__init__.py"), "False"], out.stderr
    assert files(rebuilt) == mine

    # 1. A small exported helper is importable straight from `src/`
    ws = tmp_path / "ws"
    save_nb(
        [{"msg_type": "note", "content": "`(x)`"}, {"msg_type": "code", "content": "y = x * 2"}, {"msg_type": "code", "content": "%return y"}],
        ws / "notebooks" / "ml" / "double.ipynb",
    )
    changed = export_nb("ml.double", ws)
    assert [p.name for p in changed] == ["double.py", "__init__.py"]
    sys.path.insert(0, str(ws / "src"))
    try:
        from ml import double

        assert double(21) == 42
    finally:
        sys.path.remove(str(ws / "src"))
        for mod in ("ml", "ml.double"):
            sys.modules.pop(mod, None)

    # 2. Never overwrite a hand-written module
    (ws / "src" / "ml" / "double.py").write_text("def double(x):\n    return x\n", encoding="utf-8")
    with pytest.raises(FileExistsError, match="hand-written"):
        export_nb("ml.double", ws)


def test_export_package(tmp_path: Path) -> None:
    """A whole package is exported in one go, leftovers are removed, and nothing changes when a notebook is broken."""
    import shutil

    from litlib.nb.export_package import export_package
    from litlib.nb.save_nb import save_nb

    nbs, src = tmp_path / "notebooks", tmp_path / "src"

    def put(name: str, cell0: str, *cells: str) -> None:
        save_nb([{"msg_type": "note", "content": cell0}, *({"msg_type": "code", "content": c} for c in cells)], nbs.joinpath(*name.split(".")).with_suffix(".ipynb"))

    def tree() -> dict[str, str]:
        return {p.relative_to(src).as_posix(): p.read_text(encoding="utf-8") for p in src.rglob("*.py")}

    def names(changed: list[Path]) -> list[str]:
        return sorted(p.relative_to(src).as_posix() for p in changed)

    # 1. Public notebooks and what they call, in other packages too; not unused private ones, pages of notes or checkpoints
    put("ml.total", "`(xs)`", "%return $ml.deep.er._add(xs) + $stats.mean(xs)")
    put("ml.Frame", "Defines its own class.", "class Frame:\n    pass", "%return Frame")
    put("ml.deep.er._add", "`(xs)`", "%return sum(xs)")
    put("ml.deep.er.fn", "`() -> int`", "%return 1")
    put("ml.old.gone", "`() -> int`", "%return 2")
    put("ml._unused", "`()`", "%return 0")
    put("ml.My notes", "Just some notes.", "x = 1")
    (nbs / "ml" / ".ipynb_checkpoints").mkdir()
    shutil.copy(nbs / "ml" / "total.ipynb", nbs / "ml" / ".ipynb_checkpoints" / "total-checkpoint.ipynb")
    put("stats.mean", "`(xs)`", "%return sum(xs) / len(xs)")
    put("stats.other", "`(xs)`", "%return xs")
    first = export_package("ml", tmp_path)
    assert names(first) == sorted(tree()) == sorted([
        "ml/__init__.py", "ml/total.py", "ml/Frame.py", "ml/deep/__init__.py", "ml/deep/er/__init__.py", "ml/deep/er/_add.py", "ml/deep/er/fn.py",
        "ml/old/__init__.py", "ml/old/gone.py", "stats/__init__.py", "stats/mean.py",
    ])
    assert "__all__ = ['Frame', 'total', 'deep', 'old']" in tree()["ml/__init__.py"]
    assert export_package("$ml", tmp_path) == []

    # 2. A broken notebook anywhere in the call tree: all of them are named, and no file changes
    before = tree()
    put("ml.total", "`(xs)`", "%return $ml._half(xs) + $ml._later(xs) + 1")
    put("ml._half", "`(x`", "%return x")
    put("ml.deep.er.fn", "`() -> int`", "y = = 1", "%return y")
    (nbs / "ml" / "old" / "gone.ipynb").unlink()
    with pytest.raises(ValueError, match="can't be exported") as err:
        export_package("ml", tmp_path)
    lines = str(err.value).splitlines()
    assert [line.split(":")[0] for line in lines] == ["ml can't be exported", "- ml._half", "- ml._later", "- ml.deep.er.fn"] and lines[2].endswith("there is no such notebook")
    assert tree() == before

    # 3. Leftovers of deleted notebooks go, with subpackages that end up empty; one with a private module left only drops the name
    put("ml.total", "`(xs)`", "%return $ml.deep.er._add(xs)")
    (nbs / "ml" / "deep" / "er" / "fn.ipynb").unlink()
    assert names(export_package("ml", tmp_path)) == ["ml/__init__.py", "ml/deep/er/__init__.py", "ml/deep/er/fn.py", "ml/old/__init__.py", "ml/old/gone.py", "ml/total.py"]
    assert "__all__ = ['Frame', 'total', 'deep']" in tree()["ml/__init__.py"] and "import old" not in tree()["ml/__init__.py"]
    assert "__all__ = []" in tree()["ml/deep/er/__init__.py"] and "ml/deep/er/_add.py" in tree() and not any("old" in name for name in tree())

    # ... all the way up, when a chain of packages is left with nothing
    put("ml.total", "`(xs)`", "%return xs")
    shutil.rmtree(nbs / "ml" / "deep")
    assert names(export_package("ml", tmp_path)) == ["ml/__init__.py", "ml/deep/__init__.py", "ml/deep/er/__init__.py", "ml/deep/er/_add.py", "ml/total.py"]
    assert sorted(tree()) == ["ml/Frame.py", "ml/__init__.py", "ml/total.py", "stats/__init__.py", "stats/mean.py"] and "__all__ = ['Frame', 'total']" in tree()["ml/__init__.py"]

    # 4. Hand-written files are left alone, and keep their package
    for name, text in [("ml/hand.py", "x = 1\n"), ("ml/mine/__init__.py", "y = 2\n"), ("ml/plain/data.py", "z = 3\n")]:
        (src / name).parent.mkdir(exist_ok=True)
        (src / name).write_text(text, encoding="utf-8")
    export_package("ml", tmp_path)
    after = tree()
    assert (after["ml/hand.py"], after["ml/mine/__init__.py"], after["ml/plain/data.py"]) == ("x = 1\n", "y = 2\n", "z = 3\n") and "ml/plain/__init__.py" not in after
    assert export_package("ml", tmp_path) == []

    # 5. Not a package
    for wrong in ("nope", "ml.total"):
        with pytest.raises(FileNotFoundError, match=f"no package called {wrong}"):
            export_package(wrong, tmp_path)


def test_scope_stack_and_bind_inputs() -> None:
    from litlib.core.ScopeStack import ScopeStack

    # 0. ScopeStack isolates nested frames in place; startup names and IPython history stay shared
    ns = {"get_ipython": print, "In": []}
    s = ScopeStack(ns)
    ns["secret"] = 1
    s.push({"logits": [2.0, 1.0]})
    ns["_i7"] = "history"
    ns["_ii"] = "created after startup"
    assert set(ns) == {"get_ipython", "In", "logits", "_i7", "_ii"} and len(s) == 1
    s.push({"x": 3})
    ns["y"] = 4
    assert set(ns) == {"get_ipython", "In", "x", "y", "_i7", "_ii"} and len(s) == 2
    s.pop()
    assert set(ns) == {"get_ipython", "In", "logits", "_i7", "_ii"}
    s.pop()
    assert ns == {"get_ipython": print, "In": [], "secret": 1, "_i7": "history", "_ii": "created after startup"}
    assert s.ns is ns and len(s) == 0
    with pytest.raises(IndexError):
        s.pop()

    # 1. _bind_inputs with a signature: Python's own binding rules (unknown annotation names are fine)
    from litlib.core._bind_inputs import _bind_inputs as bind
    sig = "(logits: list[float], nb_path: Path = None, *, temp: float = 1.0)"
    assert bind(sig, ([2.0],), {"temp": 0.5}, ("logits",)) == ({"logits": [2.0], "nb_path": None, "temp": 0.5}, sig)
    with pytest.raises(TypeError):
        bind(sig, (), {}, ())

    # 2. Without one: call-site names and keywords; never invented names for literals or repeats
    assert bind(None, ([2.0],), {"temp": 0.5}, ("logits",)) == ({"logits": [2.0], "temp": 0.5}, "(logits, temp)")
    with pytest.raises(ValueError, match=r"argument 2 \(\[1, 2\]\) has none"):
        bind(None, ([2.0], [1, 2]), {}, ("logits", ""))
    with pytest.raises(ValueError, match="`x` is passed twice"):
        bind(None, (1, 1), {}, ("x", "x"))
    with pytest.raises(ValueError, match="`x` is passed twice"):
        bind(None, (1,), {"x": 2}, ("x",))


def test_refresh_modules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from litlib.nb.export_nb import export_nb
    from litlib.nb.save_nb import save_nb

    from litlib.core._refresh_modules import _refresh_modules as refresh
    # Write `.pyc` files like a normal interpreter (PYTHONDONTWRITEBYTECODE would hide the stale-bytecode trap)
    monkeypatch.setattr(sys, "dont_write_bytecode", False)

    def write_scale(factor: int) -> None:
        save_nb(
            [
                {"msg_type": "note", "content": "`(xs: list[float]) -> list[float]`\n\nScale values."},
                {"msg_type": "code", "content": f"out = [x * {factor} for x in xs]"},
                {"msg_type": "code", "content": "%return out"},
            ],
            tmp_path / "notebooks" / "rf_ml" / "scale.ipynb",
        )

    write_scale(2)
    save_nb(
        [
            {"msg_type": "note", "content": "`(xs: list[float]) -> float`\n\nSum of scaled values."},
            {"msg_type": "code", "content": "total = sum($rf_ml.scale(xs))"},
            {"msg_type": "code", "content": "%return total"},
        ],
        tmp_path / "notebooks" / "rf_app" / "predict.ipynb",
    )
    export_nb("rf_ml.scale", tmp_path)
    export_nb("rf_app.predict", tmp_path)

    src = tmp_path / "src"
    sys.path.insert(0, str(src))
    try:
        from rf_app import predict
        from rf_ml import scale

        # The package attribute `rf_app.predict` is the function (its `__init__` re-exports it), so reach the module via sys.modules
        predict_mod = sys.modules["rf_app.predict"]
        user_ns = {"scale": scale, "predict": predict}
        assert predict([1.0, 2.0]) == 6.0

        # Same-length edit exported within the same second: the stale `.pyc` must not win
        write_scale(3)
        changed = export_nb("rf_ml.scale", tmp_path)
        reloaded = refresh(changed, src, user_ns)
        assert [p.name for p in changed] == ["scale.py"] and reloaded == ["rf_ml.scale"]  # __init__.py unchanged: the swap refreshes it
        fresh = sys.modules["rf_ml.scale"].scale
        assert user_ns["scale"] is fresh and sys.modules["rf_ml"].scale is fresh
        assert predict_mod.scale is fresh and predict([1.0, 2.0]) == 9.0
        assert refresh([], src, user_ns) == []
    finally:
        sys.path.remove(str(src))
        for mod in ("rf_ml", "rf_ml.scale", "rf_app", "rf_app.predict"):
            sys.modules.pop(mod, None)


def test_runtime_milestone_real_shell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """Slice 1 end to end in a real IPython shell: `$` -> unfold -> `%return` -> `src/` -> direct calls."""
    import sys

    from IPython.core.interactiveshell import InteractiveShell
    from traitlets.config import Config

    import litlib
    from litlib.core.Runtime import Runtime
    from litlib.nb.read_nb import read_nb
    from litlib.nb.save_nb import save_nb

    monkeypatch.setenv("IPYTHONDIR", str(tmp_path / "ipython"))
    cfg = Config()
    cfg.HistoryManager.enabled = False
    ip = InteractiveShell.instance(config=cfg)
    ws = tmp_path / "ws"
    (ws / "notebooks").mkdir(parents=True)
    run = ip.run_cell
    try:
        # 0. Loading twice never double-fires: exactly one runtime's hooks and transformer stay registered
        litlib.load_ipython_extension(ip, ws)
        rt = litlib.load_ipython_extension(ip, ws)
        assert ip.user_ns["__litlib__"] is rt
        for event in ("pre_run_cell", "post_run_cell"):
            assert [h for h in ip.events.callbacks[event] if isinstance(getattr(h, "__self__", None), Runtime)] == [getattr(rt, event)]
        assert [t for t in ip.input_transformers_cleanup if isinstance(getattr(t, "__self__", None), Runtime)] == [rt.transform]

        # 1. A missing notebook unfolds: the calling cell halts and the frame sees only its inputs
        assert run("logits = [2.0, 1.0, 0.0]\nsecret = 42").success
        r = run("probs = $ml.softmax(logits)")
        assert isinstance(r.error_in_exec, Runtime.Unfold) and len(rt.frames) == 1
        assert "↳ ml.softmax(logits): build it" in capsys.readouterr().out
        assert ip.user_ns["logits"] == [2.0, 1.0, 0.0] and "secret" not in ip.user_ns and "probs" not in ip.user_ns

        # 2. Build it cell by cell (a failing cell is not recorded), then `%return`
        assert run("import math").success
        assert not run("1 / 0").success
        assert run("m = max(logits)\nexps = [math.exp(x - m) for x in logits]\nprobs_out = [e / sum(exps) for e in exps]").success
        r = run("%return probs_out")
        assert r.success and not rt.frames
        assert [m["content"] for m in read_nb(ws / "notebooks" / "ml" / "softmax.ipynb")] == [
            "`(logits)`",
            "import math",
            "m = max(logits)\nexps = [math.exp(x - m) for x in logits]\nprobs_out = [e / sum(exps) for e in exps]",
            "%return probs_out",
        ]
        assert (ws / "src" / "ml" / "softmax.py").is_file()
        assert ip.user_ns["secret"] == 42 and "exps" not in ip.user_ns and abs(sum(ip.user_ns["probs"]) - 1) < 1e-9

        # 3. Now it exists: `$` runs `src/` directly, and a plain import works too
        assert run("$ml.softmax([0.0, 0.0])").result == [0.5, 0.5]
        assert run("from ml import softmax\nsoftmax([0.0, 0.0])").result == [0.5, 0.5]

        # 4. `$!` reopens with the old cells (minus the old `%return`); `%return` refreshes the earlier `softmax`
        r = run("$!ml.softmax(logits)")
        assert isinstance(r.error_in_exec, Runtime.Unfold) and "softmax" not in ip.user_ns
        assert run("probs_out = [x / 10 for x in logits]").success
        assert run("%return probs_out").success
        assert run("softmax([10.0, 0.0])").result == [1.0, 0.0]
        assert sum(m["content"].startswith("%return") for m in read_nb(ws / "notebooks" / "ml" / "softmax.ipynb")) == 1

        # 5. `%revert` saves nothing and restores the parent scope
        assert isinstance(run("$ml.later(5)").error_in_exec, ValueError) and not rt.frames
        assert isinstance(run("$ml.later(n=5)").error_in_exec, Runtime.Unfold)
        assert ip.user_ns["n"] == 5 and run("tmp = 1").success
        assert run("%revert").success
        assert not rt.frames and "tmp" not in ip.user_ns and ip.user_ns["secret"] == 42
        assert not (ws / "notebooks" / "ml" / "later.ipynb").exists()

        # 6. Fresh checkout: a notebook with no `src/` file is exported on first call
        save_nb(
            [{"msg_type": "note", "content": "`(x)`"}, {"msg_type": "code", "content": "%return x + 1"}],
            ws / "notebooks" / "cold" / "add1.ipynb",
        )
        assert run("$cold.add1(1)").result == 2 and (ws / "src" / "cold" / "add1.py").is_file()

        # 7. Private notebooks run in memory and never reach `src/`
        assert isinstance(run("$_scratch.twice(n=3)").error_in_exec, Runtime.Unfold)
        assert run("%return n * 2").success
        assert (ws / "notebooks" / "_scratch" / "twice.ipynb").is_file() and not (ws / "src" / "_scratch").exists()
        assert run("$_scratch.twice(21)").result == 42
    finally:
        InteractiveShell.clear_instance()
        sys.path[:] = [p for p in sys.path if p != str((ws / "src").resolve())]
        for mod in [m for m in sys.modules if m.split(".")[0] in ("ml", "cold", "_scratch")]:
            sys.modules.pop(mod, None)


class _FakeDialog:
    """In-memory stand-in for SolveIt's `dialoghelper.core`: an ordered list of messages behind the same async functions."""

    def __init__(self) -> None:
        self.msgs: list[dict] = []
        self.current: str | None = None
        self.n = 0
        self.js: list[str] = []

    def at(self, mid: str | None) -> int:
        return [m["id"] for m in self.msgs].index(mid)

    def texts(self) -> list[str]:
        return [m["content"] for m in self.msgs]

    def add(self, content: str, msg_type: str = "code", after: str | None = None, **flags: object) -> str:
        self.n += 1
        msg = {"id": f"_m{self.n}", "content": content, "msg_type": msg_type, "output": "", **flags}
        self.msgs.insert(len(self.msgs) if after is None else self.at(after) + 1, msg)
        return msg["id"]

    async def find_msgs(self, include_output: bool = False, include_meta: bool = False, include_skipped: bool = False) -> list[dict]:
        assert include_output and include_meta and include_skipped
        return [dict(m) for m in self.msgs]

    async def read_msg(self, n: int = -1, relative: bool = True) -> dict | None:
        assert (n, relative) == (0, True)
        return dict(self.msgs[self.at(self.current)]) if self.current else None

    async def add_msg(self, content: str, msg_type: str = "note", msgid: str | None = None, position: str = "after", **flags: object) -> str:
        assert position == "after" and msgid is not None
        return self.add(content, msg_type, msgid, **flags)

    async def del_msgs(self, ids: str) -> None:
        gone = ids.split(",")
        self.msgs = [m for m in self.msgs if m["id"] not in gone]

    async def update_msg(self, id: str | None = None, **fields: object) -> None:
        self.msgs[self.at(id)].update(fields)

    async def browser(self, js: str, wait: bool = True) -> None:
        assert wait is False
        self.js.append(js)

    def focused(self) -> str:
        return next(js for js in reversed(self.js) if "selectMsg" in js).strip().splitlines()[0]

    def indents(self) -> list[list[list[str]]]:
        """The frames each indent script was sent for, oldest first."""
        import json
        import re

        found = [re.search(r"state\.pairs = (.*);", js) for js in self.js]
        return [json.loads(m[1]) for m in found if m]


def _real_shell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from IPython.core.interactiveshell import InteractiveShell
    from traitlets.config import Config

    monkeypatch.setenv("IPYTHONDIR", str(tmp_path / "ipython"))
    cfg = Config()
    cfg.HistoryManager.enabled = False
    ws = tmp_path / "ws"
    (ws / "notebooks").mkdir(parents=True)
    return InteractiveShell.instance(config=cfg), ws


def _drop_shell(ws: Path, packages: tuple[str, ...]) -> None:
    import sys

    from IPython.core.interactiveshell import InteractiveShell

    InteractiveShell.clear_instance()
    sys.path[:] = [p for p in sys.path if p != str((ws / "src").resolve())]
    for mod in [m for m in sys.modules if m.split(".")[0] in packages]:
        sys.modules.pop(mod, None)


def test_bridge_solveit_dialog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """The same story inside a (fake) SolveIt dialog: bookends in, cells collected from the dialog, frame folded away."""
    import asyncio
    import json

    import litlib
    from litlib.core.Runtime import Runtime
    from litlib.nb.read_nb import read_nb

    ip, ws = _real_shell(tmp_path, monkeypatch)
    dlg = _FakeDialog()

    def run(mid: str):
        dlg.current = mid
        r = ip.run_cell(dlg.msgs[dlg.at(mid)]["content"])
        dlg.current = None  # like SolveIt, the running cell is unknown once it has finished
        return r

    async def kernel(mid: str):
        # How ipykernel runs a cell: inside its event loop, with `post_run_cell` fired from that loop
        dlg.current = mid
        code = dlg.msgs[dlg.at(mid)]["content"]
        r = await ip.run_cell_async(code, transformed_cell=ip.transform_cell(code))
        dlg.current = None
        ip.events.trigger("post_run_cell", r)
        await asyncio.gather(*rt._tasks)
        return r

    def between(head: str, foot: str) -> list[dict]:
        return dlg.msgs[dlg.at(head) + 1 : dlg.at(foot)]

    try:
        rt = litlib.load_ipython_extension(ip, ws, dh=dlg)
        assert rt.bridge is not None and rt.bridge.dh is dlg

        # 1. A new frame opens under the calling cell: `↳`, one blank cell to type into, `↰`
        c_logits = dlg.add("logits = [2.0, 1.0, 0.0]\nsecret = 42")
        assert run(c_logits).success
        c_call = dlg.add("probs = $ml.softmax(logits)", output='[{"output_type": "error", "ename": "Unfold"}]')
        assert isinstance(run(c_call).error_in_exec, Runtime.Unfold)
        assert dlg.msgs[dlg.at(c_call)]["output"] == ""  # SolveIt's empty error box on the halted cell is cleared
        frame = rt.frames[-1]
        assert frame.caller_msgid == c_call
        assert dlg.texts()[2:] == ["#### ↳ `$ml.softmax(logits)`", "", "#### ↰ `$ml.softmax(logits)`"]
        blank = between(frame.header_msgid, frame.footer_msgid)[0]["id"]
        assert dlg.focused() == f'const id = "{blank}", edit = true;'  # the blank cell opens for typing
        assert "↳" not in capsys.readouterr().out  # the bookends mark the frame: no banner

        # 2. Type into the blank cell, add one inside the bookends and one below `↰` (SolveIt's bottom input box)
        dlg.msgs[dlg.at(blank)].update(content="import math", pinned=1)
        assert run(blank).success
        assert run(dlg.add("m = max(logits)\nexps = [math.exp(x - m) for x in logits]", after=blank)).success
        assert "secret" not in ip.user_ns
        assert run(dlg.add("probs_out = [e / sum(exps) for e in exps]")).success

        # 3. `%return` saves exactly the frame's cells, folds them away, and binds `probs`
        assert run(dlg.add("%return probs_out")).success
        assert not rt.frames and dlg.texts() == ["logits = [2.0, 1.0, 0.0]\nsecret = 42", "probs = $ml.softmax(logits)"]
        saved = read_nb(ws / "notebooks" / "ml" / "softmax.ipynb")
        assert [m["content"] for m in saved] == [
            "`(logits)`",
            "import math",
            "m = max(logits)\nexps = [math.exp(x - m) for x in logits]",
            "probs_out = [e / sum(exps) for e in exps]",
            "%return probs_out",
        ]
        assert saved[1].get("pinned") == 1 and (ws / "src" / "ml" / "softmax.py").is_file()
        assert ip.user_ns["secret"] == 42 and abs(sum(ip.user_ns["probs"]) - 1) < 1e-9
        assert dlg.msgs[dlg.at(c_call)]["output"] == ""
        assert dlg.focused() == f'const id = "{c_call}", edit = false;'  # the caller is last, so it stays selected

        # 4. A bare `$!` call reopens every saved cell, `%return` included (flags kept); sending a fresh `%return`
        #    from the bottom saves exactly one, and the result lands under the calling cell
        nb_path = ws / "notebooks" / "ml" / "softmax.ipynb"
        c_edit = dlg.add("$!ml.softmax([0.0, 0.0])")
        assert isinstance(run(c_edit).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]
        inside = between(frame.header_msgid, frame.footer_msgid)
        # a Cell 0 that is only the signature stays out of the dialog (`↳` shows it) and comes back on save
        assert [m["content"] for m in inside] == [m["content"] for m in saved[1:]] and inside[0].get("pinned") == 1
        assert dlg.focused() == f'const id = "{inside[0]["id"]}", edit = true;'  # the first code cell, not the cell below
        for m in inside[:-1]:
            if m["msg_type"] == "code":
                assert run(m["id"]).success
        assert run(dlg.add("%return probs_out")).success
        assert dlg.texts() == ["logits = [2.0, 1.0, 0.0]\nsecret = 42", "probs = $ml.softmax(logits)", "$!ml.softmax([0.0, 0.0])"]
        assert json.loads(dlg.msgs[dlg.at(c_edit)]["output"])[0]["data"]["text/plain"] == "[0.5, 0.5]"
        assert [m["content"] for m in read_nb(nb_path)] == [m["content"] for m in saved]

        # 5. Running the reopened `%return` cell itself returns; `%revert` sent from the top of a frame folds all of it away
        c_again = dlg.add("again = $!ml.softmax(logits)")
        assert isinstance(run(c_again).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]
        for m in between(frame.header_msgid, frame.footer_msgid):
            if m["msg_type"] == "code":
                assert run(m["id"]).success
        assert not rt.frames and dlg.texts()[-1] == "again = $!ml.softmax(logits)" and ip.user_ns["again"] == ip.user_ns["probs"]
        before, nb_bytes = dlg.texts(), nb_path.read_bytes()
        c_rev = dlg.add("$!ml.softmax(logits)")
        assert isinstance(run(c_rev).error_in_exec, Runtime.Unfold)
        assert run(dlg.add("%revert", after=rt.frames[-1].header_msgid)).success
        assert dlg.texts() == [*before, "$!ml.softmax(logits)"] and nb_path.read_bytes() == nb_bytes
        c_new = dlg.add("$ml.later(n=5)")
        assert isinstance(run(c_new).error_in_exec, Runtime.Unfold)
        assert run(dlg.add("%revert")).success
        assert dlg.msgs[-1]["id"] == c_new and dlg.msgs[-1]["output"] == "" and len(dlg.msgs) == len(before) + 2
        assert not (ws / "notebooks" / "ml" / "later.ipynb").exists()

        # 6. Once a cell has finished, its id is still found from its source
        assert asyncio.run(rt.bridge.current_id("$!ml.softmax([0.0, 0.0])")) == c_edit
        asyncio.run(rt.bridge.focus("abc"))
        assert dlg.focused() == 'const id = "_abc", edit = false;'  # element ids carry a `_` prefix

        # 7. Mid-dialog in a kernel's running loop (as in SolveIt): dialog work runs as tasks after the cell, and a
        #    `%return` typed at the very bottom leaves the older cells between the frame and it untouched
        async def mid_dialog() -> None:
            c_mid = dlg.add("z = $ml.g(k=4)", after=c_logits)
            assert isinstance((await kernel(c_mid)).error_in_exec, Runtime.Unfold)
            frame = rt.frames[-1]
            assert frame.caller_msgid == c_mid and dlg.at(frame.header_msgid) == dlg.at(c_mid) + 1
            assert (await kernel(dlg.add("%return k ** 2"))).success
            assert dlg.focused() == f'const id = "{dlg.msgs[dlg.at(c_mid) + 1]["id"]}", edit = false;'  # the cell below

        before = dlg.texts()
        asyncio.run(mid_dialog())
        assert dlg.texts() == [before[0], "z = $ml.g(k=4)", *before[1:]] and ip.user_ns["z"] == 16
        assert [m["content"] for m in read_nb(ws / "notebooks" / "ml" / "g.ipynb")] == ["`(k)`", "%return k ** 2"]

        # 8. A dialog update that fails as a task is reported, never silent
        async def broken() -> None:
            raise RuntimeError("no dialog")

        async def spawn_broken() -> None:
            await asyncio.wait([rt._spawn(broken())])

        asyncio.run(spawn_broken())
        assert "litlib: SolveIt dialog update failed: RuntimeError('no dialog')" in capsys.readouterr().out
    finally:
        _drop_shell(ws, ("ml",))


def test_runtime_private_helper_in_src_stays_hot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A `_` helper a public notebook pulled into `src/` is re-exported (and reloaded) when edited directly via `$!`."""
    import sys

    import litlib
    from litlib.nb.export_nb import export_nb
    from litlib.nb.save_nb import save_nb

    ip, ws = _real_shell(tmp_path, monkeypatch)
    nb = ws / "notebooks" / "pk"
    save_nb([{"msg_type": "note", "content": "`(x)`"}, {"msg_type": "code", "content": "%return x * 2"}], nb / "_helper.ipynb")
    save_nb([{"msg_type": "note", "content": "`(x)`"}, {"msg_type": "code", "content": "%return $pk._helper(x) + 1"}], nb / "pub.ipynb")
    export_nb("pk.pub", ws)
    helper_py = ws / "src" / "pk" / "_helper.py"
    assert helper_py.is_file()
    try:
        litlib.load_ipython_extension(ip, ws)
        assert ip.run_cell("$pk._helper(5)").result == 10 and "pk._helper" in sys.modules
        assert ip.run_cell("$!pk._helper(5)").error_in_exec is not None
        assert ip.run_cell("%return x * 3").success
        assert "x * 3" in helper_py.read_text(encoding="utf-8")
        assert ip.run_cell("$pk._helper(5)").result == 15
    finally:
        _drop_shell(ws, ("pk",))


def test_callback_bus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """Callbacks fire in `order` at each lifecycle point, and can short-circuit, cancel, or recover."""
    import sys

    import litlib
    from litlib.callbacks.AutoExportCB import AutoExportCB
    from litlib.core.Callback import Callback
    from litlib.core.Runtime import Runtime
    from litlib.nb.read_nb import read_nb

    ip, ws = _real_shell(tmp_path, monkeypatch)
    log: list[tuple[str, str]] = []

    class Log(Callback):
        order = 10

        def before_call(self, rt, ctx): log.append(("before_call", ctx.call_name))
        def after_call(self, rt, ctx): log.append(("after_call", ctx.call_name))
        def on_error(self, rt, ctx): log.append(("on_error", type(ctx.exc).__name__))
        def before_enter(self, rt, ctx): log.append(("before_enter", ctx.call_name))
        def after_enter(self, rt, ctx): log.append(("after_enter", ctx.call_name))
        def before_return(self, rt, ctx): log.append(("before_return", ctx.messages[-1]["content"]))
        def after_return(self, rt, ctx): log.append(("after_return", repr(ctx.return_value)))
        def before_revert(self, rt, ctx): log.append(("before_revert", ctx.call_name))
        def after_revert(self, rt, ctx): log.append(("after_revert", ctx.call_name))

    class Gate(Callback):  # order 0: runs before Log, though listed after it
        def before_call(self, rt, call):
            if call.call_name == "ml.cached" and not call.edit:
                raise Callback.ShortCircuit(42)

        def on_error(self, rt, call):
            if isinstance(call.exc, ZeroDivisionError):
                raise Callback.ShortCircuit(float("inf"))

        def before_enter(self, rt, frame):
            if frame.call_name == "ml.blocked":
                raise Callback.CancelEnter("ml.blocked: not today")

        async def before_return(self, rt, frame):  # async hooks are awaited on the frame path
            if frame.return_value is None:
                raise Callback.CancelReturn("refusing to return None")

    run = ip.run_cell
    try:
        rt = litlib.load_ipython_extension(ip, ws, cbs=[Log(), Gate(), AutoExportCB()])

        # 1. `before_call` runs before the notebook is looked up: a short circuit answers a call to a notebook
        #    that doesn't exist, and stops later hooks; `$!` still opens it
        assert run("$ml.cached(x=1)").result == 42 and log == [] and not rt.frames
        assert isinstance(run("$!ml.cached(x=1)").error_in_exec, Runtime.Unfold)
        assert run("%revert").success and not rt.frames
        assert log == [("before_call", "ml.cached"), ("before_enter", "ml.cached"), ("after_enter", "ml.cached"),
                       ("before_revert", "ml.cached"), ("after_revert", "ml.cached")]

        # 2. `CancelEnter`: no frame opens, the cell stops (nothing after the call runs), and the reason is shown
        capsys.readouterr()
        r = run("y = $ml.blocked(n=1)\nafter = True")
        assert isinstance(r.error_in_exec, Callback.CancelEnter) and not rt.frames and "after" not in ip.user_ns
        assert "ml.blocked: not today" in capsys.readouterr().out

        # 3. `CancelReturn`: the frame stays open and nothing is saved; the retry saves exactly one `%return`
        log.clear()
        assert isinstance(run("$ml.div(n=1)").error_in_exec, Runtime.Unfold)
        r = run("%return")
        assert isinstance(r.error_in_exec, Callback.CancelReturn) and len(rt.frames) == 1
        assert "refusing to return None" in capsys.readouterr().out and not (ws / "notebooks" / "ml" / "div.ipynb").exists()
        assert run("%return 1 / n").success and not rt.frames
        assert [m["content"] for m in read_nb(ws / "notebooks" / "ml" / "div.ipynb")] == ["`(n)`", "%return 1 / n"]
        assert (ws / "src" / "ml" / "div.py").is_file()
        assert log == [("before_call", "ml.div"), ("before_enter", "ml.div"), ("after_enter", "ml.div"),
                       ("before_return", "%return 1 / n"), ("after_return", "1.0")]

        # 4. Direct calls: `after_call` sees the value; `on_error` can recover with a short circuit (which stops
        #    later hooks, so Log never sees the ZeroDivisionError), or let the error raise
        log.clear()
        assert run("$ml.div(2)").result == 0.5
        assert run("$ml.div(0)").result == float("inf")
        assert isinstance(run("$ml.div('a')").error_in_exec, TypeError)
        assert log == [("before_call", "ml.div"), ("after_call", "ml.div"),
                       ("before_call", "ml.div"),
                       ("before_call", "ml.div"), ("on_error", "TypeError")]

        # 5. `AutoExportCB` checks in `before_return`: a notebook that can't be exported keeps its frame open to fix
        auto = sys.modules["litlib.callbacks.AutoExportCB"]
        monkeypatch.setattr(auto, "_render_py", lambda messages, call_name: 1 / 0)
        assert isinstance(run("$ml.twice(n=2)").error_in_exec, Runtime.Unfold)
        assert isinstance(run("%return n * 2").error_in_exec, Callback.CancelReturn) and len(rt.frames) == 1
        assert "can't be exported" in capsys.readouterr().out and not (ws / "notebooks" / "ml" / "twice.ipynb").exists()
        monkeypatch.undo()
        assert run("%return n * 2").success and (ws / "src" / "ml" / "twice.py").is_file()

        # 6. Without `AutoExportCB`, `%return` still saves the notebook but leaves `src/` alone
        rt = litlib.load_ipython_extension(ip, ws, cbs=[])
        assert isinstance(run("$ml.raw(n=1)").error_in_exec, Runtime.Unfold)
        assert run("%return n").success
        assert (ws / "notebooks" / "ml" / "raw.ipynb").is_file() and not (ws / "src" / "ml" / "raw.py").exists()
    finally:
        _drop_shell(ws, ("ml",))


def test_debug_unfold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """A failing `$` call opens the notebook where it failed, with its crash-time variables and the failing cell marked."""
    import json

    import litlib
    from litlib.callbacks.AutoExportCB import AutoExportCB
    from litlib.core.Runtime import Runtime
    from litlib.nb.export_nb import export_nb
    from litlib.nb.save_nb import save_nb

    ip, ws = _real_shell(tmp_path, monkeypatch)
    nb = ws / "notebooks"
    sig = lambda s: {"msg_type": "note", "content": s}  # noqa: E731
    py = lambda s: {"msg_type": "code", "content": s}  # noqa: E731
    save_nb([sig("`(xs)`"), py("import math"), py("m = max(xs)\nexps = [math.exp(x) for x in xs]"), py("%return sum(exps)")], nb / "ml" / "lse.ipynb")
    save_nb([sig("`(x)`"), py("%return 1 / x")], nb / "ml" / "inv.ipynb")
    save_nb([sig("`(x)`"), py("%return $ml.inv(x) * 2")], nb / "ml" / "outer.ipynb")
    save_nb([sig("`(n)`"), py("%return 1 / n")], nb / "_scratch" / "boom.ipynb")
    for name in ("ml.lse", "ml.outer"):
        export_nb(name, ws)
    assert (ws / "src" / "ml" / "inv.py").is_file()  # a public callee with no module yet follows its caller
    dlg = _FakeDialog()

    def run(mid: str):
        dlg.current = mid
        r = ip.run_cell(dlg.msgs[dlg.at(mid)]["content"])
        dlg.current = None
        return r

    try:
        rt = litlib.load_ipython_extension(ip, ws, dh=dlg)

        # 1. A failure in the called notebook opens it with the crash-time variables (inputs, locals, imports) and
        #    no Python internals; the failing cell carries a coloured traceback and the focus
        c_call = dlg.add("probs = $ml.lse([1000.0])")
        assert isinstance(run(c_call).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]
        assert frame.call_name == "ml.lse" and frame.sig == "(xs)" and frame.assign_target == "probs"
        assert ip.user_ns["xs"] == [1000.0] and ip.user_ns["m"] == 1000.0 and ip.user_ns["math"].__name__ == "math"
        assert ip.user_ns["__name__"] == "__main__" and "lse" not in ip.user_ns and "annotations" not in ip.user_ns
        inside = dlg.msgs[dlg.at(frame.header_msgid) + 1 : dlg.at(frame.footer_msgid)]
        assert dlg.texts()[dlg.at(frame.header_msgid)] == "#### ↳ `$ml.lse(xs)`"
        failing = inside[1]
        err = json.loads(failing["output"])[0]
        assert err["ename"] == "OverflowError" and err["evalue"] == "math range error"
        assert "\x1b[0;36min $ml.lse at cell 2, line 2\x1b[0m" in err["traceback"] and "\x1b[1;32m----> 2\x1b[0m exps = [math.exp(x) for x in xs]" in err["traceback"]
        assert dlg.focused() == f'const id = "{failing["id"]}", edit = true;'

        # 2. Fix the cell in place, rerun it, run `%return`: `probs` binds, and `src/` has the fix
        dlg.msgs[dlg.at(failing["id"])]["content"] = "m = max(xs)\nexps = [math.exp(x - m) for x in xs]"
        assert run(failing["id"]).success
        assert run(inside[2]["id"]).success and not rt.frames
        assert ip.user_ns["probs"] == 1.0 and ip.run_cell("$ml.lse([1000.0])").result == 1.0

        # 3. A failure deeper down opens the inner notebook, which binds nothing on `%return`
        c_outer = dlg.add("r = $ml.outer(0)")
        assert isinstance(run(c_outer).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]
        assert frame.call_name == "ml.inv" and frame.assign_target is None and ip.user_ns["x"] == 0
        assert json.loads(dlg.msgs[dlg.at(frame.header_msgid) + 1]["output"])[0]["ename"] == "ZeroDivisionError"
        assert run(dlg.add("%revert")).success and not rt.frames

        # 4. No notebook frame in the traceback (a wrong argument count): the error raises as usual
        assert isinstance(ip.run_cell("$ml.inv(1, 2)").error_in_exec, TypeError) and not rt.frames

        # 5. Plain IPython: the banner names the error; private in-memory notebooks unfold too
        rt = litlib.load_ipython_extension(ip, ws)
        capsys.readouterr()
        assert isinstance(ip.run_cell("$ml.inv(0)").error_in_exec, Runtime.Unfold)
        assert "↳ ml.inv(x): failed — ZeroDivisionError: division by zero — fix it, then" in capsys.readouterr().out
        assert ip.run_cell("%revert").success
        assert isinstance(ip.run_cell("$_scratch.boom(0)").error_in_exec, Runtime.Unfold)
        assert rt.frames[-1].call_name == "_scratch.boom" and ip.user_ns["n"] == 0
        assert ip.run_cell("%revert").success

        # 6. Without `DebugUnfoldCB`, a failing call just raises
        litlib.load_ipython_extension(ip, ws, cbs=[AutoExportCB()])
        assert isinstance(ip.run_cell("$ml.inv(0)").error_in_exec, ZeroDivisionError)
    finally:
        _drop_shell(ws, ("ml", "_scratch"))


def test_debug_unfold_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """After a nested failure is fixed, `%return` re-runs the calling cell; a new failure there opens the next notebook."""
    import asyncio
    import json

    import litlib
    from litlib.core.Runtime import Runtime
    from litlib.nb.export_nb import export_nb
    from litlib.nb.save_nb import save_nb

    ip, ws = _real_shell(tmp_path, monkeypatch)
    nb = ws / "notebooks" / "ml"
    sig = lambda s: {"msg_type": "note", "content": s}  # noqa: E731
    py = lambda s: {"msg_type": "code", "content": s}  # noqa: E731
    for name, body in [("inv", "%return 1 / x"), ("outer", "%return $ml.inv(x) * 2"), ("a", "%return 1 / x"), ("b", "%return 10 // x"),
                       ("chain", "%return $ml.a(x) + $ml.b(x)"), ("c", "%return 1 / x"), ("wrap", "%return $ml.c(x)"),
                       ("d", "%return 1 / x"), ("wrapd", "%return $ml.d(x) - 1")]:
        save_nb([sig("`(x)`"), py(body)], nb / f"{name}.ipynb")
    for name in ("outer", "chain", "wrap", "wrapd"):
        export_nb(f"ml.{name}", ws)
    dlg = _FakeDialog()
    rt = None

    async def kernel(mid: str):
        # How ipykernel runs a cell: inside its event loop, with `post_run_cell` fired from that loop
        dlg.current = mid
        code = dlg.msgs[dlg.at(mid)]["content"]
        r = await ip.run_cell_async(code, transformed_cell=ip.transform_cell(code))
        dlg.current = None
        ip.events.trigger("post_run_cell", r)
        await asyncio.gather(*rt._tasks)
        return r

    def failing(frame) -> dict:
        return dlg.msgs[dlg.at(frame.header_msgid) + 1]

    async def fix(frame, content: str):
        dlg.msgs[dlg.at(failing(frame)["id"])]["content"] = content
        return await kernel(failing(frame)["id"])

    async def solveit() -> None:
        # 1. Nested failure: fixing the inner notebook re-runs the calling cell, which binds `r`
        c_outer = dlg.add("r = $ml.outer(0)")
        assert isinstance((await kernel(c_outer)).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]
        assert frame.call_name == "ml.inv" and frame.assign_target is None
        assert (await fix(frame, "%return 1 / x if x else 0.25")).success and not rt.frames
        assert ip.user_ns["r"] == 0.5 and "x" not in ip.user_ns
        assert dlg.texts() == ["r = $ml.outer(0)"] and dlg.msgs[0]["output"] == ""

        # 2. The re-run fails in another notebook: it opens under the same calling cell and keeps the focus;
        #    once that is fixed too, what the calling cell prints and returns lands under it
        c_chain = dlg.add("print('start')\n$ml.chain(0)")
        assert isinstance((await kernel(c_chain)).error_in_exec, Runtime.Unfold)
        fa = rt.frames[-1]
        assert fa.call_name == "ml.a"
        assert isinstance((await fix(fa, "%return 1 / x if x else 0.5")).error_in_exec, Runtime.Unfold)
        fb = rt.frames[-1]
        assert [f.call_name for f in rt.frames] == ["ml.b"] and fb.caller_msgid == c_chain
        assert dlg.at(fb.header_msgid) == dlg.at(c_chain) + 1 and fa.header_msgid not in [m["id"] for m in dlg.msgs]
        assert json.loads(failing(fb)["output"])[0]["ename"] == "ZeroDivisionError"
        assert dlg.focused() == f'const id = "{failing(fb)["id"]}", edit = true;'
        assert (await fix(fb, "%return 10 // x if x else 10")).success and not rt.frames
        assert json.loads(dlg.msgs[dlg.at(c_chain)]["output"]) == [
            {"output_type": "stream", "name": "stdout", "text": "start\n"},
            {"output_type": "execute_result", "data": {"text/plain": "10.5"}, "metadata": {}, "execution_count": None},
        ]
        assert dlg.texts() == ["r = $ml.outer(0)", "print('start')\n$ml.chain(0)"]

        # 3. Any other failure of the re-run is shown under the calling cell
        c_wrap = dlg.add("$ml.wrap(0) + nope")
        assert isinstance((await kernel(c_wrap)).error_in_exec, Runtime.Unfold)
        assert (await fix(rt.frames[-1], "%return 1 / x if x else 1.0")).success and not rt.frames
        err = json.loads(dlg.msgs[dlg.at(c_wrap)]["output"])[0]
        assert err["ename"] == "NameError" and "\x1b[0;36min the calling cell, line 1\x1b[0m" in err["traceback"]

        # 4. A Cell 0 with prose still unfolds, to read and edit
        save_nb([sig("`(x)`\n\nHalf of `x`."), py("%return x / 2")], nb / "half.ipynb")
        assert isinstance((await kernel(dlg.add("$!ml.half(1)"))).error_in_exec, Runtime.Unfold)
        assert dlg.msgs[dlg.at(rt.frames[-1].header_msgid) + 1]["content"] == "Half of `x`."
        assert (await kernel(dlg.add("%revert"))).success and not rt.frames

    try:
        rt = litlib.load_ipython_extension(ip, ws, dh=dlg)
        asyncio.run(solveit())

        # 5. Plain IPython: the same re-run binds the caller's variable
        rt = litlib.load_ipython_extension(ip, ws)
        assert isinstance(ip.run_cell("z = $ml.wrapd(0)").error_in_exec, Runtime.Unfold)
        assert ip.run_cell("%return 1 / x if x else 3.0").success and not rt.frames and ip.user_ns["z"] == 2.0

        # 6. A `NameError` for a name hidden outside the open frame says so, once; elsewhere it is IPython's usual one
        ip.run_cell("secret = 42")
        assert isinstance(ip.run_cell("$ml.fresh(n=1)").error_in_exec, Runtime.Unfold)
        capsys.readouterr()
        err = ip.run_cell("secret + n").error_in_exec
        hint = "`secret` is defined outside this `$` frame, which sees only its inputs: pull it in with `%arg secret`, or pass it as an argument (`secret=secret`)"
        assert isinstance(err, NameError) and err.__notes__ == [hint]
        out = capsys.readouterr().out
        assert "Traceback" in out and hint in out
        rt.show_exception(ip, NameError, err, err.__traceback__)
        assert err.__notes__ == [hint]
        assert ip.run_cell("%revert").success
        err = ip.run_cell("never_defined").error_in_exec
        assert isinstance(err, NameError) and not getattr(err, "__notes__", None)
    finally:
        _drop_shell(ws, ("ml",))


def test_linear_freshness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """In SolveIt, `%return` saves only cells that ran with their current code, top to bottom; `--force` skips the check once."""
    import litlib
    from litlib.core.Callback import Callback
    from litlib.core.Runtime import Runtime
    from litlib.nb._render_py import _render_py
    from litlib.nb._strip_flags import _strip_flags
    from litlib.nb.read_nb import read_nb
    from litlib.syntax._parse_directive import _parse_directive
    from litlib.syntax.transform_source import transform_source

    # Flags are parsed once, so the transformer and the exporter agree; `--x` is still an expression
    assert transform_source("%return --force probs\n") == "await __litlib__.emit(probs, _flags=('force',))\n"
    assert transform_source("%return --force\n") == "await __litlib__.emit(None, _flags=('force',))\n"
    assert transform_source("%return --x\n") == "await __litlib__.emit(--x)\n"
    assert _parse_directive("%return --forced", 0).expr == "--forced"
    assert "return probs" in _render_py([{"msg_type": "note", "content": "`(x)`"}, {"msg_type": "code", "content": "%return --force probs"}], "ml.f")[0]
    cells = [{"msg_type": "code", "content": "a = 1\n  %return --force  a + 1"}, {"msg_type": "code", "content": "b = 2"}]
    assert [m["content"] for m in _strip_flags(cells)] == ["a = 1\n  %return a + 1", "b = 2"]

    ip, ws = _real_shell(tmp_path, monkeypatch)
    dlg = _FakeDialog()
    nb_path = ws / "notebooks" / "ml" / "sq.ipynb"

    def run(mid: str):
        dlg.current = mid
        r = ip.run_cell(dlg.msgs[dlg.at(mid)]["content"])
        dlg.current = None
        return r

    def cancelled(r) -> str:
        assert isinstance(r.error_in_exec, Callback.CancelReturn) and rt.frames and not nb_path.exists()
        return capsys.readouterr().out

    try:
        rt = litlib.load_ipython_extension(ip, ws, dh=dlg)
        ip.run_cell("n = 3")
        assert isinstance(run(dlg.add("y = $ml.sq(n)")).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]
        c1 = dlg.msgs[dlg.at(frame.header_msgid) + 1]["id"]
        dlg.msgs[dlg.at(c1)]["content"] = "a = n * n"
        assert run(c1).success
        c2 = dlg.add("b = a + 1", after=c1)
        assert run(c2).success
        capsys.readouterr()

        # 1. Edited but not rerun: cancelled, the cell is selected, nothing is saved
        dlg.msgs[dlg.at(c1)]["content"] = "a = n * n * 10"
        ret = dlg.add("%return b")
        assert "`%return` cancelled: cell 1 hasn't run with its current code." in cancelled(run(ret))
        assert dlg.focused() == f'const id = "{c1}", edit = false;'

        # 2. Rerun out of order: the cell below is now stale
        assert run(c1).success
        assert "cell 2 ran before cell 1" in cancelled(run(ret))
        assert dlg.focused() == f'const id = "{c2}", edit = false;'

        # 3. A skipped cell never blocks; in order, `%return` saves and binds
        dlg.add("print('scratch')", after=c2, skipped=1)
        assert run(c2).success and run(ret).success and not rt.frames and ip.user_ns["y"] == 91
        assert [m["content"] for m in read_nb(nb_path)] == ["`(n)`", "a = n * n * 10", "b = a + 1", "print('scratch')", "%return b"]

        # 4. `--force` returns anyway, once: the flag is not saved, so the next `$!` checks again
        assert isinstance(run(dlg.add("$!ml.sq(n)")).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]
        first = dlg.msgs[dlg.at(frame.header_msgid) + 1]["id"]
        dlg.msgs[dlg.at(first)]["content"] = "a = n"
        assert isinstance(run(dlg.add("%return 0")).error_in_exec, Callback.CancelReturn)
        assert run(dlg.add("%return --force 0")).success and not rt.frames
        assert [m["content"] for m in read_nb(nb_path)][1::3] == ["a = n", "%return 0"]
    finally:
        _drop_shell(ws, ("ml",))


def test_rerun_and_undefined_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """`%return --rerun` resets the frame to its inputs and reruns it; a name nothing defines blocks `%return`, `--force` or not."""
    import json

    import litlib
    from litlib.core.Callback import Callback
    from litlib.core.Runtime import Runtime
    from litlib.nb.read_nb import read_nb
    from litlib.nb.save_nb import save_nb
    from litlib.syntax.transform_source import transform_source

    # Flags go before or after the value; `--rerun` never evaluates the value up front
    assert transform_source("%return b --force\n") == "await __litlib__.emit(b, _flags=('force',))\n"
    assert transform_source("%return --rerun b\n") == transform_source("%return b --rerun\n") == "await __litlib__.emit(None, _flags=('rerun',))\n"
    assert transform_source("%return b - -force\n") == "await __litlib__.emit(b - -force)\n"

    ip, ws = _real_shell(tmp_path, monkeypatch)
    save_nb([{"msg_type": "note", "content": "`(x)`"}, {"msg_type": "code", "content": "%return 1 / x"}], ws / "notebooks" / "ml" / "boom.ipynb")
    dlg = _FakeDialog()

    def run(mid: str):
        dlg.current = mid
        r = ip.run_cell(dlg.msgs[dlg.at(mid)]["content"])
        dlg.current = None
        return r

    def cancelled(r) -> str:
        assert isinstance(r.error_in_exec, Callback.CancelReturn) and rt.frames
        return capsys.readouterr().out

    try:
        rt = litlib.load_ipython_extension(ip, ws, dh=dlg)
        ip.run_cell("xs = [10, 20]")
        assert isinstance(run(dlg.add("r = $ml.dec(xs)")).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]
        c1 = dlg.msgs[dlg.at(frame.header_msgid) + 1]["id"]
        dlg.msgs[dlg.at(c1)]["content"] = "xs = [x - 1 for x in xs]"
        assert run(c1).success and run(c1).success and ip.user_ns["xs"] == [8, 18]  # an input rebound twice
        c2 = dlg.add("ghost = 100", after=c1)
        c3 = dlg.add("total = sum(xs) + ghost", after=c2)
        assert run(c2).success and run(c3).success
        del dlg.msgs[dlg.at(c2)]
        capsys.readouterr()

        # 1. A variable from a deleted cell: the live namespace has it, the exported module never would
        msg = "`%return` cancelled: cell 2 uses `ghost`, which nothing in ml.dec defines (a variable from a deleted cell?)"
        assert msg in cancelled(run(dlg.add("%return total")))
        assert msg in cancelled(run(dlg.add("%return total --force")))
        assert not (ws / "notebooks" / "ml" / "dec.ipynb").exists()

        # 2. `--rerun` starts again from the inputs: no ghost, and the input is rebound once
        dlg.msgs[dlg.at(c3)]["content"] = "total = sum(xs)"
        assert run(dlg.add("%return --rerun total")).success and not rt.frames and ip.user_ns["r"] == 28
        assert [m["content"] for m in read_nb(ws / "notebooks" / "ml" / "dec.ipynb")] == ["`(xs)`", "xs = [x - 1 for x in xs]", "total = sum(xs)", "%return total"]

        # 3. A cell that fails on rerun shows its error and is selected; the frame stays open
        ip.run_cell("n = 3")
        assert isinstance(run(dlg.add("s = $ml.half(n)")).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]
        c1 = dlg.msgs[dlg.at(frame.header_msgid) + 1]["id"]
        dlg.msgs[dlg.at(c1)]["content"] = "k = n / 2"
        assert run(c1).success
        dlg.msgs[dlg.at(c1)]["content"] = "k = n / 0"
        assert "`%return --rerun` cancelled: cell 1 failed — ZeroDivisionError: division by zero" in cancelled(run(dlg.add("%return --rerun k")))
        err = json.loads(dlg.msgs[dlg.at(c1)]["output"])[0]
        assert err["ename"] == "ZeroDivisionError" and "\x1b[0;36min $ml.half at cell 1, line 1\x1b[0m" in err["traceback"]
        assert dlg.focused() == f'const id = "{c1}", edit = false;'

        # 4. A `$` call failing during a rerun fails the rerun with its own error; no frame opens
        dlg.msgs[dlg.at(c1)]["content"] = "k = $ml.boom(0)"
        assert "cell 1 failed — ZeroDivisionError" in cancelled(run(dlg.add("%return --rerun k")))
        assert [f.call_name for f in rt.frames] == ["ml.half"]
        dlg.msgs[dlg.at(c1)]["content"] = "k = $ml.boom(n) * 6"
        assert run(dlg.add("%return k --rerun")).success and not rt.frames and ip.user_ns["s"] == 2.0

        # 5. Plain IPython: `--rerun` works the same; a half-run cell's leftover is caught by the name check
        rt = litlib.load_ipython_extension(ip, ws)
        ip.run_cell("ys = [1, 2]")
        assert isinstance(ip.run_cell("$ml.inc(ys)").error_in_exec, Runtime.Unfold)
        assert ip.run_cell("ys = [y + 1 for y in ys]").success
        assert not ip.run_cell("leftover = 5; 1 / 0").success
        assert ip.run_cell("total = sum(ys) + leftover").success
        capsys.readouterr()
        assert "cell 2 uses `leftover`" in cancelled(ip.run_cell("%return total"))
        assert "cell 2 failed — NameError: name 'leftover' is not defined" in cancelled(ip.run_cell("%return --rerun total"))
        assert ip.run_cell("%revert").success
        assert isinstance(ip.run_cell("$ml.inc(ys)").error_in_exec, Runtime.Unfold)
        assert ip.run_cell("ys = [y + 1 for y in ys]").success and ip.run_cell("ys = ys").success
        assert ip.run_cell("%return --rerun ys").result == [2, 3] and not rt.frames
    finally:
        _drop_shell(ws, ("ml",))


def test_arg_pull(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """`%arg` adds an input from inside a frame: pulled from the calling scope (or a default), saved in the signature, passed by the caller."""
    import json

    import litlib
    from litlib.callbacks.AutoExportCB import AutoExportCB
    from litlib.core.Runtime import Runtime
    from litlib.nb.read_nb import read_nb
    from litlib.nb.save_nb import save_nb

    ip, ws = _real_shell(tmp_path, monkeypatch)
    nb = ws / "notebooks" / "ml"
    dlg = _FakeDialog()

    def run(mid: str):
        dlg.current = mid
        r = ip.run_cell(dlg.msgs[dlg.at(mid)]["content"])
        dlg.current = None
        return r

    try:
        rt = litlib.load_ipython_extension(ip, ws, dh=dlg)
        ip.run_cell("logits = [1.0, 2.0]\nsecret = 3")
        c_call = dlg.add("probs = $ml.scale(logits)")
        assert isinstance(run(c_call).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]

        # 1. `%arg` pulls a value from the calling scope; the bookends follow; running it again changes nothing
        c1 = dlg.msgs[dlg.at(frame.header_msgid) + 1]["id"]
        dlg.msgs[dlg.at(c1)]["content"] = "%arg secret"
        assert run(c1).success and ip.user_ns["secret"] == 3 and frame.sig == "(logits, secret)"
        assert dlg.msgs[dlg.at(frame.header_msgid)]["content"] == "#### ↳ `$ml.scale(logits, secret)`"
        assert dlg.msgs[dlg.at(frame.footer_msgid)]["content"] == "#### ↰ `$ml.scale(logits, secret)`"
        assert run(c1).success and frame.sig == "(logits, secret)"

        # 2. A default is used when the calling scope has no such name; without one, it says what to do
        c2 = dlg.add("%arg temp: float = 2.0", after=c1)
        assert run(c2).success and ip.user_ns["temp"] == 2.0 and frame.sig == "(logits, secret, temp: float=2.0)"
        bad = dlg.add("%arg nope", after=c2)
        err = run(bad).error_in_exec
        assert isinstance(err, NameError) and "`nope` isn't defined where `$ml.scale` was called: give it a default (`%arg nope = ...`)" in str(err)
        del dlg.msgs[dlg.at(bad)]

        # 3. `%return --rerun` reruns the `%arg` cells too; they are not saved, the signature is, and the caller passes `secret`
        c3 = dlg.add("out = [x * secret / temp for x in logits]", after=c2)
        assert run(c3).success
        assert run(dlg.add("%return --rerun out")).success and not rt.frames and ip.user_ns["probs"] == [1.5, 3.0]
        assert [m["content"] for m in read_nb(nb / "scale.ipynb")] == ["`(logits, secret, temp: float=2.0)`", "out = [x * secret / temp for x in logits]", "%return out"]
        assert dlg.msgs[dlg.at(c_call)]["content"] == "probs = $ml.scale(logits, secret=secret)"
        assert run(c_call).success and ip.user_ns["probs"] == [1.5, 3.0]

        # 4. An existing notebook with a default: the new input is keyword-only, and other callers are warned
        save_nb([{"msg_type": "note", "content": "`(xs, k=2)`"}, {"msg_type": "code", "content": "%return [x * k for x in xs]"}], nb / "mul.ipynb")
        ip.run_cell("xs = [1, 2]")
        c_edit = dlg.add("$!ml.mul(xs)")
        assert isinstance(run(c_edit).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]
        assert run(dlg.add("%arg secret", after=frame.header_msgid)).success and frame.sig == "(xs, k=2, *, secret)"
        ret = dlg.msgs[dlg.at(frame.footer_msgid) - 1]["id"]
        dlg.msgs[dlg.at(ret)]["content"] = "%return [x * k * secret for x in xs]"
        capsys.readouterr()
        assert run(ret).success and not rt.frames
        assert "litlib: other calls to $ml.mul must now pass `secret`" in capsys.readouterr().out
        assert dlg.msgs[dlg.at(c_edit)]["content"] == "$!ml.mul(xs, secret=secret)"
        assert json.loads(dlg.msgs[dlg.at(c_edit)]["output"])[0]["data"]["text/plain"] == "[6, 12]"
        assert read_nb(nb / "mul.ipynb")[0]["content"] == "`(xs, k=2, *, secret)`"

        # 4b. Only refining an input it already had still strips the `%arg` line and updates Cell 0
        assert isinstance(run(c_edit).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]
        assert run(dlg.add("%arg xs: list[int]", after=frame.header_msgid)).success and frame.sig == "(xs: list[int], k=2, *, secret)"
        assert run(dlg.msgs[dlg.at(frame.footer_msgid) - 1]["id"]).success and not rt.frames
        assert [m["content"] for m in read_nb(nb / "mul.ipynb")] == ["`(xs: list[int], k=2, *, secret)`", "%return [x * k * secret for x in xs]"]

        # 5. Plain IPython: the calling cell can't be edited, so the new call is printed
        rt = litlib.load_ipython_extension(ip, ws)
        ip.run_cell("ys = [1]\nbias = 5")
        assert isinstance(ip.run_cell("$ml.shift(ys)").error_in_exec, Runtime.Unfold)
        assert ip.run_cell("%arg bias").success
        capsys.readouterr()
        assert ip.run_cell("%return [y + bias for y in ys]").result == [6]
        assert "litlib: $ml.shift now takes `bias`; call it as `$ml.shift(..., bias=bias)`" in capsys.readouterr().out
        assert [m["content"] for m in read_nb(nb / "shift.ipynb")] == ["`(ys, bias)`", "%return [y + bias for y in ys]"]

        # 6. Without `ArgPullCB`, `%arg` says what it needs
        litlib.load_ipython_extension(ip, ws, cbs=[AutoExportCB()])
        assert isinstance(ip.run_cell("$ml.other(ys)").error_in_exec, Runtime.Unfold)
        err = ip.run_cell("%arg bias").error_in_exec
        assert isinstance(err, RuntimeError) and "`%arg` needs a callback that handles it" in str(err)
        assert ip.run_cell("%revert").success
    finally:
        _drop_shell(ws, ("ml",))


def test_hitl_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """In SolveIt only a person opens, returns, reverts or adds inputs to a frame; code run by the AI's `exec` is refused."""
    import litlib
    from litlib.callbacks.AutoExportCB import AutoExportCB
    from litlib.core.Callback import Callback
    from litlib.core.Runtime import Runtime
    from litlib.nb.save_nb import save_nb

    ip, ws = _real_shell(tmp_path, monkeypatch)
    save_nb([{"msg_type": "note", "content": "`(x)`"}, {"msg_type": "code", "content": "%return 1 / x"}], ws / "notebooks" / "ml" / "inv.ipynb")
    dlg = _FakeDialog()

    def run(mid: str):
        dlg.current = mid
        r = ip.run_cell(dlg.msgs[dlg.at(mid)]["content"])
        dlg.current = None
        return r

    def ai(code: str):
        # Stands in for SolveIt's AI `exec` tool, which fires no `pre_run_cell` / `post_run_cell`. The real one skips the input
        # transformer too, so there the AI has to write the `__litlib__.call(...)` / `await __litlib__.emit(...)` form itself
        return ip.run_cell(code, silent=True)

    try:
        rt = litlib.load_ipython_extension(ip, ws, dh=dlg)
        ip.run_cell("n = 0")
        capsys.readouterr()

        # 1. The AI can't open a frame: nothing in the dialog or the namespace changes
        assert isinstance(ai("$ml.new(n=1)").error_in_exec, Callback.CancelEnter) and not rt.frames and not dlg.msgs
        assert "`$ml.new` would open a frame, which only a person does: add it as a code cell and ask the person to run it" in capsys.readouterr().out
        assert ip.user_ns["n"] == 0

        # 2. A failing `$` call doesn't unfold for the AI, and the refusal names the original error
        assert isinstance(ai("$ml.inv(0)").error_in_exec, Callback.CancelEnter) and not rt.frames
        assert "`$ml.inv` failed (ZeroDivisionError: division by zero); only a person opens it to debug" in capsys.readouterr().out

        # 3. Calling a notebook that exists is just running code
        assert ai("v = $ml.inv(4)").success and ip.user_ns["v"] == 0.25

        # 4. With a person's frame open, the AI can't `%return` (nor rerun it), `%revert` or `%arg`
        c_call = dlg.add("w = $ml.twice(n)")
        assert isinstance(run(c_call).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]
        c1 = dlg.msgs[dlg.at(frame.header_msgid) + 1]["id"]
        dlg.msgs[dlg.at(c1)]["content"] = "m = n * 2"
        assert run(c1).success
        ip.user_ns["m"] = "untouched"
        for code, what in [("%return m", "`%return`"), ("%return --rerun m", "`%return`"), ("%revert", "`%revert`"), ("%arg extra = 1", "`%arg`")]:
            assert isinstance(ai(code).error_in_exec, Callback.CancelReturn), code
            assert f"{what} is for the person working in the frame" in capsys.readouterr().out
        assert rt.frames == [frame] and frame.sig == "(n)" and ip.user_ns["m"] == "untouched"
        assert not (ws / "notebooks" / "ml" / "twice.ipynb").exists()

        # 5. A non-silent run while SolveIt is running a prompt is refused too: the second signal on its own
        dlg.current = dlg.add("please finish it", msg_type="prompt")
        assert isinstance(ip.run_cell("%return m").error_in_exec, Callback.CancelReturn) and rt.frames
        dlg.current = None

        # 6. The person returns as usual
        assert run(c1).success and run(dlg.add("%return m")).success and not rt.frames and ip.user_ns["w"] == 0

        # 7. Without the gate, the AI's runs are not checked
        litlib.load_ipython_extension(ip, ws, dh=dlg, cbs=[AutoExportCB()])
        ip.run_cell("pass")
        assert isinstance(ai("$ml.other(n=1)").error_in_exec, Runtime.Unfold)
        assert ip.run_cell("%revert").success
    finally:
        _drop_shell(ws, ("ml",))


def test_scan_lines() -> None:
    """A `%return` or `%arg` line inside a string or a `%%` cell is text: it is exported, saved and checked as written."""
    from litlib.callbacks.LinearFreshnessCB import LinearFreshnessCB
    from litlib.nb._render_py import _render_py
    from litlib.nb._strip_flags import _strip_flags
    from litlib.syntax._scan_lines import _scan_lines

    doc = 'doc = """\n%return --force 5\n%arg x\n"""'
    assert _scan_lines(doc) == [(line, None) for line in doc.splitlines()]
    assert [d and d.kind for _, d in _scan_lines("x = 1  # it's\n!echo it's\n%arg y\n  %return x\n")] == [None, "shell", "arg", "return"]
    assert _scan_lines("%%bash\n%return 5") == [("%%bash", None), ("%return 5", None)] and _scan_lines("") == []

    cell = {"msg_type": "code", "content": doc}
    assert _strip_flags([cell]) == [cell] and not LinearFreshnessCB._returns(doc)
    py_src, _ = _render_py([{"msg_type": "note", "content": "`() -> str`"}, cell, {"msg_type": "code", "content": "%return doc"}], "ml.f")
    ns: dict = {}
    exec(py_src, ns)
    assert "%return --force 5\n" in ns["f"]() and "%arg x\n" in ns["f"]()


def test_stubs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`%return --stub` saves a placeholder that runs like any notebook, and `stubs()` lists it until a plain `%return` replaces it."""
    import litlib
    from litlib.core.Callback import Callback
    from litlib.core.Runtime import Runtime
    from litlib.nb._strip_flags import _strip_flags
    from litlib.nb.read_nb import read_nb
    from litlib.nb.save_nb import save_nb
    from litlib.syntax.transform_source import transform_source

    # 1. The flag goes before or after the value, next to the others, and needs a value; only the one-time flags come off on save
    assert transform_source("%return --stub x") == transform_source("%return x --stub") == "await __litlib__.emit(x, _flags=('stub',))"
    assert transform_source("%return --stub None") == "await __litlib__.emit(None, _flags=('stub',))"
    for line in ("%return --stub", "%return --force --stub", "%return --stub --rerun"):
        with pytest.raises(SyntaxError, match="`%return --stub` needs a placeholder value"):
            exec(transform_source(line))
    for line in ("%return --stub --force x", "%return --rerun --stub x", "%return --force x --stub", "%return x --stub --rerun", "%return x --rerun --stub --force"):
        assert _strip_flags([{"content": line}]) == [{"content": "%return --stub x"}], line
    kept = [{"content": "%return x --stub"}]
    assert _strip_flags(kept) == kept

    ip, ws = _real_shell(tmp_path, monkeypatch)
    nb = ws / "notebooks" / "ml"
    dlg = _FakeDialog()

    def run(mid: str):
        dlg.current = mid
        r = ip.run_cell(dlg.msgs[dlg.at(mid)]["content"])
        dlg.current = None
        return r

    def type_in(frame, *cells: str) -> None:
        mid = dlg.msgs[dlg.at(frame.header_msgid) + 1]["id"]
        dlg.msgs[dlg.at(mid)]["content"] = cells[0]
        assert run(mid).success
        for text in cells[1:]:
            mid = dlg.add(text, after=mid)
            assert run(mid).success

    try:
        rt = litlib.load_ipython_extension(ip, ws, dh=dlg)
        assert litlib.stubs(ws) == []

        # 2. A pipeline sketched top-down: both helpers are placeholders, and the whole thing runs
        ip.run_cell("xs = [2.0, 4.0]")
        c_run = dlg.add("out = $ml.pipeline(xs)")
        assert isinstance(run(c_run).error_in_exec, Runtime.Unfold)
        c_scale = dlg.msgs[dlg.at(rt.frames[-1].header_msgid) + 1]["id"]
        dlg.msgs[dlg.at(c_scale)]["content"] = "ys = $ml._scale(xs)"
        assert isinstance(run(c_scale).error_in_exec, Runtime.Unfold)
        type_in(rt.frames[-1], "%return --stub [0.5] * len(xs)")
        assert ip.user_ns["ys"] == [0.5, 0.5]
        assert run(c_scale).success
        c_total = dlg.add("t = $ml.total(ys)", after=c_scale)
        assert isinstance(run(c_total).error_in_exec, Runtime.Unfold)
        type_in(rt.frames[-1], "n = len(ys)", "%return --rerun --stub n * 10")
        assert ip.user_ns["t"] == 20 and run(c_total).success
        assert run(dlg.add("%return t", after=c_total)).success and not rt.frames and ip.user_ns["out"] == 20
        assert litlib.stubs(ws) == ["ml._scale", "ml.total"]

        # 3. The mark is in the saved line; the exported module is plain Python, and takes real arguments
        assert [m["content"] for m in read_nb(nb / "total.ipynb")] == ["`(ys)`", "n = len(ys)", "%return --stub n * 10"]
        py_src = (ws / "src" / "ml" / "total.py").read_text(encoding="utf-8")
        assert "return n * 10" in py_src and "stub" not in py_src
        ip.run_cell("r = $ml.pipeline([1, 2, 3])")
        assert ip.user_ns["r"] == 30

        # 4. Finish one: `$!` shows the placeholder line, a plain `%return` takes it off the list, and the pipeline uses the real code
        ip.run_cell("ys = [1.0, 2.0]")
        assert isinstance(run(dlg.add("$!ml.total(ys)")).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]
        ret = dlg.msgs[dlg.at(frame.footer_msgid) - 1]["id"]
        assert dlg.msgs[dlg.at(ret)]["content"] == "%return --stub n * 10"
        dlg.msgs[dlg.at(ret)]["content"] = "%return --rerun sum(ys) / n"
        assert run(ret).success and not rt.frames
        assert litlib.stubs(ws) == ["ml._scale"]
        ip.run_cell("r = $ml.pipeline([1, 2, 3])")
        assert ip.user_ns["r"] == 0.5

        # 5. A stub still has to be in order, and one without a value leaves the frame open
        assert isinstance(run(dlg.add("z = $ml.late(xs)")).error_in_exec, Runtime.Unfold)
        frame = rt.frames[-1]
        c1 = dlg.msgs[dlg.at(frame.header_msgid) + 1]["id"]
        dlg.msgs[dlg.at(c1)]["content"] = "k = 1"
        ret = dlg.add("%return --stub", after=c1)
        assert isinstance(run(ret).error_in_exec, SyntaxError) and rt.frames == [frame]
        dlg.msgs[dlg.at(ret)]["content"] = "%return --stub 1"
        assert isinstance(run(ret).error_in_exec, Callback.CancelReturn) and rt.frames == [frame]
        dlg.msgs[dlg.at(ret)]["content"] = "%return --stub --force 1"
        assert run(ret).success and not rt.frames and litlib.stubs(ws) == ["ml._scale", "ml.late"]

        # 6. Only the last `%return` that is really exported counts; text in strings, comments, notes and checkpoints doesn't
        def put(name: str, *cells: dict | str) -> None:
            save_nb([{"msg_type": "code", "content": c} if isinstance(c, str) else c for c in cells], nb.joinpath(*name.split("/")))

        put("a_string.ipynb", 'demo = """\n%return --stub 1\n"""', "%return demo")
        put("a_tail_string.ipynb", "%return 1", 'demo = """\n%return --stub 1\n"""')
        put("a_comment.ipynb", "# %return --stub 1\n%return 1")
        put("a_note.ipynb", {"msg_type": "note", "content": "%return --stub 1"}, "%return 1")
        put("a_skipped.ipynb", "%return 1", {"msg_type": "code", "content": "%return --stub 1", "skipped": 1})
        put("a_replaced.ipynb", "%return --stub 1", "%return 2")
        put(".ipynb_checkpoints/late-checkpoint.ipynb", "%return --stub 1")
        put("deep/er/fn.ipynb", "x = 1\n%return x --stub")
        assert litlib.stubs(ws) == ["ml._scale", "ml.deep.er.fn", "ml.late"]

        # 7. Without a root: the running litlib's workspace, wherever the current directory is
        listed = ["ml._scale", "ml.deep.er.fn", "ml.late"]
        other = tmp_path / "other"
        (other / "notebooks").mkdir(parents=True)
        monkeypatch.chdir(other)
        assert litlib.stubs() == listed and litlib.stubs(other) == []
        with litlib.mock("ml._scale", lambda xs: [7, 7]):
            ip.run_cell("r = $ml.pipeline([1])")
        assert ip.user_ns["r"] == 7

        # ... and when none is running, the nearest `notebooks/` above the current directory, which is all `load_ipython_extension` looks at
        assert litlib.load_ipython_extension(ip, dh=dlg).root == other.resolve() and litlib.stubs() == []
        del ip.user_ns["__litlib__"]
        monkeypatch.chdir(nb / "deep")
        assert litlib.stubs() == listed
        assert litlib.load_ipython_extension(ip, dh=dlg).root == ws.resolve()
    finally:
        _drop_shell(ws, ("ml",))


def test_export_matches_live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The exported module computes what the live cells did: clashing names are aliased, and text in strings keeps its indentation."""
    import litlib
    from litlib.core._load_symbol import _load_symbol
    from litlib.core.resolve_path import resolve_path
    from litlib.nb._local_names import _local_names
    from litlib.nb._locate_line import _locate_line
    from litlib.nb._render_py import _render_py
    from litlib.nb.save_nb import save_nb
    from litlib.syntax._scan_trivia import _scan_trivia

    # 1. The usual name unless something else uses it: a parameter, an assignment in any scope, an import, a definition, a builtin it calls
    def name(body: str, sig: str = "(x)", call_name: str = "app.run") -> str:
        return _local_names(body, sig, call_name)["ml.total"]

    assert name("y = $ml.total(x)\ntotals = y.total") == "total"
    assert name("return $ml.total(total)", "(total=1)") == name("return [total for total in $ml.total(x)]") == "_total"
    for use in ("total = $ml.total(x)", "from math import fsum as total", "def total(): pass", "for total in x: pass", "def f():\n    total = 1", "try: pass\nexcept E as total: pass"):
        assert name(f"{use}\n$ml.total(x)") == "_total", use
    assert name("$ml.total(x)", call_name="app.total") == "_total"
    assert name("total = _total = $ml.total(x)") == "_ml_total" and name("total = _total = _ml_total = $ml.total(x)") == "_2_total"
    assert _local_names("$ml.sum(x) + sum(x)", "(x)", "app.run") == {"ml.sum": "_sum"} and _local_names("$ml.sum(x)", "(x)", "app.run") == {"ml.sum": "sum"}
    assert _local_names("$a.parse(x) + $b.parse(x) + $a.parse(x)", "(x)", "app.run") == {"a.parse": "parse", "b.parse": "_b_parse"}
    assert _local_names("_scale = $ml._scale(x)", "(x)", "app.run") == {"ml._scale": "_ml__scale"}

    # 2. An escaped quote doesn't close a string
    for text in ('"""a\\""" b"""', "\'\'\'it\'s\'\'\'", '""', '"a\\"b"', "\'x\\\\\'"):
        assert _scan_trivia(text + " + 1", 0) == (text, len(text)), text
    assert _scan_trivia("'open\nnext", 0) == ("'open", 5) and _scan_trivia('"""open\\', 0) == ('"""open\\', 8)

    # 3. A real workspace: every result is what the cells give live
    ip, ws = _real_shell(tmp_path, monkeypatch)

    def put(call_name: str, sig: str, *cells: str) -> None:
        save_nb([{"msg_type": "note", "content": f"`{sig}`\n\nDoc\nstring."}, *({"msg_type": "code", "content": c} for c in cells)], ws / "notebooks" / Path(*call_name.split(".")).with_suffix(".ipynb"))

    def call(call_name: str, *args: object) -> object:
        return _load_symbol(resolve_path(call_name, ws), ws)(*args)

    try:
        litlib.load_ipython_extension(ip, ws)
        put("ml.total", "(ys)", "r = 0\nfor y in ys:\n    r += y", "%return r")
        put("ml.sum", "(ys)", "%return 'ours'")
        put("a.parse", "(x)", "%return f'a:{x}'")
        put("b.parse", "(x)", "%return f'b:{x}'")
        put("app.run", "(ys)", "total = $ml.total(ys)", "%return total * 2")
        put("app.total", "(ys)", "%return $ml.total(ys) + 1")
        put("app.both", "(x)", "%return [$a.parse(x), $b.parse(x), $ml.sum([x]), sum([x])]")
        put("app.fact", "(n)", "fact = $app.fact(n - 1) if n > 1 else 1", "%return n * fact")
        assert call("app.run", [1, 2]) == 6 and call("app.total", [1, 2]) == 4
        assert call("app.both", 3) == ["a:3", "b:3", "ours", 3] and call("app.fact", 5) == 120

        # Returning a variable named like the notebook is a function body; only a `class` or `def` defines the name
        put("app.mean", "(ys)", "mean = $ml.total(ys) / len(ys)", "%return mean")
        put("app.power", "(x, n)", "power = x * $app.power(x, n - 1) if n else 1", "%return power")
        put("app.config", "()", "config = {'k': 1}", "%return config")
        put("app.make", "(x)", "def make(x):\n    return [x]", "%return make")
        assert call("app.mean", [1, 3]) == 2 and call("app.power", 2, 5) == 32 and call("app.config") == {"k": 1} and call("app.make", 1) == [1]
        assert "def mean(ys):" in (ws / "src" / "app" / "mean.py").read_text(encoding="utf-8")
        with pytest.raises(ValueError, match="no backticked signature"):
            _render_py([{"msg_type": "code", "content": "total = 1\n%return total"}], "ml.total")
        src = (ws / "src" / "app" / "run.py").read_text(encoding="utf-8")
        assert "from ml.total import total as _total  # noqa: E402\n" in src and "    total = _total(ys)\n" in src

        # A reload reaches the alias too
        put("ml.total", "(ys)", "%return 100")
        from litlib.core._refresh_modules import _refresh_modules
        from litlib.nb.export_nb import export_nb
        _refresh_modules(export_nb("ml.total", ws), ws / "src", ip.user_ns)
        assert call("app.run", [1, 2]) == 200

        # Strings keep their text in every form, and the code after them its indentation
        cells = ['s = """a\n  b\n\nc"""\nif s:\n    t = f\'\'\'{s}\n!\'\'\'', 'u = r"""\\d\n\\"""\nstill"""  # it\'s\nv = "x\\\ny"']
        put("app.text", "()", *cells, "%return [s, t, u, v]")
        live: dict = {}
        exec("\n".join(cells), live)
        assert call("app.text") == [live[k] for k in "stuv"] and "a\n  b\n\nc" == live["s"]
        assert call("app.text").__len__() == 4 and "    Doc\n    string.\n" in (ws / "src" / "app" / "text.py").read_text(encoding="utf-8")

        # A crash on an aliased call still leads back to its cell
        msgs = [{"msg_type": "note", "content": "`(ys)`"}, {"msg_type": "code", "content": "n = 1\ntotal = $ml.total(ys)"}, {"msg_type": "code", "content": "%return total"}]
        assert "    total = _total(ys)" in _render_py(msgs, "app.run")[0] and _locate_line(msgs, "total = _total(ys)") == (1, 2)
        assert _locate_line(msgs, "return total") == (2, 1)
    finally:
        _drop_shell(ws, ("ml", "app", "a", "b"))


def test_mock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`mock` replaces a notebook's function everywhere for one block, checks calls against the real signature, and always puts it back."""
    import os
    import subprocess
    import sys
    import types

    import litlib
    from litlib.core.Runtime import Runtime
    from litlib.nb.export_nb import export_nb
    from litlib.nb.save_nb import save_nb

    ip, ws = _real_shell(tmp_path, monkeypatch)
    monkeypatch.chdir(ws)
    monkeypatch.setitem(sys.modules, "__main__", types.ModuleType("__main__"))  # so the shell's namespace is in no loaded module

    def put(call_name: str, sig: str, *cells: str) -> None:
        save_nb([{"msg_type": "note", "content": f"`{sig}`"}, *({"msg_type": "code", "content": c} for c in cells)], ws / "notebooks" / Path(*call_name.split(".")).with_suffix(".ipynb"))

    def run(source: str) -> object:
        r = ip.run_cell(source)
        assert r.success, r.error_in_exec or r.error_before_exec
        return r.result

    def fails(source: str, kind: type, text: str) -> None:
        err = ip.run_cell(source).error_in_exec
        assert isinstance(err, kind) and text in str(err), err

    try:
        rt = litlib.load_ipython_extension(ip, ws)
        put("ml.total", "(ys, k=1)", "%return sum(ys) * k")
        put("ml._half", "(x)", "%return x / 2")
        put("ml._lonely", "(x)", "%return x")
        put("ml.Box", "() -> type[Box]", "class Box:\n    pass", "%return Box")
        put("app.run", "(ys)", "total = $ml.total(ys)", "%return total + $ml._half(4)")
        put("app.late", "(ys)", "%return $ml.total(ys, 2)")
        for name in ("app.run", "app.late", "ml.Box"):
            export_nb(name, ws)
        run("import litlib\nfrom ml import total\nys = [1, 2]")
        assert run("$app.run(ys)") == 5

        # 1. Every way to reach it: exported code (through an alias), a direct `$` call, a name in the namespace, a module first imported in the block
        run('with litlib.mock("ml.total", lambda ys, k=1: 100 * k):\n    seen = [$app.run(ys), $ml.total(ys), total(ys), $app.late(ys)]')
        assert ip.user_ns["seen"] == [102, 100, 100, 200]
        after = "[$app.run(ys), $ml.total(ys), total(ys), $app.late(ys)]"
        assert run(after) == [5, 3, 3, 6]

        # 2. Any callable will do, and is itself left alone; blocks nest; a private helper in `src/` works; an error still restores
        run('with litlib.mock("ml.total", max), litlib.mock("ml._half", lambda x: 0):\n    a = $app.run(ys)\n    with litlib.mock("ml.total", lambda ys: -1):\n        b = $app.run(ys)\n    c = $app.run(ys)')
        assert [ip.user_ns[k] for k in "abc"] == [2, -1, 2] and run("max(ys)") == 2 and run(after) == [5, 3, 3, 6]
        fails('with litlib.mock("ml.total", lambda ys: 100):\n    raise KeyError("inside")', KeyError, "inside")
        assert run(after) == [5, 3, 3, 6]

        # 3. The real signature decides which calls are allowed; defaults the caller leaves out are not passed on
        fails('with litlib.mock("ml.total", lambda *args, **kwargs: 100):\n    total(ys, size=3)', TypeError, "unexpected keyword argument 'size'")
        assert run('with litlib.mock("ml.total", lambda *args, **kwargs: (args, kwargs)):\n    got = total(ys)') is None and ip.user_ns["got"] == (([1, 2],), {})

        # 4. What can't be mocked says why
        fails('with litlib.mock("ml.total", 100): pass', TypeError, "such as `lambda *args: 100`")
        fails('with litlib.mock("ml.nope", lambda: 1): pass', FileNotFoundError, "can't mock ml.nope: there is no such notebook")
        fails('with litlib.mock("ml._lonely", lambda x: 1): pass', ValueError, "can't mock ml._lonely: it is private and not exported")
        fails('with litlib.mock("ml.Box", lambda: 1): pass', TypeError, "can't mock ml.Box: it is a class")

        # 5. A frame opened inside the block: the namespace it set aside, and its inputs, get the real function back too
        assert isinstance(ip.run_cell('with litlib.mock("ml.total", lambda ys: 100):\n    z = $app.fresh(ys, total)').error_in_exec, Runtime.Unfold)
        assert run("total(ys)") == 3 and rt.frames[-1].inputs["total"](ip.user_ns["ys"]) == 3
        run("%return len(ys)")
        assert not rt.frames and run(after) == [5, 3, 3, 6]

        # 6. The same holds for a reload: `%return` from a nested frame reaches the outermost namespace
        assert isinstance(ip.run_cell("q = $app.outer(ys)").error_in_exec, Runtime.Unfold)
        assert isinstance(ip.run_cell("$!ml.total(ys)").error_in_exec, Runtime.Unfold)
        run("%return sum(ys) * k + 1000")
        run("%return 0")
        assert not rt.frames and run("total(ys)") == 1003

        # 7. No IPython: a plain script, with `mock` as a decorator
        script = """
import sys
import litlib
from app import run
from ml import total

@litlib.mock("ml.total", lambda ys: 100)
def check():
    return run([1, 2]), total([1, 2])

assert check() == check() == (102, 100) and total([1, 2]) == 1003 and "IPython" not in sys.modules
"""
        paths = os.pathsep.join([str(Path(litlib.__file__).parents[1]), str(ws / "src")])
        done = subprocess.run([sys.executable, "-c", script], cwd=ws, env={**os.environ, "PYTHONPATH": paths}, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
    finally:
        _drop_shell(ws, ("ml", "app"))


def test_type_mismatch() -> None:
    """A value is refused only when it surely doesn't fit, and the reason says where."""
    import fractions
    import numbers
    import typing

    from litlib.core._sig_hints import _sig_hints
    from litlib.core._type_mismatch import _type_mismatch

    class Int64:
        """Stands in for NumPy's integers, which register themselves the same way."""

    numbers.Integral.register(Int64)
    Shape = typing.TypedDict("Shape", {"x": int})

    def why(value: object, hint: str) -> str | None:
        hints = _sig_hints(f"(x: {hint})", [{"Shape": Shape, "T": typing.TypeVar("T"), "Id": typing.NewType("Id", int)}])
        return _type_mismatch(value, hints["x"][1], "x") if "x" in hints else None

    fits = [
        (1, "int"), (1, "float"), (1.5, "float"), (1, "complex"), (True, "bool"), (True, "int | bool"), (Int64(), "int"), (Int64(), "float"), (fractions.Fraction(1, 2), "float"),
        (None, "None"), (None, "int | None"), (None, "Optional[int]"), ("a", "Literal['a', 'b']"), (3, "Annotated[int, 'meters']"),
        ([1, 2.5], "list[float]"), ([], "list[int]"), ((1, "a"), "tuple[int, str]"), ((1, 2, 3), "tuple[int, ...]"), ((), "tuple[()]"), ({1}, "set[int]"), ({"a": [1]}, "dict[str, list[int]]"),
        ([1], "Sequence[int]"), ("abc", "Sequence[str]"), ({"a": 1}, "Mapping[str, int]"), (len, "Callable[[str], int]"), (int, "type[int]"), ([0] * 100 + ["late"], "list[int]"),
        ("x", "Any"), ("x", "T"), ("x", "Id"), ("x", "Shape"), ("x", "Missing"), (["x"], "list['Later']"), (1, "object"), (iter("ab"), "Iterator[int]"),
    ]
    for value, hint in fits:
        assert why(value, hint) is None, (value, hint)
    for value, hint, text in [
        ("a", "int", "`x` is of type str"), (1.5, "int", "`x` is of type float"), (True, "int", "`x` is of type bool"), (False, "float", "`x` is of type bool"), ([1, True], "list[int]", "`x[1]` is of type bool"),
        (1, "bool", "`x` is of type int"), (None, "int", "`x` is None"), ("a", "int | None", "`x` is of type str"), ([1, "a"], "list[int] | None", "`x[1]` is of type str"),
        ("c", "Literal['a', 'b']", "`x` is 'c'"), (True, "Literal[1]", "`x` is True"), ("a", "Annotated[int, 'meters']", "`x` is of type str"),
        ((1,), "tuple[int, str]", "`x` has length 1, not 2"), ((1, 2), "tuple[int, str]", "`x[1]` is of type int"), ((1, "a"), "tuple[int, ...]", "`x[1]` is of type str"), ({"a"}, "set[int]", "`an item of x` is of type str"),
        ({"a": [1, None]}, "dict[str, list[int]]", "`x['a'][1]` is None"), ({1: 1}, "dict[str, int]", "`a key of x` is of type int"), ([1], "Sequence[str]", "`x[0]` is of type int"), ((1, 2), "list[int]", "`x` is of type tuple"),
    ]:
        assert why(value, hint) == text, (value, hint)

    hints = _sig_hints("(a, b: int = None, *rest: int, k: 'Path' = 1, **kw: str) -> list[Path]", [{"Path": str}, {"Path": Path}])
    assert {k: text for k, (text, _) in hints.items()} == {"b": "int", "k": "Path", "rest": "int", "kw": "str", "return": "list[Path]"}
    assert hints["k"][1] is Path and hints["rest"][1] == tuple[int, ...] and hints["kw"][1] == dict[str, str] and _type_mismatch(None, hints["b"][1], "b") is None
    assert _sig_hints(None, []) == _sig_hints("(x: int", []) == _sig_hints("(x)", []) == {}


def test_type_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """`litlib.use(TypeCheckCB)` refuses `$` calls and `%return` values that contradict Cell 0; without it nothing is checked."""
    import litlib
    from litlib.callbacks.TypeCheckCB import TypeCheckCB
    from litlib.core.Callback import Callback
    from litlib.core.Runtime import Runtime
    from litlib.nb.read_nb import read_nb
    from litlib.nb.save_nb import save_nb

    ip, ws = _real_shell(tmp_path, monkeypatch)

    def put(name: str, sig: str, *cells: str) -> None:
        save_nb([{"msg_type": "note", "content": f"`{sig}`"}, *({"msg_type": "code", "content": c} for c in cells)], ws / "notebooks" / "ml" / f"{name}.ipynb")

    def run(source: str) -> object:
        r = ip.run_cell(source)
        assert r.success, r.error_in_exec or r.error_before_exec
        return r.result

    def opens(source: str) -> None:
        assert isinstance(ip.run_cell(source).error_in_exec, Runtime.Unfold) and len(rt.frames) == 1, source

    def refused(source: str, text: str) -> None:
        err = ip.run_cell(source).error_in_exec
        assert type(err) is TypeError and text in str(err) and not rt.frames, err

    def cancelled(source: str, text: str) -> None:
        capsys.readouterr()
        assert isinstance(ip.run_cell(source).error_in_exec, Callback.CancelReturn) and rt.frames
        out = capsys.readouterr().out
        assert f"`%return` cancelled: ml.{text}." in out, out

    try:
        with pytest.raises(RuntimeError, match="litlib isn't running here"):
            litlib.use(TypeCheckCB)
        rt = litlib.load_ipython_extension(ip, ws)
        put("mean", "(xs: list[float], path: Path | None = None, n: int = None) -> float", "from pathlib import Path", "%return sum(xs) / len(xs)")
        put("_half", "(x: float) -> float", "%return x / 2")
        put("many", "(*xs: int, **kw: int) -> int", "%return len(xs)")
        put("broken", "(x: int) -> int", "import litlib_no_such_module", "%return x")
        put("crash", "(xs: list[int]) -> int", "xs = 'abc'", "y = 1 / 0", "%return y")
        put("Box", "(x: int) -> type[Box]", "class Box:\n    def __init__(self, x):\n        self.x = x", "%return Box")

        # 1. Off by default: a wrong argument fails inside the notebook, and opens it
        opens("$ml.mean(['a'])")
        run("%revert")

        # 2. On: the call is refused before it runs, with the signature as written; only arguments that were passed are checked
        run("import litlib\nfrom litlib.callbacks import TypeCheckCB\nlitlib.use(TypeCheckCB)")
        refused("$ml.mean(['a'])", "`$ml.mean` takes `xs: list[float]`, but `xs[0]` is of type str")
        refused("$ml.mean([1], path='here')", "`$ml.mean` takes `path: Path | None`, but `path` is of type str")
        refused("$ml.mean([1], n=True)", "`$ml.mean` takes `n: int`, but `n` is of type bool")
        refused("$ml._half('a')", "`$ml._half` takes `x: float`")
        refused("$ml.many(1, 'a')", "`$ml.many` takes `xs: int`, but `xs[1]` is of type str")
        refused("$ml.many(k='a')", "`$ml.many` takes `kw: int`, but `kw['k']` is of type str")
        refused("with litlib.mock('ml.mean', lambda xs: 0):\n    $ml.mean(['a'])", "`$ml.mean` takes `xs: list[float]`")
        assert run("$ml.mean([1, 2])") == 1.5 and run("$ml._half(3)") == 1.5 and run("$ml.many(1, 2, k=3)") == 2 and run("$ml.Box('any').x") == "any"

        # 3. What fails before types matter is reported as usual
        refused("$ml.mean()", "missing 1 required positional argument: 'xs'")
        opens("$ml.broken(1)")
        run("%revert")
        opens("$ml.mean([])")
        run("%revert")

        # 4. `$!` opens the notebook anyway, so its signature can be widened; until then `%return` won't save the contradiction
        opens("$!ml._half('ab')")
        cancelled("%return 1.0", "_half takes `x: float`, but `x` is of type str")
        run("%arg x: float | str")
        assert run("%return 1.0") == 1.0 and not rt.frames
        assert read_nb(ws / "notebooks" / "ml" / "_half.ipynb")[0]["content"] == "`(x: float | str) -> float`" and run("$ml._half('ab')") == 1.0

        # 5. The value has to fit too, as a placeholder and after `--rerun`; `--force` saves it anyway
        opens("$!ml.mean([1, 2])")
        for source in ("%return 'high'", "%return --stub 'high'", "%return --rerun 'high'"):
            cancelled(source, "mean says it returns `float`, but `result` is of type str")
        cancelled("%return", "mean says it returns `float`, but `result` is None")
        assert run("%return --rerun sum(xs)") == 3 and not rt.frames
        opens("$!ml.mean([1, 2])")
        assert run("%return --force 'high'") == "high" and not rt.frames

        # 6. A frame opened on a failure holds the variables at the crash, so only its value is checked
        opens("$ml.crash([1])")
        assert ip.user_ns["xs"] == "abc"
        cancelled("%return 'high'", "crash says it returns `int`, but `result` is of type str")
        assert run("%return 5") == 5 and not rt.frames

        # 7. One callback per class, however often the cell runs, even if it defines the class; an instance works too
        before = len(rt.cbs)
        run("litlib.use(TypeCheckCB)\nlitlib.use(TypeCheckCB())")
        mine = "from litlib.core.Callback import Callback\nclass MyCB(Callback):\n    def __init__(self, n=0):\n        self.n = n\nlitlib.use(MyCB)\nlitlib.use(MyCB(5))"
        run(mine)
        run(mine)
        assert len(rt.cbs) == before + 1 and [cb.n for cb in rt.cbs if type(cb).__name__ == "MyCB"] == [5]
        run("litlib.use(MyCB, off=True)\nlitlib.use(TypeCheckCB(), off=True)\nlitlib.use(TypeCheckCB, off=True)")
        assert len(rt.cbs) == before - 1 and not any(isinstance(cb, TypeCheckCB) for cb in rt.cbs)
        for wrong in ("TypeCheckCB", 5, dict):
            with pytest.raises(TypeError, match="takes a litlib callback"):
                litlib.use(wrong)
    finally:
        _drop_shell(ws, ("ml",))


def test_summary() -> None:
    """The first sentence of Cell 0: dots in code, abbreviations and version numbers don't end it."""
    from litlib.nb._summary import _summary

    for doc, want in [
        ("", ""),
        ("One line without a dot", "One line without a dot"),
        ("First. Second.", "First."),
        ("Wrapped over\ntwo lines. Second.\n\nMore.", "Wrapped over two lines."),
        ("No dot here\n\nNext paragraph.", "No dot here"),
        ("Like `ml.softmax. Then` but faster. Second.", "Like `ml.softmax. Then` but faster."),
        ("Takes ``a. `B`. C`` whole. Second.", "Takes ``a. `B`. C`` whole."),
        ("Scale it, e.g. `ml.scale(x)`, i.e. Python code. Second.", "Scale it, e.g. `ml.scale(x)`, i.e. Python code."),
        ("Needs version 3.11 or later. Second.", "Needs version 3.11 or later."),
        ("Ends with code `x.y`. `z` is next.", "Ends with code `x.y`."),
        ("Really? Yes.", "Really?"),
        ("(In brackets.) Second.", "(In brackets.)"),
        ("Stop etc. and go on. Second.", "Stop etc. and go on."),
        ("An unclosed ` here. Second.", "An unclosed ` here."),
        ("Two rules:\n- one. Two.", "Two rules:"),
        ("### Inputs\n- `x`: a thing.", ""),
    ]:
        assert _summary(doc) == want, doc


def test_spec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`litlib.spec()` describes the workspace, a package, or one notebook with what it calls, and leaves nothing out silently."""
    import os
    import subprocess
    import sys

    import litlib
    from litlib.nb.save_nb import save_nb

    ip, ws = _real_shell(tmp_path, monkeypatch)
    assert litlib.spec(root_dir=ws) == f"No notebooks in `{(ws / 'notebooks').as_posix()}` yet."

    def put(name: str, cell0: str, *cells: str) -> None:
        save_nb([{"msg_type": "note", "content": cell0}, *({"msg_type": "code", "content": c} for c in cells)], ws.joinpath("notebooks", *name.split(".")).with_suffix(".ipynb"))

    put("ml.pipeline", "`(xs: list[float]) -> float`\n\nScore a batch, e.g. `ml.pipeline([1, 2])`. More.", "# $ml.unused(1)\ntext = '$ml.unused(2)'\nys = $ml._scale(xs)", "%return $ml.total(ys) + $stats.mean(ys) + $ml.stats.mean(ys)")
    put("ml._scale", "`(xs: list[float]) -> list[float]`\n\nBring into 0 to 1.", "%return --stub xs")
    put("ml.total", "`(ys)`", "%return --stub 1")
    put("ml.Frame", "`() -> type[Frame]`\n\nOne open notebook.", "class Frame:\n    pass", "%return Frame")
    put("ml.Bare", "Defines its own class.", "class Bare:\n    pass", "%return Bare")
    put("ml.stats.mean", "`(ys) -> float`\n\nMean.", "%return sum(ys) / len(ys)")
    put("ml._internal.deep", "`() -> int`\n\nDeep.", "%return 1")
    put("stats.mean", "`(ys) -> float`\n\nOther mean.", "%return $stats.gone(ys)")
    put("hello", "`() -> str`\n\nGreets.", "%return 'hi'")
    (ws / "notebooks" / "ml" / ".ipynb_checkpoints").mkdir()
    (ws / "notebooks" / "ml" / ".ipynb_checkpoints" / "total-checkpoint.ipynb").write_text("{", encoding="utf-8")

    frame = "- `class Frame`: One open notebook."
    pipeline = "- `pipeline(xs: list[float]) -> float`: Score a batch, e.g. `ml.pipeline([1, 2])`. *Calls* `_scale`, `total`, `stats.mean`, `ml.stats.mean`"
    scale = "- `_scale(xs: list[float]) -> list[float]` **(stub)**: Bring into 0 to 1."
    total = "- `total(ys)` **(stub)**"
    mean = "**`ml.stats`**\n\n- `mean(ys) -> float`: Mean."
    other = "**`stats`**\n\n- `mean(ys) -> float`: Other mean. *Calls* `gone` (missing)"
    ml = "\n".join(["**`ml`**\n", "- `class Bare`: Defines its own class.", frame, pipeline, total]) + f"\n\n{mean}"

    try:
        # 1. Everything, one package, and private ones on request; `stats.mean` in a call is the top-level one, as `$stats.mean` is
        hidden = "*Private notebooks not shown: 2 (add them with `private=True`)*"
        assert litlib.spec(root_dir=ws) == f"**Top level**\n\n- `hello() -> str`: Greets.\n\n{ml}\n\n{other}\n\n{hidden}"
        assert litlib.spec("ml", root_dir=ws) == f"{ml}\n\n{hidden}"
        full = litlib.spec("ml", private=True, root_dir=ws)
        assert scale in full and "**`ml._internal`**\n\n- `deep() -> int`: Deep." in full and "not shown" not in full
        assert litlib.spec("ml._internal", root_dir=ws) == "**`ml._internal`**\n\n- `deep() -> int`: Deep."

        # 2. One notebook comes first, then what it calls, private or missing
        assert litlib.spec("$ml.pipeline", root_dir=ws) == f"**`ml`**\n\n{pipeline}\n{scale}\n{total}\n\n{other}\n\n{mean}"
        assert litlib.spec("stats.mean", root_dir=ws) == f"{other}\n- `gone` **Can't be exported:** there is no such notebook"
        assert litlib.spec("ml._scale", root_dir=ws) == f"**`ml`**\n\n{scale}"

        # 3. A finished stub loses its badge, with nothing to refresh
        put("ml.total", "`(ys)`", "%return sum(ys)")
        assert "- `total(ys)`" in litlib.spec("ml", root_dir=ws).splitlines()

        # 4. What can't be described is mentioned
        put("bad.syntax", "`(x: int) -> int`\n\nHalf written.", "y = = x", "%return y")
        put("bad.sig", "`(x: int`\n\nUnclosed.", "%return x")
        put("bad.notes", "Just some notes.", "x = 1")
        (ws / "notebooks" / "bad" / "torn.ipynb").write_text('{"cells": [', encoding="utf-8")
        bad = litlib.spec("bad", root_dir=ws).splitlines()
        assert bad[0] == "**`bad`**" and bad[-1] == "Without a signature: `bad.notes`" and len(bad) == 7
        assert bad[2].startswith("- `sig(x: int`: Unclosed. **Can't be exported:** invalid signature")
        assert bad[3] == "- `syntax(x: int) -> int`: Half written. **Can't be exported:** invalid syntax in `y = = x`"
        assert bad[4].startswith("- `torn` **Can't be exported:** Expecting value")

        # 5. Unknown and malformed names
        for wrong, text in [("ml.totl", "no notebook or package called ml.totl .*; did you mean ml.total\\?"), ("m", "called m "), ("ml.pipeline.x", "called ml.pipeline.x"), ("zzz", "called zzz in .*notebooks$")]:
            with pytest.raises(FileNotFoundError, match=text):
                litlib.spec(wrong, root_dir=ws)
        with pytest.raises(ValueError, match="Relative"):
            litlib.spec(".total", root_dir=ws)

        # 6. A notebook renders it, everything else sees a string; the running litlib's workspace is the default
        other_dir = tmp_path / "elsewhere"
        (other_dir / "notebooks").mkdir(parents=True)
        litlib.load_ipython_extension(ip, ws)
        monkeypatch.chdir(other_dir)
        r = ip.run_cell("import litlib\nlitlib.spec('stats')")
        shown = ip.display_formatter.format(r.result)[0]
        assert isinstance(r.result, str) and shown["text/markdown"] == shown["text/plain"] == str(r.result) == other
        assert type(shown["text/markdown"]) is str

        # 7. Without IPython, from a folder inside the workspace; nothing is exported or imported on the way
        env = {**os.environ, "PYTHONPATH": str(Path(litlib.__file__).parents[1])}
        script = "import sys, litlib; print(litlib.spec('stats')); assert 'IPython' not in sys.modules and 'stats' not in sys.modules"
        out = subprocess.run([sys.executable, "-c", script], cwd=ws / "notebooks" / "ml", env=env, capture_output=True, text=True, encoding="utf-8")
        assert out.returncode == 0 and out.stdout.strip() == other, out.stderr
        assert not (ws / "src" / "stats").exists()
    finally:
        _drop_shell(ws, ("ml", "stats", "hello"))


def test_live_signature(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """In an open frame the signature is shown only in `↳`, can be edited there, and goes back to Cell 0 on `%return`."""
    import litlib
    from litlib.callbacks.TypeCheckCB import TypeCheckCB
    from litlib.core.Callback import Callback
    from litlib.core.Runtime import Runtime
    from litlib.nb.read_nb import read_nb
    from litlib.nb.save_nb import save_nb

    ip, ws = _real_shell(tmp_path, monkeypatch)
    nb = ws / "notebooks" / "ml"
    dlg = _FakeDialog()

    def put(name: str, *cells: tuple[str, str]) -> None:
        save_nb([{"msg_type": kind, "content": text} for kind, text in cells], nb / f"{name}.ipynb")

    def saved(name: str) -> list[str]:
        return [m["content"] for m in read_nb(nb / f"{name}.ipynb")]

    def run(mid: str):
        dlg.current = mid
        r = ip.run_cell(dlg.msgs[dlg.at(mid)]["content"])
        dlg.current = None
        return r

    def opens(source: str) -> str:
        mid = dlg.add(source)
        assert isinstance(run(mid).error_in_exec, Runtime.Unfold)
        return mid

    def inside() -> list[dict]:
        frame = rt.frames[-1]
        return dlg.msgs[dlg.at(frame.header_msgid) + 1 : dlg.at(frame.footer_msgid)]

    def titles() -> list[str]:
        return [dlg.msgs[dlg.at(mid)]["content"] for mid in (rt.frames[-1].header_msgid, rt.frames[-1].footer_msgid)]

    def retitle(text: str) -> None:
        dlg.msgs[dlg.at(rt.frames[-1].header_msgid)]["content"] = text

    def returns() -> object:
        r = run(inside()[-1]["id"])
        return r.error_in_exec

    try:
        rt = litlib.load_ipython_extension(ip, ws, dh=dlg)
        ip.run_cell("secret = 3")

        # 1. Cell 0 shows its text only, or not at all; returning without a change leaves the file as it was,
        #    and a note after Cell 0 stays a cell of its own
        put("mean", ("note", "`(xs: list[float]) -> float`\n\nAverage.\n\nMore."), ("note", "Step one."), ("code", "%return sum(xs) / len(xs)"))
        put("bare", ("note", "`(xs)`"), ("note", "Step one."), ("code", "%return xs"))
        for name, shown in [("mean", ["Average.\n\nMore.", "Step one.", "%return sum(xs) / len(xs)"]), ("bare", ["Step one.", "%return xs"])]:
            before = (nb / f"{name}.ipynb").read_bytes()
            opens(f"$!ml.{name}([1, 2])")
            assert [m["content"] for m in inside()] == shown
            assert returns() is None and not rt.frames and (nb / f"{name}.ipynb").read_bytes() == before, name

        # ... also when Cell 0's own text is deleted; a new note on top becomes Cell 0's text
        opens("$!ml.mean([1])")
        del dlg.msgs[dlg.at(inside()[0]["id"])]
        assert returns() is None and saved("mean") == ["`(xs: list[float]) -> float`", "Step one.", "%return sum(xs) / len(xs)"]
        opens("$!ml.mean([1])")
        dlg.add("Average.", "note", after=rt.frames[-1].header_msgid)
        assert returns() is None and saved("mean") == ["`(xs: list[float]) -> float`\n\nAverage.", "Step one.", "%return sum(xs) / len(xs)"]

        # 2. An edit in `↳` is saved, and `%arg` adds to it instead of overwriting it; both bookends follow
        opens("$!ml.mean([1, 2])")
        retitle("#### ↳ `$ml.mean(xs: list[float], k: int = 1) -> int | float`")
        assert run(dlg.add("%arg xs: list[int]", after=rt.frames[-1].header_msgid)).success
        assert titles() == [f"#### {arrow} `$ml.mean(xs: list[int], k: int=1) -> int | float`" for arrow in "↳↰"]
        retitle("#### ↳ $ml.mean(xs: list[int], k: int = 1) -> float")  # the backticks are optional
        assert returns() is None and saved("mean")[0] == "`(xs: list[int], k: int = 1) -> float`\n\nAverage."
        assert "def mean(xs: list[int], k: int = 1) -> float:" in (ws / "src" / "ml" / "mean.py").read_text(encoding="utf-8")

        # 3. Type checks and the export go by the edited line; after a refused `%return` the frame is still open, to fix it
        litlib.use(TypeCheckCB)
        opens("$!ml.mean([1, 2])")
        dlg.msgs[dlg.at(inside()[-1]["id"])]["content"] = "%return str(xs)"
        assert isinstance(returns(), Callback.CancelReturn)
        good = "#### ↳ `$ml.mean(xs: list[int]) -> str`"
        for wrong, text in [("(xs: list[int) -> str", "invalid signature"), ("() -> str", "xs")]:
            retitle(good.replace("(xs: list[int]) -> str", wrong))
            capsys.readouterr()
            assert isinstance(returns(), Callback.CancelReturn) and text in capsys.readouterr().out, wrong
            assert titles() == [f"#### {arrow} `$ml.mean{wrong}`" for arrow in "↳↰"] and len(rt.frames) == 1
        retitle(good)
        assert returns() is None and saved("mean")[0] == "`(xs: list[int]) -> str`\n\nAverage." and not rt.frames
        litlib.use(TypeCheckCB, off=True)

        # 4. `%revert` works whatever `↳` says, and a line without the call in it changes nothing
        before = (nb / "mean.ipynb").read_bytes()
        opens("$!ml.mean([1, 2])")
        retitle("#### ↳ `$ml.mean(xs")
        assert run(dlg.add("%revert")).success and not rt.frames and (nb / "mean.ipynb").read_bytes() == before
        opens("$!ml.mean([1, 2])")
        retitle("#### my frame")
        assert returns() is None and (nb / "mean.ipynb").read_bytes() == before

        # 5. Taking a pulled input out again by hand leaves the calling cell as it was
        c_call = opens("$!ml.bare([1])")
        c_arg = dlg.add("%arg secret", after=rt.frames[-1].header_msgid)
        assert run(c_arg).success and "secret" in titles()[0]
        del dlg.msgs[dlg.at(c_arg)]
        retitle("#### ↳ `$ml.bare(xs)`")
        capsys.readouterr()
        assert returns() is None and saved("bare") == ["`(xs)`", "Step one.", "%return xs"]
        assert dlg.msgs[dlg.at(c_call)]["content"] == "$!ml.bare([1])" and "litlib:" not in capsys.readouterr().out
    finally:
        _drop_shell(ws, ("ml",))


def test_init(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """`init` creates `notebooks/` and a `CRAFT.ipynb` that works as it is, and never changes what is there."""
    import os
    import re
    import subprocess
    import sys

    import litlib
    from litlib.cli import main
    from litlib.core.Runtime import Runtime
    from litlib.nb.read_nb import read_nb
    from litlib.syntax.transform_source import transform_source

    def files(root: Path) -> dict[str, bytes]:
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    # 1. An empty folder, which needn't exist yet; doing it again changes nothing and says nothing
    proj = tmp_path / "proj"
    assert litlib.init(proj) == [proj / "notebooks", proj / "CRAFT.ipynb"]
    before = files(proj)
    assert list(before) == ["CRAFT.ipynb"] and litlib.init(proj) == [] and files(proj) == before
    assert capsys.readouterr().out == ""

    # 2. The guide is short, and every function, callback and flag in it exists
    setup, guide = read_nb(proj / "CRAFT.ipynb")
    text = guide["content"]
    assert (setup["content"], setup["skipped"]) == ("import litlib\n%load_ext litlib", 1) and guide["pinned"] == 1 and 1500 < len(text) < 2100
    assert set(re.findall(r"litlib\.(\w+)", text)) == {"spec", "stubs", "mock", "use", "callbacks", "publish", "docs"}
    assert all(hasattr(litlib, name) for name in re.findall(r"litlib\.(\w+)", text)) and litlib.callbacks.TypeCheckCB
    for flag in set(re.findall(r"--\w+", text)):
        assert f"_flags=('{flag[2:]}',)" in transform_source(f"%return {flag} 1"), flag

    # 3. Its setup cell, run in a subfolder: the guide's first step works, and the first notebook lands in the project's `notebooks/`
    ip, other = _real_shell(tmp_path, monkeypatch)
    (proj / "analysis").mkdir()
    monkeypatch.chdir(proj / "analysis")
    try:
        assert ip.run_cell(setup["content"]).success
        assert str(ip.run_cell("litlib.spec()").result).startswith("No notebooks in")
        assert isinstance(ip.run_cell("$ml.double(x=2)").error_in_exec, Runtime.Unfold)
        assert ip.run_cell("%return x * 2").success and ip.run_cell("$ml.double(4)").result == 8
        assert (proj / "notebooks" / "ml" / "double.ipynb").is_file() and not list((proj / "analysis").iterdir())

        # 4. A new workspace inside another one, while a session is running: both are said, and the session can switch
        capsys.readouterr()
        inner = proj / "inner"
        assert litlib.init(inner) == [inner / "notebooks", inner / "CRAFT.ipynb"]
        out = capsys.readouterr().out
        assert f"{inner} is inside another workspace, {proj}" in out and f"this session still works in {proj}" in out
        monkeypatch.chdir(inner)
        assert ip.run_cell("%reload_ext litlib").success and ip.user_ns["__litlib__"].root == inner.resolve()
        capsys.readouterr()
        assert litlib.init() == [] and capsys.readouterr().out == ""
    finally:
        _drop_shell(proj, ("ml",))
        sys.path[:] = [p for p in sys.path if p != str((inner / "src").resolve())]

    # 5. An existing `CRAFT.ipynb` is left alone: the cells to add are printed, unless it loads litlib already
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "CRAFT.ipynb").write_text("my own notes", encoding="utf-8")
    assert litlib.init(mine) == [mine / "notebooks"] and (mine / "CRAFT.ipynb").read_text(encoding="utf-8") == "my own notes"
    out = capsys.readouterr().out
    assert "was left as it is" in out and "%load_ext litlib" in out and text in out
    (mine / "CRAFT.ipynb").write_bytes(before["CRAFT.ipynb"])
    assert litlib.init(mine) == [] and capsys.readouterr().out == ""
    for old in ("# managed by litlib — configure via .litlib.toml\n%load_ext litlib", "%load_ext litlib\n- `$_litlib.export`"):  # made by 0.3: it loads litlib, but teaches what is gone
        (mine / "CRAFT.ipynb").write_text(old, encoding="utf-8")
        assert litlib.init(mine) == [] and (mine / "CRAFT.ipynb").read_text(encoding="utf-8") == old
        out = capsys.readouterr().out
        assert "It is from litlib 0.3" in out and "Replace its litlib cells with a code cell:" in out and text in out

    # This repo's own `CRAFT.ipynb` starts with the same two cells, and is the only one
    repo = Path(__file__).parents[1]
    assert read_nb(repo / "CRAFT.ipynb")[:2] == [setup, guide] and not list((repo / "notebooks").rglob("CRAFT.ipynb"))

    # 6. The command: the same thing, without IPython, even where the output can't show every character
    env = {**os.environ, "PYTHONPATH": str(Path(litlib.__file__).parents[1]), "PYTHONIOENCODING": "cp1252"}
    script = "import sys; from litlib.cli.main import main; code = main(); assert 'IPython' not in sys.modules; sys.exit(code)"

    def command(*args: str, cwd: Path) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-c", script, *args], cwd=cwd, env=env, capture_output=True, text=True, encoding="cp1252")

    cmd = tmp_path / "cmd"
    cmd.mkdir()
    r = command("init", cwd=cmd)
    assert (r.returncode, r.stdout.splitlines()) == (0, [f"Created {cmd / 'notebooks'}", f"Created {cmd / 'CRAFT.ipynb'}"]), r.stderr
    assert files(cmd) == before
    r = command("init", str(cmd), cwd=tmp_path)
    assert (r.returncode, r.stdout.strip()) == (0, "Nothing to create: this is a workspace already"), r.stderr
    (mine / "CRAFT.ipynb").write_text("my own notes", encoding="utf-8")
    r = command("init", "mine", cwd=tmp_path)
    assert r.returncode == 0 and "between `?` and `?`" in r.stdout, r.stderr
    assert command(cwd=cmd).returncode == 2
    with pytest.raises(SystemExit):
        main(["nope"])


def test_early_names() -> None:
    """Which names a module needs while it is being imported, and which only once its functions run."""
    from litlib.nb._early_names import _early_names
    from litlib.nb._render_py import _render_py

    for code, early in [
        ("def f(x):\n    return g(x)", set()),
        ("@deco\ndef f(x: T = D) -> R:\n    return g(x)", {"deco", "T", "D", "R"}),
        ("class A(Base):\n    n = first()\n    def m(self):\n        return late()", {"Base", "first"}),
        ("class A:\n    def m(self):\n        return late()\nA.one = A()", {"A", "late"}),
        ("def build():\n    return deep()\ndef deep():\n    return load()\nTABLE = build()", {"build", "deep", "load"}),
        ("class A:\n    def _make():\n        return load()\n    table = _make()", {"_make", "load"}),
        ("ys = sorted(xs, key=lambda y: rank(y))", {"sorted", "xs", "rank", "y"}),
    ]:
        assert _early_names(code) - {"self", "TABLE", "ys", "n", "table"} == early, code

    def render(*cells: str, name: str) -> str:
        return _render_py([{"msg_type": "note", "content": "`(x)`"}, *({"msg_type": "code", "content": c} for c in cells)], name)[0]

    last = "# Imported last, so that notebooks can call each other in any direction\n"
    assert render("import math", "%return $ml.b(x) + $ml.a(x)", name="ml.f") == (
        "# Auto-exported by litlib from ml.f — do not edit by hand\n\nimport math\n\ndef f(x):\n    return b(x) + a(x)\n\n"
        f"{last}from .a import a  # noqa: E402\nfrom .b import b  # noqa: E402\n\n__all__ = ['f']\n"
    )
    src = render("class Box:\n    size = $ml.size()\n    def get(self):\n        return $ml.load(self.size)", "%return Box", name="ml.Box")
    assert src.index("from .size import size as _size\n") < src.index("class Box") < src.index(f"{last}from .load import load  # noqa: E402")


def test_import_order(tmp_path: Path) -> None:
    """Exported packages that call each other can be imported in any order, and a name is always the function, never its module."""
    import os
    import subprocess
    import sys

    import litlib
    from litlib.nb.export_package import export_package
    from litlib.nb.save_nb import save_nb

    for name, sig, *cells in [
        ("ml.pipeline", "(x)", "%return $util.load(x) + 1"),
        ("util.load", "(x)", "%return x"),
        ("util.report", "(x)", "%return $ml.pipeline(x) * 2"),
        ("ml.deep.step", "(x)", "%return $util.report(x) + $ml.pipeline(x)"),
        ("ml.Model", "() -> type[Model]", "class Model:\n    scale = $ml._three()\n    def run(self, x):\n        return $ml.pipeline(x) * self.scale", "%return Model"),
        ("ml._three", "()", "%return 3"),
        ("util.fit", "(x)", "%return $ml.Model().run(x)"),
        ("ml.even", "(n)", "%return n == 0 or $util.odd(n - 1)"),
        ("util.odd", "(n)", "%return n != 0 and $ml.even(n - 1)"),
        ("ml.count", "(n)", "%return $ml._down(n)"),
        ("ml._down", "(n)", "%return 0 if n == 0 else 1 + $ml._again(n)"),
        ("ml._again", "(n)", "%return $ml._down(n - 1)"),
    ]:
        save_nb([{"msg_type": "note", "content": f"`{sig}`"}, *({"msg_type": "code", "content": c} for c in cells)], tmp_path.joinpath("notebooks", *name.split(".")).with_suffix(".ipynb"))
    for pkg in ("ml", "util"):
        export_package(pkg, tmp_path)
        assert export_package(pkg, tmp_path) == []

    starts = [
        "import ml", "import util", "import ml, util", "import util, ml", "import ml.deep", "from ml import pipeline", "from util import report", "from ml.deep import step",
        *(f"from {'.'.join(p.relative_to(tmp_path / 'src').with_suffix('').parts)} import {p.stem}" for p in sorted((tmp_path / "src").rglob("*.py")) if p.name != "__init__.py"),
    ]
    assert len(starts) == 8 + 12
    try:
        sys.path.insert(0, str(tmp_path / "src"))
        for start in starts:
            for mod in [m for m in sys.modules if m.split(".")[0] in ("ml", "util")]:
                del sys.modules[mod]
            ns: dict = {}
            exec(start, ns)
            exec("import ml, util\nimport ml.pipeline, util.report, ml.deep.step\nfrom ml import pipeline\nfrom ml.pipeline import pipeline as same", ns)
            assert ns["pipeline"] is ns["same"] is ns["ml"].pipeline, start
            got = eval("pipeline(1), ml.pipeline(1), util.report(1), ml.deep.step(1), util.fit(1), ml.even(4), util.odd(4), ml.count(3)", ns)
            assert got == (2, 2, 4, 6, 6, True, False, 3), start
    finally:
        sys.path.remove(str(tmp_path / "src"))
        for mod in [m for m in sys.modules if m.split(".")[0] in ("ml", "util")]:
            del sys.modules[mod]

    # litlib itself: each of its modules can be the first one imported
    src = Path(litlib.__file__).parents[1]
    script = """
import importlib, sys
from pathlib import Path
src = Path(sys.argv[1])
names = ['.'.join(p.relative_to(src).with_suffix('').parts) for p in (src / 'litlib').rglob('*.py') if p.name != '__init__.py']
for name in names:
    for mod in [m for m in sys.modules if m.split('.')[0] == 'litlib']:
        del sys.modules[mod]
    assert getattr(importlib.import_module(name), name.split('.')[-1]), name
print(len(names))
"""
    r = subprocess.run([sys.executable, "-c", script, str(src)], env={**os.environ, "PYTHONPATH": str(src)}, capture_output=True, text=True)
    assert r.returncode == 0 and int(r.stdout) > 50, r.stderr


def test_private_in_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Private notebooks that aren't in `src/` can call each other, and everything else, without being exported."""
    import litlib
    from litlib.core._crash_site import _crash_site
    from litlib.nb.save_nb import save_nb

    ip, ws = _real_shell(tmp_path, monkeypatch)

    def put(call_name: str, sig: str, *cells: str) -> None:
        save_nb([{"msg_type": "note", "content": f"`{sig}`"}, *({"msg_type": "code", "content": c} for c in cells)], ws / "notebooks" / Path(*call_name.split(".")).with_suffix(".ipynb"))

    def run(source: str) -> object:
        r = ip.run_cell(source)
        assert r.success, r.error_in_exec or r.error_before_exec
        return r.result

    try:
        litlib.load_ipython_extension(ip, ws)
        put("ml._a", "(x)", "import json\nfrom os import path", "%return $ml._b(x) + $ml.deep._c(x) + len(json.dumps(path.basename('x/abc')))")
        put("ml._b", "(x)", "%return $ml.deep._c(x) * 10")
        put("ml.deep._c", "(x)", "%return $util._d(x) + 1")
        put("util._d", "(x)", "def late():\n    import math\n    return math.floor(x)", "%return late()")
        assert run("$ml._a(1)") == 20 + 2 + 5 and not (ws / "src").exists()

        # The saved notebooks count, also below the one that is called
        put("util._d", "(x)", "%return x + 1")
        assert run("$ml._a(1)") == 30 + 3 + 5

        # Each is loaded once per call, so a class is the same class to everyone; a class can need another notebook while it is defined
        put("ml._Box", "() -> type[_Box]", "class _Box:\n    size = $ml._b(0)\n    def twin(self):\n        return $ml._make()", "%return _Box")
        put("ml._make", "()", "%return $ml._Box()")
        put("ml._same", "()", "b = $ml._Box()", "%return type(b.twin()) is type($ml._make()) is type(b) and b.size")
        assert run("$ml._same()") == 20

        # Calling each other, and with an alias
        put("ml._even", "(n)", "%return n == 0 or $ml._odd(n - 1)")
        put("ml._odd", "(n)", "_even = $ml._even(n - 1) if n else False", "%return _even")
        assert run("[$ml._even(4), $ml._odd(4)]") == [True, False] and not (ws / "src").exists()

        # A public notebook it calls is exported, with its own helpers, as in a direct call; both kinds then work side by side
        put("ml.total", "(x)", "%return $ml.deep._c(x) + $ml._e(x)")
        put("ml._e", "(x)", "%return x")
        put("ml._f", "(x)", "%return $ml.total(x) + $ml._e(x) + $ml._b(x)")
        assert run("$ml._f(1)") == 4 + 1 + 30
        assert sorted(p.relative_to(ws / "src").as_posix() for p in (ws / "src").rglob("*.py") if p.name != "__init__.py") == ["ml/_e.py", "ml/deep/_c.py", "ml/total.py", "util/_d.py"]
        assert run("$ml._f(1)") == 35

        # A crash further down names the notebook and the line it happened in
        put("ml._b", "(x)", "y = 1 / x", "%return y")
        from litlib.core._load_symbol import _load_symbol
        from litlib.core.resolve_path import resolve_path
        with pytest.raises(ZeroDivisionError) as err:
            _load_symbol(resolve_path("ml._a", ws), ws)(0)
        site = _crash_site(err.value, ws)
        assert site is not None and site[:2] == ("ml._b", "y = 1 / x") and site[2]["x"] == 0
    finally:
        _drop_shell(ws, ("ml", "util"))


def test_publish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """`publish` writes nothing until everything is in order, then exports and adds the missing project files, and never touches existing ones."""
    import tomllib

    import litlib
    from litlib.cli.main import main
    from litlib.nb.save_nb import save_nb

    ws = tmp_path / "my ws"

    def put(name: str, *cells: str, sig: str = "(x)") -> None:
        save_nb([{"msg_type": "note", "content": f"`{sig}`"}, *({"msg_type": "code", "content": c} for c in cells)], ws.joinpath("notebooks", *name.split(".")).with_suffix(".ipynb"))

    def tree() -> dict[str, bytes]:
        return {p.relative_to(ws).as_posix(): p.read_bytes() for p in ws.rglob("*") if p.is_file() and "__pycache__" not in p.parts}

    # 1. Nothing to publish
    (ws / "notebooks" / "notes").mkdir(parents=True)
    with pytest.raises(FileNotFoundError, match="nothing to publish"):
        litlib.publish(ws)

    # 2. Every problem at once, and no file is written; what nothing calls doesn't matter
    put("ml.pipeline", "import IPython", "%return $util.load(x) + $_lab.k(x) + $ml._todo(x)")
    put("ml.half", "%return x +")
    put("ml.gone", "%return $ml._nope(x) + $alone(x)")
    put("ml.hand", "%return x")
    put("ml._todo", "%return --stub 0")
    put("ml._unused", "%return --stub 0")
    put("util.load", "%return x")
    put("util.report", "%return $ml.pipeline(x) * 2")
    put("_lab.k", "%return 0")
    put("_lab.broken", "%return (")
    put("alone", "%return x")
    (ws / "src" / "ml").mkdir(parents=True)
    (ws / "src" / "ml" / "hand.py").write_text("mine = 1\n", encoding="utf-8")
    (ws / "pyproject.toml").write_text("[project\n", encoding="utf-8")
    before = tree()
    with pytest.raises(ValueError) as err:
        litlib.publish(ws)
    lines = str(err.value).splitlines()
    assert [line.split(":")[0] for line in lines] == ["my ws isn't ready to publish", "- alone", "- ml._nope", "- ml._todo", "- ml.half", "- ml.hand", "- pyproject.toml"], lines
    for line, text in zip(lines[1:], ["outside any package", "no such notebook", "still a stub", "", "src/ml/hand.py is hand-written", ""], strict=True):
        assert text in line
    assert tree() == before
    with pytest.raises(ValueError, match="hand-written"):
        litlib.nb.export_package("ml", ws)
    assert tree() == before
    capsys.readouterr()
    assert main(["publish", str(ws)]) == 1
    out = capsys.readouterr()
    assert out.out == "" and "- ml._todo: it is still a stub" in out.err and "Traceback" not in out.err

    # 3. All in order: everything is exported, `_lab` because it is called, and the project files are there
    for name in ("ml.half", "ml.gone", "ml.hand"):
        ws.joinpath("notebooks", *name.split(".")).with_suffix(".ipynb").unlink()
    (ws / "src" / "ml" / "hand.py").unlink()
    (ws / "pyproject.toml").unlink()
    put("ml._todo", "%return 1")
    old = ws / "src" / "old" / "fn.py"  # a package from litlib 0.3: no signatures, though this one defines its function itself
    old.parent.mkdir()
    old.write_text("# Auto-exported by litlib\ndef fn(): return 'v1'\n", encoding="utf-8")
    for name, text in [("fn", "def fn():\n    return 2\n%return fn"), ("other", "y = $.fn()")]:
        save_nb([{"msg_type": "note", "content": "From before."}, {"msg_type": "code", "content": text}], ws / "notebooks" / "old" / f"{name}.ipynb")
    changed = litlib.publish(ws)
    assert old.read_text(encoding="utf-8").endswith("return 'v1'\n") and len(list(old.parent.iterdir())) == 1
    out = capsys.readouterr().out
    assert sorted(p.relative_to(ws).as_posix() for p in changed) == sorted(
        [".github/workflows/ci.yml", ".gitignore", "pyproject.toml", *(f"src/{n}.py" for n in ("ml/__init__", "ml/pipeline", "ml/_todo", "util/__init__", "util/load", "util/report", "_lab/__init__", "_lab/k"))]
    )
    assert out.startswith("ml, util: 8 files changed in src/, and every module imports\nSkipped, without a notebook that has a signature: notes, old\nCreated pyproject.toml, .gitignore, .github/workflows/ci.yml\n")
    commands = out.split("Next, in ")[1].splitlines()[1:]
    assert commands[0].strip().startswith("pip install -e .") and "    git add notebooks src pyproject.toml .gitignore .github" in commands and "git add -A" not in out
    project = tomllib.loads((ws / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert (project["name"], project["version"], project["dependencies"]) == ("my-ws", "0.1.0", ["ipython"]) and "readme" not in project
    ci = (ws / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "|| true" not in ci and "\t" not in ci and "hashFiles('tests/**/test_*.py') != ''" in ci

    # 4. Again: nothing changes
    before = tree()
    assert litlib.publish(ws) == [] and tree() == before and "src/ is up to date" in capsys.readouterr().out

    # 5. Existing files stay as they are, and any workflow will do; what pyproject.toml lacks is named
    (ws / ".github" / "workflows" / "ci.yml").rename(ws / ".github" / "workflows" / "tests.yaml")
    (ws / ".gitignore").write_text("mine\n", encoding="utf-8")
    for text, says in [
        ('[project]\nname = "x"\nversion = "1"\n', "Missing from the dependencies in pyproject.toml: ipython"),
        ('[project]\nname = "x"\nversion = "1"\ndependencies = ["IPython>=8; python_version > \'3\'"]\n', None),
        ('[project]\nname = "x"\nversion = "1"\n[project.optional-dependencies]\nnb = ["ipython[all]"]\n', None),
        ('[project]\nname = "x"\ndynamic = ["version", "dependencies"]\n', "weren't checked. The code uses: ipython"),
        ('[tool.poetry]\nname = "x"\n', "weren't checked. The code uses: ipython"),
    ]:
        (ws / "pyproject.toml").write_text(text, encoding="utf-8")
        before = tree()
        assert main(["publish", str(ws)]) == 0 and tree() == before
        out = capsys.readouterr().out
        assert says in out if says else "dependencies" not in out, out

    # 6. From a session, an open frame is mentioned
    ip, _ = _real_shell(tmp_path, monkeypatch)
    try:
        litlib.load_ipython_extension(ip, ws)
        ip.run_cell("x = 1\n$!util.load(x)")
        capsys.readouterr()
        litlib.publish()
        assert "Still open, so only what was last saved is included: util.load" in capsys.readouterr().out
    finally:
        _drop_shell(ws, ("ml", "util", "_lab"))


def test_check_imports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each package is imported in a process of its own, and the module that fails is named; imports are traced to distributions."""
    import subprocess
    from importlib import metadata

    from litlib._check_imports import _check_imports
    from litlib._find_deps import _find_deps

    src = (tmp_path / "src").resolve()

    def put(name: str, text: str) -> None:
        path = src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if name.endswith("hand.py") else f"# Auto-exported by litlib\n{text}", encoding="utf-8")

    put("good/__init__.py", "from .a import a")
    put("good/a.py", "import sys\nprint('hello → there')\nsys.stdout.write('no newline')\ndef a(): pass")
    put("good/_alone.py", "import good")
    put("good/hand.py", "raise SystemExit('not for importing')")
    put("setting/__init__.py", "from .use import use")
    put("setting/use.py", "import os\nfrom good.a import a\nuse = os.environ['LITLIB_NOT_SET']")
    put("leftover/__init__.py", "")
    put("leftover/_deep/_x.py", "import litlib_no_such_module")
    put("one/__init__.py", "from .A import A")
    put("one/A.py", "from two.B import B\nclass A: b = B")
    put("two/__init__.py", "from .B import B")
    put("two/B.py", "from one.A import A\nclass B: a = A")
    put("dies/__init__.py", "import os, sys\nprint('last words', file=sys.stderr, flush=True)\nos._exit(3)")
    put("quits/__init__.py", "import sys\nsys.exit('bye')")

    started = []
    real = subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: started.append(cmd[-1]) or real(cmd, **kw))
    assert _check_imports(src, ["good"]) == [] and started == ["good"]
    packages = ["dies", "good", "leftover", "one", "quits", "setting", "two"]
    found = _check_imports(src, packages)
    assert started[1:] == packages
    for line, start in zip(found, ["dies: Python stopped while importing it (exit code 3): last words", "leftover._deep._x: ModuleNotFoundError: No module named 'litlib_no_such_module'", "two.B: ImportError: cannot import name 'A'", "quits: SystemExit: bye", "setting.use: KeyError: 'LITLIB_NOT_SET'", "one.A: ImportError: cannot import name 'B'"], strict=True):
        assert line.startswith(start), found

    # One installed distribution, none, or several
    put("good/a.py", "import os, sklearn.svm, google.cloud, good, setting.use\nfrom . import x\nfrom .. import y\ndef a():\n    from ruamel.yaml import YAML\n    import not_here")
    (src / "leftover" / "_deep" / "_x.py").unlink()
    monkeypatch.setattr(metadata, "packages_distributions", lambda: {"sklearn": ["scikit-learn", "scikit-learn"], "google": ["google-auth", "google_api"], "ruamel": ["ruamel.yaml"], "os": ["x"], "good": ["mine"]})
    assert _find_deps(src) == {"google": ["google-api", "google-auth"], "not_here": [], "ruamel": ["ruamel-yaml"], "sklearn": ["scikit-learn"]}


def test_indent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The page is told which frames are open when one opens or closes, and again after each cell run inside one."""
    import asyncio

    import litlib
    from litlib.nb.save_nb import save_nb

    ip, ws = _real_shell(tmp_path, monkeypatch)
    dlg = _FakeDialog()
    rt = litlib.load_ipython_extension(ip, ws, dh=dlg)

    async def run(source: str, after: str | None = None) -> None:
        dlg.current = dlg.add(source, after=after)
        result = await ip.run_cell_async(source, transformed_cell=ip.transform_cell(source))
        ip.events.trigger("post_run_cell", result)
        while rt._tasks:
            await asyncio.gather(*rt._tasks)

    def pair(i: int) -> list[str]:
        return [rt.frames[i].header_msgid, rt.frames[i].footer_msgid]

    async def session() -> None:
        await run("x = 1")
        assert dlg.indents() == []
        await run("y = $ml.outer(x)")
        outer = pair(0)
        assert dlg.indents()[-1] == [outer]

        # After a refresh the page has forgotten: the next cell sends it again, also when the cell fails
        for source in ("z = x + 1", "1 / 0"):
            n = len(dlg.indents())
            await run(source, after=dlg.msgs[dlg.at(outer[1]) - 1]["id"])
            assert dlg.indents()[n:] == [[outer]]

        await run("w = $ml.inner(z)", after=dlg.msgs[dlg.at(outer[1]) - 1]["id"])
        inner = pair(1)
        assert dlg.indents()[-1] == [outer, inner] and dlg.at(outer[0]) < dlg.at(inner[0]) < dlg.at(inner[1]) < dlg.at(outer[1])
        await run("%return z", after=inner[0])
        assert len(rt.frames) == 1 and dlg.indents()[-1] == [outer]
        await run("%revert", after=outer[0])
        assert not rt.frames and dlg.indents()[-1] == []
        n = len(dlg.js)
        await run("x")
        assert len(dlg.js) == n

        # A page that can't be reached doesn't stop the frame from being laid out
        async def broken(js: str, wait: bool = True) -> None:
            if "selectMsg" not in js:
                raise ConnectionError("no page")

        monkeypatch.setattr(dlg, "browser", broken)
        save_nb([{"msg_type": "note", "content": "`(x)`"}, {"msg_type": "code", "content": "k = x"}, {"msg_type": "code", "content": "%return k"}], ws / "notebooks" / "ml" / "old.ipynb")
        await run("$!ml.old(x)")
        assert len(rt.frames) == 1 and "k = x" in dlg.texts()

    try:
        asyncio.run(session())
    finally:
        _drop_shell(ws, ("ml",))


def test_doc_page() -> None:
    """Front matter that YAML can read, `<details>` marked as HTML outside code blocks only, and fences that fit their code."""
    from litlib._doc_page import _doc_page
    from litlib.nb._nb_markdown import _nb_markdown

    page = _doc_page("a.ipynb", 'Say "hi": ↳', "x\n<details>\n<summary>More</summary>\n\n*text*\n\n</details>\n\n````md\n```\n<details>\n```\n````\n~~~\n</details>\n~~~", "The `total`.", order=2)
    assert page == (
        '---\n# Written by litlib from a.ipynb; edit that instead\ntitle: "Say \\"hi\\": ↳"\ndescription: "The total."\norder: 2\n---\n\n'
        "x\n```{=html}\n<details>\n<summary>More</summary>\n```\n\n*text*\n\n```{=html}\n</details>\n```\n\n````md\n```\n<details>\n```\n````\n~~~\n</details>\n~~~\n"
    )
    assert _doc_page("a", "t", "<details>").endswith("```{=html}\n<details>\n```\n")
    logo = '<p align="center">\n  <picture>\n    <img src="x.png" />\n  </picture>\n</p>'
    links = '<p align="center">\n  <a href="docs/">Docs</a>\n</p>'
    assert _doc_page("a", "t", f"{logo}\n\n{links}\n\nText.").endswith(f"---\n\n```{{=html}}\n{logo}\n```\n\n{links}\n\nText.\n")
    cells = [("note", "# T\n"), ("code", "#| export\nx = 1"), ("code", "#| export"), ("code", '"""\n```\n"""'), ("prompt", "why?"), ("code", "")]
    messages = [{"msg_type": kind, "content": text} for kind, text in cells] + [{"msg_type": "code", "content": "secret", "skipped": 1}]
    assert _nb_markdown(messages) == '# T\n\n```python\nx = 1\n```\n\n````python\n"""\n```\n"""\n````'


def test_docs(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """`docs` writes a page for the README, each guide and each public notebook, keeps them in step, and leaves your own pages alone."""
    import os
    import re

    import litlib
    from litlib.cli.main import main
    from litlib.nb.save_nb import save_nb

    ws, ship = tmp_path / "my ws", tmp_path / "my ws" / "ship"

    def put(name: str, cell0: str, *cells: str) -> None:
        save_nb([{"msg_type": "note", "content": cell0}, *({"msg_type": "code", "content": c} for c in cells)], ws.joinpath("notebooks", *name.split("/")).with_suffix(".ipynb"))

    def tree() -> dict[str, bytes]:
        return {p.relative_to(ship).as_posix(): p.read_bytes() for p in ship.rglob("*") if p.is_file()}

    def links_ok() -> None:
        for page in ship.rglob("*.md"):
            for link in re.findall(r"\]\(([^)\s]+)\)", page.read_text(encoding="utf-8")):
                assert "://" in link or (page.parent / link).is_file(), (page, link)

    (ws / "notebooks" / "notes").mkdir(parents=True)
    assert main(["docs", str(ws)]) == 1 and "nothing to document" in capsys.readouterr().err and not ship.exists()

    # 1. Pages for everything public, with links both ways
    put("ml/total", "`(ys: list[float]) -> float`\n\nAdd up `ys`. Fast.\n\n### Inputs\n- `ys` — values.", "#| export\nt = $ml.deep.scale(ys) + $ml._k()", "%return t")
    put("ml/deep/scale", "`(ys)`\n\nScale.", "%return --stub ys")
    put("ml/_k", "`()`", "%return $util.Box().k")
    put("ml/half", "`(x)`\n\nNot done.", "%return x +")
    put("ml/notes", "Just notes.", "x = 1")
    put("util/Box", "`() -> type[Box]`\n\nHolds `k`.", "class Box:\n    k = 1", "%return Box")
    put("ml/_docs/02_more", "Text without a title, and ![a picture](../../../assets/pic.png).", "print(1)")
    put("ml/_docs/01_first_steps", "# First `steps`\n\nHello.")
    put("ml/_docs/_draft", "# Draft")
    (ws / "assets").mkdir()
    (ws / "assets" / "pic.png").write_bytes(b"\x89PNG")
    changed = litlib.docs(ws)
    out = capsys.readouterr().out
    assert sorted(tree()) == sorted([
        "01_first_steps.md", "02_more.md", "api/index.md", "api/ml/deep/scale.md", "api/ml/half.md", "api/ml/total.md", "api/util/Box.md", "assets/pic.png", "index.md", "ship.toml",
    ]) and len(changed) == 10
    assert out.startswith("ship/: 8 pages, 10 files changed\nSkipped, without a notebook that has a signature: notes\nCan't be exported as they are: ml.half (invalid syntax in `return x +`)\n"), out
    links_ok()

    def page(rel: str) -> str:
        return (ship / rel).read_text(encoding="utf-8")

    total = page("api/ml/total.md")
    assert 'title: "total"\ndescription: "Add up ys."\n---\n\n```python\nfrom ml import total\n\ntotal(ys: list[float]) -> float\n```\n\nAdd up `ys`. Fast.\n\n### Inputs' in total
    assert "**Calls:** [`ml.deep.scale`](deep/scale.md), `ml._k`\n" in total and "Called by" not in total
    assert "<summary>Source: notebooks/ml/total.ipynb</summary>\n```\n\n```python\nt = $ml.deep.scale(ys) + $ml._k()\n```\n\n```python\n%return t\n```\n\n```{=html}\n</details>" in total
    assert "**Called by:** [`ml.total`](../total.md)" in page("api/ml/deep/scale.md") and "**This is a stub:**" in page("api/ml/deep/scale.md")
    assert "from util import Box\n```" in page("api/util/Box.md") and "**Called by:** `ml._k`" in page("api/util/Box.md")
    index = page("api/index.md")
    assert "## `ml.deep`\n\n- [`scale(ys)`](ml/deep/scale.md) **(stub)**: Scale." in index and "[`class Box`](util/Box.md): Holds `k`." in index and "_k" not in index
    assert 'title: "First steps"\n---\n\nHello.\n' in page("01_first_steps.md") and 'title: "More"' in page("02_more.md") and "![a picture](assets/pic.png)" in page("02_more.md")
    assert 'title: "my ws"' in page("index.md") and page("ship.toml") == 'title = "my ws"\nship-path = "."\n'

    # 2. Again: nothing changes
    before = tree()
    assert main(["docs", str(ws)]) == 0 and tree() == before and "8 pages, up to date" in capsys.readouterr().out

    # 3. With a README, and after a notebook, a whole folder and a guide are gone; settings and pages of your own stay, and so does the built site
    (ws / "README.md").write_text('# My ws\n\n<img src="assets/pic.png" /> ![web](https://x.y/z.png)\n\n<details>\n<summary>More</summary>\n\nText.\n\n</details>\n', encoding="utf-8")
    for name in ("ml/deep/scale", "ml/half", "ml/_docs/02_more"):
        ws.joinpath("notebooks", *name.split("/")).with_suffix(".ipynb").unlink()
    put("ml/total", "`(ys)`\n\nAdd.", "%return sum(ys)")
    mine = {"ship.toml": 'title = "Mine"\n', "api/util/Box.md": "# My own page\n", "extra.md": "---\ntitle: Extra\n---\n", "_docs/api/old.md": "---\n# Written by litlib from before\n---\n"}
    for rel, text in mine.items():
        (ship / rel).parent.mkdir(parents=True, exist_ok=True)
        (ship / rel).write_text(text, encoding="utf-8")
    changed = litlib.docs(ws)
    out = capsys.readouterr().out
    assert sorted(p.relative_to(ship).as_posix() for p in changed) == ["02_more.md", "api/index.md", "api/ml/deep/scale.md", "api/ml/half.md", "api/ml/total.md", "index.md"]
    assert not (ship / "api" / "ml" / "deep").exists() and "Left as you wrote them: api/util/Box.md" in out and all(page(rel) == text for rel, text in mine.items())
    assert 'title: "My ws"\n---\n\n<img src="assets/pic.png" />' in page("index.md") and "```{=html}\n<details>\n<summary>More</summary>\n```\n\nText." in page("index.md")
    assert litlib.docs(ws) == []

    # 4. Two guides for one page
    put("util/_docs/01_first_steps", "# Other")
    before = tree()
    with pytest.raises(ValueError, match="two guides are called 01_first_steps"):
        litlib.docs(ws)
    assert tree() == before and os.listdir(ws / "notebooks" / "notes") == []


def test_walkthrough(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The walkthrough in the docs does what it says: its cells run in order, and every result it shows is the real one."""
    import asyncio
    import json
    import re

    import litlib
    from litlib.nb.read_nb import read_nb

    here = Path(__file__).parents[1] / "notebooks" / "litlib"
    messages = read_nb(here / "_docs" / "01_walkthrough.ipynb")
    cells = [m["content"] for m in messages if m["msg_type"] == "code"]
    text = "\n".join(m["content"] for m in messages if m["msg_type"] == "note")
    results = re.findall(r"^```\n(.*?)\n```$", text, re.M | re.S)
    assert len(cells) == 5 and len(results) == 4
    assert re.findall(r"^## (\d)\.", text, re.M) == list("123456789")

    # The short version in the README shows the same code and results, and both show the same nine pictures
    repo = here.parents[1]
    readme = (repo / "README.md").read_text(encoding="utf-8")
    folded = readme.split("<details>")[1].split("</details>")[0]
    assert re.findall(r"```python\n(.*?)\n```", folded, re.S) == cells
    assert re.findall(r"^```\n(.*?)\n```$", re.sub(r"```python\n.*?\n```", "", folded, flags=re.S), re.M | re.S) == [results[0], results[2]]
    pictures = sorted(p.name for p in (repo / "assets" / "walkthrough").iterdir())
    assert len(pictures) == 9 and re.findall(r'"assets/walkthrough/(.*?)"', folded) == pictures == re.findall(r"\(\.\./\.\./\.\./assets/walkthrough/(.*?)\)", text)
    module = re.search(r"```python\n# src/ml/softmax\.py\n(.*?)\n```", readme, re.S)[1]

    ip, ws = _real_shell(tmp_path, monkeypatch)
    dlg = _FakeDialog()
    rt = litlib.load_ipython_extension(ip, ws, dh=dlg)

    async def run(mid: str) -> object:
        dlg.current = mid
        source = dlg.msgs[dlg.at(mid)]["content"]
        result = await ip.run_cell_async(source, transformed_cell=ip.transform_cell(source))
        dlg.current = None
        ip.events.trigger("post_run_cell", result)
        while rt._tasks:
            await asyncio.gather(*rt._tasks)
        return result.result

    def output(mid: str) -> dict:
        return json.loads(dlg.msgs[dlg.at(mid)]["output"])[0]

    async def session() -> None:
        call = dlg.add(cells[0])
        await run(call)
        assert dlg.texts() == [cells[0], "#### ↳ `$ml.softmax(logits)`", "", "#### ↰ `$ml.softmax(logits)`"] and ip.user_ns["logits"] == [2.0, 1.0, 0.0]
        dlg.msgs[2]["content"] = cells[1]
        await run(dlg.msgs[2]["id"])
        assert dlg.texts() == [cells[0]] and output(call)["data"]["text/plain"] == results[0]
        assert (ws / "notebooks" / "ml" / "softmax.ipynb").is_file() and "def softmax(logits):" in (ws / "src" / "ml" / "softmax.py").read_text(encoding="utf-8")

        call = dlg.add(cells[2])
        await run(call)
        inner = dlg.msgs[3]["id"]
        assert dlg.texts()[3:4] == [cells[1]] and len(dlg.msgs) == 5 and ip.user_ns["logits"] == [1000.0, 1001.0]
        traceback = re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(output(inner)["traceback"]))
        assert traceback.split("\n", 1)[1] == results[1]
        dlg.msgs[3]["content"] = cells[3]
        await run(inner)
        assert dlg.texts() == [cells[0], cells[2]] and output(call)["data"]["text/plain"] == results[2] and not rt.frames
        assert repr(await run(dlg.add(cells[4]))) == results[3]
        assert f"\n{module}\n" in (ws / "src" / "ml" / "softmax.py").read_text(encoding="utf-8")

    try:
        asyncio.run(session())
    finally:
        _drop_shell(ws, ("ml",))


def test_notebook_without_signature(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A notebook from litlib 0.3 has no signature: calling it says what is missing, and `$!` with named inputs opens it and adds it."""
    import asyncio

    import litlib
    from litlib.nb.read_nb import read_nb
    from litlib.nb.save_nb import save_nb

    ip, ws = _real_shell(tmp_path, monkeypatch)
    nb = ws / "notebooks" / "old" / "scale.ipynb"
    save_nb([
        {"msg_type": "prompt", "content": "help me build this please", "output": "Sure."},
        {"msg_type": "note", "content": "Scale a list of numbers."},
        {"msg_type": "code", "content": "#| export\nout = [x * factor for x in xs]", "exported": 1},
        {"msg_type": "code", "content": "%return out -> list[float]"},
    ], nb)
    before = nb.read_bytes()
    dlg = _FakeDialog()
    rt = litlib.load_ipython_extension(ip, ws, dh=dlg)

    async def run(mid: str) -> object:
        dlg.current = mid
        source = dlg.msgs[dlg.at(mid)]["content"]
        result = await ip.run_cell_async(source, transformed_cell=ip.transform_cell(source))
        dlg.current = None
        ip.events.trigger("post_run_cell", result)
        while rt._tasks:
            await asyncio.gather(*rt._tasks)
        return result

    async def session() -> None:
        result = await run(dlg.add("$old.scale([1.0], factor=3.0)"))
        assert "old.scale: no backticked signature. Its first cell has to be a note that starts with the inputs, such as `(x, y=1)`" in str(result.error_in_exec)
        result = await run(dlg.add("$!old.scale([1.0], factor=3.0)"))
        assert "no signature yet, so every input needs a name: argument 1 ([1.0]) has none" in str(result.error_in_exec)
        assert not rt.frames and nb.read_bytes() == before

        await run(dlg.add("$!old.scale(xs=[1.0], factor=3.0)"))
        assert len(rt.frames) == 1
        last = next(m for m in dlg.msgs if m["content"].startswith("%return"))
        last["content"] = "%return --rerun out"
        result = await run(last["id"])
        assert result.success and not rt.frames
        assert read_nb(nb)[0] == {"msg_type": "note", "content": "`(xs, factor)`"}
        assert (await run(dlg.add("$old.scale([1.0, 2.0], 2)"))).result == [2.0, 4.0]

    try:
        asyncio.run(session())
    finally:
        _drop_shell(ws, ("old",))


def test_crash_site_inner_scopes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A crash inside a generator, a lambda or an inner function still has the variables of the function around it."""
    import importlib

    from litlib.core._crash_site import _crash_site

    src = tmp_path / "src" / "crash_ws"
    src.mkdir(parents=True)
    bodies = {
        "gen": "def gen(xs, k):\n    top = k * 2\n    return sum(1 / (x - top) for x in xs)\n",
        "shadow": "def shadow(x):\n    return sum(1 / x for x in x)\n",
        "fact": "def fact(n):\n    if n:\n        return fact(n - 1)\n    return sum(1 / i for i in [n])\n",
        "use": "def use(f):\n    secret = 1\n    return f(0)\n",
        "deep": "from crash_ws.use import use\n\ndef deep(a):\n    def inner(b):\n        return use(lambda c: 1 / c)\n    return inner(a + 1)\n",
    }
    for name, body in bodies.items():
        (src / f"{name}.py").write_text(body, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path / "src"))

    def names(name: str, *args: object) -> dict:
        with pytest.raises(ZeroDivisionError) as err:
            getattr(importlib.import_module(f"crash_ws.{name}"), name)(*args)
        call_name, line, found = _crash_site(err.value, tmp_path)
        assert call_name == f"crash_ws.{name}" and "1 / " in line
        return found

    assert names("gen", [1, 4], 2) == {"xs": [1, 4], "k": 2, "top": 4, "x": 4}
    assert names("shadow", [0]) == {"x": [0]}  # the input, not the generator's own `x`
    assert names("fact", 2) == {"n": 0, "i": 0}  # the innermost call, not the ones that led to it
    deep = names("deep", 5)
    assert (deep["a"], deep["b"], deep["c"]) == (5, 6, 0) and "secret" not in deep
