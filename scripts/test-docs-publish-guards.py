#!/usr/bin/env python3
"""Exercise the actual docs shell steps without deploying (requires PyYAML)."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/notebook-ci-unified.yml"
JOBS = yaml.safe_load(WORKFLOW.read_text())["jobs"]
STEPS = {step.get("name"): step for step in JOBS["build-documentation"]["steps"]}
DEPRECATION_CHECK = next(
    step["run"] for step in JOBS["process-notebooks"]["steps"]
    if step.get("id") == "deprecation-check"
)


class DocsPublishGuards(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.stub("micromamba", ":")
        self.env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}"}

    def write(self, path, content):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
        return file

    def stub(self, command, body):
        self.write(f"bin/{command}", f"#!/usr/bin/env bash\n{body}\n").chmod(0o755)

    def run_step(self, name):
        return subprocess.run(
            ["bash", "-e", "-c", STEPS[name]["run"]], env=self.env, cwd=self.root,
            text=True, capture_output=True,
        )

    def test_book_failure_is_not_hidden_by_tee(self):
        self.stub(
            "jupyter-book",
            'if [[ "$1" == build ]]; then echo build-failed; exit 23; fi',
        )
        result = self.run_step("Build JupyterBook documentation")
        self.assertEqual(result.returncode, 23, result.stdout + result.stderr)
        self.assertIn("build-failed", (self.root / "build.log").read_text())

    def test_guard_checks_nested_toc_source_and_output(self):
        self.write("_toc.yml", """\
format: jb-book
root: README
parts:
- caption: Examples
  chapters:
  - file: notes/guide
    sections:
    - file: notes/demo.ipynb
    - url: https://example.org/related
""")
        self.write("README.md", "Root")
        self.write("notes/guide.md", "Guide")
        self.write("_build/html/README.html", "Root HTML")
        self.write("_build/html/notes/guide.html", "Guide HTML")
        step = "Verify table of contents before publishing"
        result = self.run_step(step)
        self.assertEqual(result.returncode, 1)
        self.assertIn("TOC source: notes/demo.ipynb", result.stdout)
        self.assertIn("TOC output: _build/html/notes/demo.html", result.stdout)

        # A deprecated notebook listed in the TOC is still expected to render.
        self.write("notes/demo.ipynb", '{"metadata":{"deprecated":{"status":"deprecated"}}}')
        self.write("_build/html/notes/demo.html", "Deprecated notebook HTML")
        result = self.run_step(step)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


    def check_deprecation(self, notebook):
        source = self.write("notes/with space.ipynb", json.dumps(notebook))
        output = self.write("github-output", "")
        env = {**self.env, "NOTEBOOK_PATH": str(source), "GITHUB_OUTPUT": str(output)}
        result = subprocess.run(
            ["bash", "-e", "-c", DEPRECATION_CHECK], env=env, cwd=self.root,
            text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return output.read_text()

    def test_content_and_cell_tags_do_not_deprecate_notebook(self):
        notebook = {
            "cells": [
                {"cell_type": "code", "source": ["# This API is deprecated"]},
                {"cell_type": "markdown", "source": ["# DEPRECATION notes"],
                 "metadata": {"tags": ["deprecated"]}},
            ],
            "metadata": {},
        }
        self.assertEqual(self.check_deprecation(notebook), "deprecated=false\n")

    def test_legacy_date_and_structured_metadata_deprecate_notebook(self):
        for value in ("2026-12-31", {"status": "deprecated", "date": "2026-12-31"}):
            with self.subTest(value=value):
                notebook = {"cells": [], "metadata": {"deprecated": value}}
                self.assertEqual(self.check_deprecation(notebook), "deprecated=true\n")

    def test_accessibility_scan_excludes_assets_and_never_assigns_copilot(self):
        jobs = {step.get("id"): step for step in JOBS["a11y-html-check"]["steps"]}
        items = ("README.html", "notebooks/demo.html", "index.html",
                 "_static/webpack-macros.html", "_downloads/chart.html", "notes.md")
        for item in items:
            self.write(item, "fixture")
        self.write("index.html", '<meta http-equiv="refresh" content="0; url=README.html">')
        output = self.write("github-output", "")
        env = {**self.env, "CHANGED_FILES": " ".join((*items, "deleted.html", items[0])),
               "PAGES_REPOSITORY": "roman_notebooks", "GITHUB_OUTPUT": str(output)}
        result = subprocess.run(
            ["bash", "-e", "-c", jobs["make-html-list"]["run"]], env=env, cwd=self.root,
            text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(output.read_text().splitlines(), [
            "html_files<<EOF",
            "https://spacetelescope.github.io/roman_notebooks/README.html",
            "https://spacetelescope.github.io/roman_notebooks/notebooks/demo.html",
            "EOF",
        ])
        self.assertIs(jobs["run_html_a11y_scanner"]["with"]["skip_copilot_assignment"], True)
        self.assertIs(jobs["run_html_a11y_scanner"]["with"]["dry_run"], False)


if __name__ == "__main__":
    unittest.main()
