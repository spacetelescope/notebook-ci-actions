#!/usr/bin/env python3
"""Exercise the actual docs shell steps without deploying (requires PyYAML)."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/notebook-ci-unified.yml"
JOB = yaml.safe_load(WORKFLOW.read_text())["jobs"]["build-documentation"]
STEPS = {step.get("name"): step for step in JOB["steps"]}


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


if __name__ == "__main__":
    unittest.main()
