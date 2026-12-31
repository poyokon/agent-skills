"""Exercise the installer against private, disposable home directories."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_skills import install

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"
NAMES = {doc.parent.name for doc in SKILLS.glob("*/SKILL.md")}


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "home"
        self.legacy = self.home / ".agents/skills"
        self.codex = self.home / ".codex/plugins/poyokon"
        self.claude = self.home / ".claude/plugins/poyokon"
        self.gemini = self.home / ".gemini/config/skills"

    def cli(self, *args, success=True):
        result = subprocess.run(
            [sys.executable, "-IBS", install.__file__, "--home", self.home, *args],
            cwd=self.base,
            env={"HOME": str(self.base), "PATH": os.environ["PATH"]},
            text=True,
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr)
        return result.stdout if success else result.stderr

    def snapshot(self):
        return {
            p.relative_to(self.home): p.read_bytes()
            for p in self.home.rglob("*")
            if p.is_file()
        }

    def test_all_targets_are_independent_and_repeatable(self):
        self.assertEqual(set(install.NAMES), NAMES)
        preview = self.cli("--target", "all", "--dry-run")
        self.assertFalse(self.home.exists())
        self.assertEqual(self.cli("--target", "all"), preview)
        self.assertFalse(any(p.is_symlink() for p in self.home.rglob("*")))
        self.assertEqual(len(list(self.home.rglob("SKILL.md"))), 45)
        self.assertFalse(self.legacy.exists())
        for client, root in (("codex", self.codex), ("claude", self.claude)):
            manifests = list(root.rglob("plugin.json"))
            self.assertEqual(manifests, [root / f".{client}-plugin/plugin.json"])
            manifest = json.loads(manifests[0].read_text())
            self.assertEqual(manifest["name"], "poyokon")
            skills = root / manifest["skills"]
            self.assertEqual({p.name for p in skills.iterdir()}, NAMES)
            for name in NAMES:
                self.assertEqual(
                    (skills / name / "SKILL.md").read_bytes(),
                    (SKILLS / name / "SKILL.md").read_bytes(),
                )
        self.assertEqual(
            {p.name for p in self.gemini.iterdir()},
            {"poyokon-" + name for name in NAMES},
        )
        for name in NAMES:
            folder = self.gemini / f"poyokon-{name}"
            text = (folder / "SKILL.md").read_text()
            self.assertIn(
                f"name: poyokon-{name}", text.split("---\n", 2)[1].splitlines()
            )
            self.assertNotIn("poyokon-poyokon-", text)
            self.assertIn(
                f"$poyokon-{name}", (folder / "agents/openai.yaml").read_text()
            )
            for other in (
                "github-create-empty-repo",
                "github-harden-existing-repo",
                "gitea-release",
                "gitea-merge",
            ):
                if other != name and other in (SKILLS / name / "SKILL.md").read_text():
                    self.assertIn(f"poyokon-{other}", text)
                    self.assertNotIn(f"${other}", text)
        for script in self.home.rglob("scripts/*.py"):
            result = subprocess.run(
                [sys.executable, "-IBS", script, "--help"],
                cwd=self.base,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
        original = self.snapshot()
        (self.codex / "stale").touch()
        self.cli()
        self.assertEqual(self.snapshot(), original)
        self.cli("--uninstall", "--dry-run")
        self.assertEqual(self.snapshot(), original)
        self.cli("--target", "claude", "--uninstall")
        self.assertFalse(self.claude.exists())
        self.assertTrue(self.codex.exists())
        self.assertTrue(self.gemini.exists())
        self.cli("--uninstall")
        self.assertEqual(self.snapshot(), {})
        self.assertEqual(self.cli("--uninstall"), "")

    def test_single_targets_and_unrelated_neighbors(self):
        for target, path in (
            ("codex", self.codex),
            ("claude", self.claude),
            ("antigravity", self.gemini),
        ):
            self.cli("--target", target)
            self.assertEqual(len(list(self.home.rglob("SKILL.md"))), 15)
            neighbor = path.parent / "private"
            neighbor.mkdir()
            self.cli("--target", target, "--uninstall")
            self.assertTrue(neighbor.exists())
            self.assertFalse(list(self.home.rglob("SKILL.md")))

    def test_clean_only_known_legacy_copies(self):
        for name in NAMES:
            shutil.copytree(SKILLS / name, self.legacy / name)
        for alias, name in install.ALIASES.items():
            doc = shutil.copytree(SKILLS / name, self.legacy / alias) / "SKILL.md"
            text = doc.read_text()
            for old, new in install.ALIASES.items():
                text = text.replace(new, old)
            doc.write_text(text)
        for private in (
            "third-party",
            "private",
            "poyokon-code-review",
            "code-review-extra",
        ):
            (self.legacy / private).mkdir()
        original = self.snapshot()
        args = ("--target", "codex", "--clean-legacy")
        preview = self.cli(*args, "--dry-run")
        self.assertEqual(preview.count("Clean legacy:"), 17)
        self.assertEqual(self.snapshot(), original)
        self.assertEqual(self.cli(*args), preview)
        self.assertEqual(
            {p.name for p in self.legacy.iterdir()},
            {"third-party", "private", "poyokon-code-review", "code-review-extra"},
        )
        self.assertNotIn("Clean legacy:", self.cli(*args))

    def test_private_collisions_and_links_are_preserved(self):
        external = shutil.copytree(SKILLS / "public-text", self.base / "other")
        self.legacy.mkdir(parents=True)
        (self.legacy / "public-text").symlink_to(external, target_is_directory=True)
        private = self.legacy / "code-review"
        private.mkdir()
        (private / "SKILL.md").write_text(
            "---\nname: code-review\ndescription: Private\n---\n"
        )
        modified = shutil.copytree(SKILLS / "credentials", self.legacy / "credentials")
        (modified / "notes").write_text("private")
        fork = shutil.copytree(SKILLS / "project-goals", self.legacy / "project-goals")
        doc = fork / "SKILL.md"
        doc.write_text(
            doc.read_text().partition("\n---\n")[0] + "\n---\nPrivate replacement\n"
        )
        customized = shutil.copytree(
            SKILLS / "development-workflow", self.legacy / "development-workflow"
        )
        (customized / "references/invariants.md").write_text("private")
        original = self.snapshot()
        output = self.cli("--clean-legacy", "--uninstall")
        self.assertEqual(output.count("Preserve unrecognized:"), 5)
        self.assertEqual(self.snapshot(), original)
        self.assertTrue((external / "SKILL.md").exists())
        self.assertTrue((self.legacy / "public-text").is_symlink())

    def legacy_script_link(self):
        skill = shutil.copytree(SKILLS / "public-text", self.legacy / "public-text")
        script = skill / "scripts/public_text.py"
        target = self.base / "external.py"
        script.rename(target)
        script.symlink_to(target)
        return script, target

    def test_matching_script_link_cleans_only_the_skill(self):
        script, target = self.legacy_script_link()
        original = target.read_bytes()
        args = ("--uninstall", "--clean-legacy")
        preview = self.cli(*args, "--dry-run")
        self.assertIn("Clean legacy:", preview)
        self.assertTrue(script.is_symlink())
        self.assertEqual(self.cli(*args), preview)
        self.assertFalse(script.parents[1].exists())
        self.assertEqual(target.read_bytes(), original)

    def test_link_to_trusted_historical_script(self):
        skill = shutil.copytree(
            SKILLS / "github-app-review", self.legacy / "github-app-review"
        )
        target = self.base / "old.py"
        target.write_bytes(b"historical script")
        relative = "scripts/test_gh_app_review.py"
        (skill / relative).symlink_to(target)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        with patch.dict(install.LEGACY_APP_SHA256, {relative: digest}):
            self.assertTrue(install.legacy_matches(skill))
            target.write_bytes(b"customized")
            self.assertFalse(install.legacy_matches(skill))

    def test_unsafe_script_links_preserve_skill_and_external_target(self):
        script, target = self.legacy_script_link()
        target.write_bytes(b"customized")
        for kind in ("customized", "missing", "directory", "loop", "fifo"):
            with self.subTest(kind=kind):
                if kind == "missing":
                    target.unlink()
                elif kind == "directory":
                    target.mkdir()
                elif kind == "loop":
                    target.rmdir()
                    target.symlink_to(script)
                elif kind == "fifo":
                    target.unlink()
                    os.mkfifo(target)
                args = ("--uninstall", "--clean-legacy")
                preview = self.cli(*args, "--dry-run")
                self.assertIn("Preserve unrecognized:", preview)
                self.assertEqual(self.cli(*args), preview)
                self.assertEqual(script.readlink(), target)
                self.assertTrue((script.parents[1] / "SKILL.md").is_file())
                if kind == "customized":
                    self.assertEqual(target.read_bytes(), b"customized")
                elif kind == "missing":
                    self.assertFalse(target.exists())
                else:
                    self.assertTrue(os.path.lexists(target))

    def test_unreadable_script_link_is_preserved(self):
        script, target = self.legacy_script_link()
        read = Path.read_bytes

        def deny_script(path):
            if path == script:
                raise PermissionError("unreadable script")
            return read(path)

        with patch.object(Path, "read_bytes", deny_script):
            self.assertFalse(install.legacy_matches(script.parents[1]))
        self.assertEqual(script.readlink(), target)
        self.assertTrue(target.is_file())

    def test_script_target_changed_after_preflight_aborts_cleanup(self):
        script, target = self.legacy_script_link()

        def change_target(*args):
            target.write_bytes(b"changed after preflight")

        with (
            patch.object(install, "install", change_target),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()) as err,
        ):
            code = install.main(
                ["--home", str(self.home), "--target", "codex", "--clean-legacy"]
            )
        self.assertEqual(code, 1)
        self.assertIn("Legacy skill changed", err.getvalue())
        self.assertEqual(script.readlink(), target)
        self.assertEqual(target.read_bytes(), b"changed after preflight")

    def test_preflight_rejects_unowned_or_redirected_paths(self):
        self.claude.mkdir(parents=True)
        self.cli(success=False)
        self.assertFalse(self.codex.exists())
        self.cli("--uninstall", success=False)
        self.assertTrue(self.claude.exists())
        self.claude.rmdir()
        outside = self.base / "outside"
        outside.mkdir()
        for path in (self.home / ".agents", self.home / ".gemini", self.claude):
            path.symlink_to(outside, target_is_directory=True)
            self.cli("--clean-legacy", success=False)
            self.assertFalse(self.codex.exists())
            self.assertEqual(list(outside.iterdir()), [])
            path.unlink()

    def test_failed_swap_restores_existing_install_before_cleanup(self):
        self.cli("--target", "codex")
        shutil.copytree(SKILLS / "code-review", self.legacy / "code-review")
        before = self.snapshot()
        rename = Path.rename

        def fail_once(path, dest):
            if path.name == "new":
                raise OSError("simulated swap failure")
            return rename(path, dest)

        with patch.object(Path, "rename", fail_once), self.assertRaises(OSError):
            install.install(self.home, self.codex, "codex", None, "codex/poyokon\n")
        self.assertEqual(before, self.snapshot())
