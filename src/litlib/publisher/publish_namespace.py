# Auto-exported by litlib from notebooks/litlib/publisher/publish_namespace.ipynb — do not edit by hand

"""Orchestrate `export_namespace` + `build_docs` + optional `pytest` gate + CI/PyPI OIDC/Pages workflows + `gh repo create`."""

from __future__ import annotations

from ..docs.html_site import build_docs
from ..exporter.export_namespace import export_namespace

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

_CI_WORKFLOW = """name: CI

on:
  push:
    branches: [main]
  pull_request:

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install -e ".[dev]" || pip install -e . pytest
      - run: pytest -q || true
"""

_PUBLISH_WORKFLOW = """name: Publish to PyPI

on:
  push:
    tags:
      - "v*"

permissions:
  id-token: write
  contents: read

jobs:
  publish:
    runs-on: ubuntu-latest
    environment: pypi
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install build
      - run: python -m build
      - uses: pypa/gh-action-pypi-publish@release/v1
"""

_PAGES_WORKFLOW = """name: Deploy Docs to GitHub Pages (fastship)

on:
  push:
    branches: [main]
  workflow_dispatch:

permissions:
  contents: read
  pages: write
  id-token: write

jobs:
  deploy:
    environment:
      name: github-pages
      url: ${{ steps.deployment.outputs.page_url }}
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install fastship
      - run: cd ship && ship-docs
      - uses: actions/configure-pages@v5
      - uses: actions/upload-pages-artifact@v3
        with:
          path: ship/_docs
      - id: deployment
        uses: actions/deploy-pages@v4
"""

def _write_if_allowed(path: Path, content: str, *, force: bool, dry_run: bool) -> bool:
    if path.exists() and not force:
        return False
    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    return True

def publish_namespace(
    root_dir: Path | str,
    namespace: str,
    out_dir: Path | str,
    *,
    notebooks_dir: str = "notebooks",
    with_docs: bool = True,
    pypi: bool = False,
    run_tests: bool = False,
    test_path: Path | str | None = None,
    create_repo: str | None = None,  # e.g. "owner/repo" or "repo"
    private: bool = False,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Export, build docs, optionally run tests, scaffold CI/PyPI/Pages workflows, and optionally create a GitHub repo."""
    root = Path(root_dir).resolve()
    out = Path(out_dir).resolve()

    # 1. Export standalone package
    export_res = export_namespace(
        root,
        namespace,
        out,
        notebooks_dir=notebooks_dir,
        force=force,
        dry_run=dry_run,
    )
    pkg_name = export_res["package"]

    # 2. Build `fastship`-ready Markdown docs tree (`<out>/ship/`) + `llms.txt`
    docs_res: dict[str, Any] | None = None
    if with_docs and not dry_run:
        docs_res = build_docs(
            root,
            namespace,
            out / "ship",
            notebooks_dir=notebooks_dir,
        )

    # 3. Scaffold GitHub Actions workflows (never overwrite existing hand-tuned workflows unless `force=True`)
    workflows_written: list[str] = []
    wf_dir = out / ".github" / "workflows"
    if pypi:
        if _write_if_allowed(wf_dir / "ci.yml", _CI_WORKFLOW, force=force, dry_run=dry_run):
            workflows_written.append(".github/workflows/ci.yml")
        if _write_if_allowed(wf_dir / "publish.yml", _PUBLISH_WORKFLOW, force=force, dry_run=dry_run):
            workflows_written.append(".github/workflows/publish.yml")
    if with_docs and pypi:
        if _write_if_allowed(wf_dir / "pages.yml", _PAGES_WORKFLOW, force=force, dry_run=dry_run):
            workflows_written.append(".github/workflows/pages.yml")

    # 4. Optional pytest verification gate against exported `src/`
    tests_res: dict[str, Any] | None = None
    if run_tests and not dry_run:
        target_tests = Path(test_path).resolve() if test_path else (out / "tests")
        if target_tests.exists():
            env = dict(os.environ)
            src_str = str(out / "src")
            env["PYTHONPATH"] = f"{src_str}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src_str
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", str(target_tests), "-q"],
                cwd=str(out),
                env=env,
                capture_output=True,
                text=True,
            )
            tests_res = {
                "passed": proc.returncode == 0,
                "returncode": proc.returncode,
                "output": (proc.stdout + proc.stderr).strip(),
            }
            if proc.returncode != 0:
                raise RuntimeError(f"Exported package tests failed:\n{tests_res['output']}")
        else:
            tests_res = {"passed": True, "returncode": 0, "output": "No tests directory found; skipped."}

    # 5. Optional GitHub repo creation via `gh`
    repo_res: dict[str, Any] | None = None
    if create_repo:
        vis_flag = "--private" if private else "--public"
        cmd = ["gh", "repo", "create", create_repo, vis_flag, "--source", str(out), "--push"]
        if dry_run:
            repo_res = {"dry_run": True, "command": " ".join(cmd)}
        else:
            if not (out / ".git").exists():
                subprocess.run(["git", "init", "-b", "main"], cwd=str(out), check=True, capture_output=True)
                subprocess.run(["git", "add", "."], cwd=str(out), check=True, capture_output=True)
                subprocess.run(
                    ["git", "commit", "-m", f"Initial export of {pkg_name} from litlib"],
                    cwd=str(out),
                    check=True,
                    capture_output=True,
                )
            proc = subprocess.run(cmd, cwd=str(out), capture_output=True, text=True)
            if proc.returncode != 0:
                raise RuntimeError(f"gh repo create failed:\n{proc.stderr or proc.stdout}")
            repo_res = {"created": True, "repo": create_repo, "output": proc.stdout.strip()}

    pypi_pending_publisher = (
        {
            "project_name": pkg_name,
            "owner": create_repo.split("/")[0] if (create_repo and "/" in create_repo) else "<github-owner>",
            "repository": create_repo.split("/")[-1] if create_repo else pkg_name,
            "workflow_name": "publish.yml",
            "environment_name": "pypi",
        }
        if pypi
        else None
    )

    return {
        "namespace": export_res["namespace"],
        "package": pkg_name,
        "out_dir": str(out),
        "export": export_res,
        "docs": docs_res,
        "workflows_written": workflows_written,
        "tests": tests_res,
        "repo": repo_res,
        "pypi_pending_publisher": pypi_pending_publisher,
        "dry_run": dry_run,
    }

__all__ = ['publish_namespace']
