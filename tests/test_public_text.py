"""Exercise the outgoing text checker in a disposable Git repository."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "scripts/check_pr_text.py"
FLAGGED = "Example\nsub-agent private-marker"


class PublicTextTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(
            HOME=str(self.root),
            GIT_CONFIG_NOSYSTEM="1",
            XDG_CONFIG_HOME=str(self.root / ".config"),
        )

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    def git(self, *args):
        return subprocess.check_output(
            ["git", *args], cwd=self.root, env=self.env, text=True
        ).strip()

    def commit(self, message):
        self.git("add", "--all")
        self.git("commit", "--allow-empty", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def history(self):
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        base = self.commit("chore: baseline\n\n" + FLAGGED)
        for name in (
            "skills/example/SKILL.md",
            "skills/example/agents/openai.yaml",
            "src/agent_skills/public_text.py",
            "tests/test_example.py",
            "tests/fixtures/comment.md",
            "README.md",
        ):
            self.write(name, FLAGGED)
        return base, self.commit("feat: add example files")

    def check(self, *args, error=None):
        result = subprocess.run(
            [sys.executable, "-B", str(CHECK), *args],
            cwd=self.root,
            env=self.env,
            text=True,
            capture_output=True,
            timeout=10,
        )
        output = result.stderr + result.stdout
        self.assertNotIn("private-marker", output)
        if error is None:
            self.assertEqual(result.returncode, 0, output)
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)

    def test_only_messages_are_scanned_even_when_files_change(self):
        base, head = self.history()
        self.write("skills/example/SKILL.md", FLAGGED + "\nlocal change")
        self.write("untracked.md", FLAGGED)
        self.check("--commit", "HEAD")
        self.check("--commit", base, error=f"Commit {base[:12]}, line 4")
        draft = self.write("draft.md", "Updated the examples.")
        self.check(
            "--title",
            "feat: 新增示例",
            "--body-file",
            draft,
            "--base",
            base,
            "--head",
            head,
        )

    def test_event_checks_edits_and_every_new_commit_but_no_metadata(self):
        base, head = self.history()
        pr = {
            "title": "chore(main): release 1.0.0",
            "body": None,
            "base": {"sha": base},
            "head": {"sha": head, "ref": "sub-agent"},
        }

        def event():
            return self.write(
                "event.json",
                json.dumps(
                    {"pull_request": pr, "changes": {"body": {"from": FLAGGED}}}
                ),
            )

        self.check("--event", event())
        pr["body"] = FLAGGED
        self.check("--event", event(), error="PR description, line 2")
        pr["body"] = "Updated."
        pr["title"] = "feat: sub-agent private-marker"
        self.check("--event", event(), error="PR title, line 1")
        pr["title"] = "fix: 更新说明"
        first = self.commit("fix: update\n\n" + FLAGGED)
        pr["head"]["sha"] = self.commit("fix: final")
        self.check("--event", event(), error=f"Commit {first[:12]}, line 4")

    def test_explicit_publication_is_checked_regardless_of_filename(self):
        for name in (
            "skills/example/SKILL.md",
            "src/public_text.py",
            "tests/fixture.md",
        ):
            with self.subTest(name=name):
                draft = self.write(name, FLAGGED)
                self.check(
                    "--title",
                    "fix: align rows",
                    "--body-file",
                    draft,
                    error="PR description, line 2",
                )
                self.check("--review-file", draft, error="Review body, line 2")

    def test_only_outgoing_inline_bodies_are_checked(self):
        review = self.write("review.md", "Changes verified.")
        items = [{"path": "tests/sub-agent.py", "diff_hunk": FLAGGED, "body": "OK"}]
        comments = self.write("comments.json", json.dumps(items))
        self.check("--review-file", review, "--comments-file", comments)
        items.append({"path": "skills/example/SKILL.md", "body": FLAGGED})
        self.write("comments.json", json.dumps(items))
        self.check("--comments-file", comments, error="Inline comment 2, line 2")
        self.write("comments.json", '[{"path": "tests/fixture.md"}]')
        self.check("--comments-file", comments, error="invalid body")

    def test_private_terms_apply_to_local_drafts_only(self):
        self.write(".config/git/public-text/terms.txt", "private-marker")
        draft = self.write("draft.md", "PRIVATE-MARKER")
        self.check(
            "--title", "fix: align rows", "--body-file", draft, error="private term"
        )
        self.check("--review-file", draft, error="private term")

    def test_rejects_missing_mixed_or_invalid_inputs(self):
        self.check(error="Select a commit")
        self.check("--commit", "--all", error="expected one argument")
        self.check("--commit", "HEAD", "--body-file", "draft.md", error="together")
        self.check(
            "--event",
            "pr.json",
            "--comments-file",
            "x",
            error="only valid for a review",
        )
        self.check(
            "--title",
            "fix: change",
            "--body-file",
            "body.md",
            "--base",
            "a" * 40,
            error="--base and --head",
        )
