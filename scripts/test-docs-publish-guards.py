#!/usr/bin/env python3
"""Exercise the actual docs shell steps without deploying (requires PyYAML)."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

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
        self.env = {**os.environ, "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}"}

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

    def test_restore_local_images_from_main(self):
        def git(*args):
            subprocess.run(["git", *args], cwd=self.root, check=True)

        git("init")
        folder = "notebooks/Kepler/"
        source = self.write(folder + "plots/a b.png", "original")
        self.write(folder + "keep.png", "source")
        self.write(folder + "unused.png", "unused")
        git("add", "notebooks")
        git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-m", "images")
        git("update-ref", "refs/remotes/origin/main", "HEAD")
        source.unlink()  # gh-storage lacks this image
        output = "_build/html/" + folder
        existing = self.write(output + "keep.png", "generated")
        page = self.write(output + "index.html", """
            <img src="./plots/a%20b.png?v=1#plot"/>
            <img src="keep.png"><img src="missing.png">
            <img src="https://example.org/external.png"><img src="data:image/png;base64,AAAA">
            <img src="../../../escape.png">
        """)
        result = self.run_step("Restore local notebook images before publishing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((page.parent / "plots/a b.png").read_text(), "original")
        self.assertEqual(existing.read_text(), "generated")
        self.assertFalse((page.parent / "unused.png").exists())
        self.assertIn("missing.png", result.stdout)
        self.assertEqual(result.stdout.count("::warning::"), 1)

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
        self.assertIs(jobs["run_html_a11y_scanner"]["with"]["dry_run"], True)

    def test_tracker_creates_once_and_updates_the_same_issue(self):
        jobs = {step.get("name"): step for step in JOBS["a11y-html-check"]["steps"]}
        runner = jobs["Update one HTML accessibility tracking issue"]["run"]
        report = self.write("results.json", json.dumps([
            {"issue": {"state": "open"}, "findings": [
                {"url": "https://example.test/page.html", "ruleId": "image-alt"}]},
            {"issue": {"state": "closed"}, "findings": [
                {"url": "https://example.test/page.html", "ruleId": "color-contrast"}]},
        ]))
        existing = self.write("existing.json", "[[]]")
        writes = self.write("writes.txt", "")
        self.stub("gh", """if [[ "$*" == *"--paginate"* ]]; then
    cat "$TRACKERS"
else
    printf '%s\n' "$*" >> "$WRITES"
    printf '{"number":17}\n'
fi
""")
        env = {**self.env, "SCANNER_RESULTS": str(report), "TRACKERS": str(existing),
               "WRITES": str(writes), "GITHUB_REPOSITORY": "example/book",
               "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "42",
               "GITHUB_OUTPUT": str(self.write("tracker-output", "")),
               "SCANNED_URLS": "https://example.test/page.html"}
        def run_tracker():
            result = subprocess.run(["bash", "-e", "-c", runner], env=env,
                                    cwd=self.root, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        run_tracker()
        self.assertIn("--method POST repos/example/book/issues", writes.read_text())
        self.assertIn("image-alt", writes.read_text())
        self.assertIn("color-contrast", writes.read_text())
        writes.write_text("")
        existing.write_text(json.dumps([[{"number": 17, "title": "HTML accessibility scan tracker",
            "body": "<!-- notebook-ci:html-accessibility-tracker:v1 -->"}]]))
        run_tracker()
        self.assertIn("--method PATCH repos/example/book/issues/17", writes.read_text())
        self.assertNotIn("--method POST", writes.read_text())


BASE = "repos/example/book"
ISSUE = BASE+"/issues/17"
with patch.dict(os.environ, GITHUB_REPOSITORY="example/book", TRACKER_NUMBER="17",
                FINDINGS_BATCH="b"*64):
    from types import ModuleType
    assign = ModuleType("assign")
    step = next(s for s in JOBS["a11y-html-check"]["steps"]
                if s.get("name") == "Assign one consolidated accessibility tracker to Copilot")
    code = step["run"].split("\n", 1)[1].rsplit("\nPYTHON", 1)[0]
    exec(compile(code, "<copilot-assign-step>", "exec"), assign.__dict__)


class Guard(unittest.TestCase):
    def setUp(self):
        self.issue = dict(state="open", body=assign.marker, assignees=[])
        self.prs = []
        self.calls = []
        self.network_failure = False
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, GH_TOKEN="stub", GITHUB_SERVER_URL="https://github.com").start()
        patch.object(assign, "api", self.api).start()

    def api(self, path, *, method="GET", data=None, paginate=False):
        self.calls.append((method, path))
        if path == ISSUE and method == "GET":
            return self.issue
        if path == ISSUE and method == "PATCH":
            self.issue.update(data)
            return self.issue
        if path.startswith(BASE + "/pulls?") and paginate:
            return [self.prs]
        if path == BASE:
            return {"default_branch": "main"}
        if path == ISSUE + "/assignees":
            self.assertIn(assign.assignment_marker, self.issue["body"])
            self.assertEqual(data["assignees"], [assign.agent])
            self.assertEqual(data["agent_assignment"]["target_repo"], "example/book")
            if self.network_failure:
                raise TimeoutError()
            self.issue["assignees"] = [{"login": "Copilot", "id": 198982749, "type": "Bot"}]
            return self.issue
        self.fail(f"Unexpected API operation: {method} {path}")

    def posts(self):
        return self.calls.count(("POST", ISSUE+"/assignees"))

    def test_two_runs_issue_one_assignment(self):
        assign.main()
        assign.main()
        self.assertEqual(self.posts(), 1)

    def test_unconfirmed_assignment_is_not_retried(self):
        self.network_failure = True
        with self.assertRaises(TimeoutError):
            assign.main()
        self.network_failure = False
        assign.main()
        self.assertEqual(self.posts(), 1)

    def test_linking_delay_has_no_effect(self):
        self.issue["body"] += "\n"+assign.assignment_marker+"b"*64+" -->"
        assign.main()
        self.assertEqual(self.posts(), 0)

    def test_a_human_with_a_similar_name_is_not_the_agent(self):
        self.assertFalse(assign.is_copilot({"login": "Copilot", "type": "User"}))

    def test_open_copilot_pr_blocks_assignment(self):
        self.prs.append({"user": {"login": "Copilot", "id": 198982749, "type": "Bot"}, "head": {"ref": "copilot/fix"}})
        assign.main()
        self.assertEqual(self.posts(), 0)

    def test_closed_tracker_is_not_assigned(self):
        self.issue["state"] = "closed"
        assign.main()
        self.assertEqual(self.posts(), 0)

    def test_missing_secret_makes_no_calls(self):
        with patch.dict(os.environ, GH_TOKEN=""), self.assertRaises(SystemExit):
            assign.main()
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
