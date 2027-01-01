"""Package layout, CLI entrypoints, standalone execution, and shell strictness tests."""

from __future__ import annotations

import importlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = ROOT / "src"
PKG_ROOT = SRC_ROOT / "agent_skills"
GITEA_CLI_MODULES = ("merge.py", "release.py", "review.py")
CLI_MODULES = (
    *GITEA_CLI_MODULES,
    "public_text.py",
    "frontend_design.py",
    "gh_app_review.py",
    "install.py",
)
SKILL_ENTRYPOINTS = {
    "frontend-design": "frontend_design.py",
    "github-app-review": "gh_app_review.py",
    "gitea-merge": "merge.py",
    "gitea-release": "release.py",
    "gitea-review": "review.py",
    "public-text": "public_text.py",
}
SKILLS = ROOT / "skills"


class PackageLayoutTests(unittest.TestCase):
    def test_pyproject_scripts_resolve_to_callable_entrypoints(self) -> None:
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        scripts = pyproject["project"]["scripts"]
        self.assertEqual(
            scripts,
            {
                "frontend-design": "agent_skills.frontend_design:main",
                "github-app-review": "agent_skills.gh_app_review:main",
                "poyokon-install": "agent_skills.install:main",
                "gitea-merge": "agent_skills.merge:main",
                "gitea-release": "agent_skills.release:main",
                "gitea-review": "agent_skills.review:main",
                "public-text": "agent_skills.public_text:main",
            },
        )
        added = False
        if str(SRC_ROOT) not in sys.path:
            sys.path.insert(0, str(SRC_ROOT))
            added = True
        try:
            for target in scripts.values():
                mod_name, func_name = target.split(":", 1)
                mod = importlib.import_module(mod_name)
                self.assertTrue(callable(getattr(mod, func_name)))
        finally:
            if added:
                sys.path.remove(str(SRC_ROOT))

    def test_cli_modules_are_executable_with_python3_shebang(self) -> None:
        for name in CLI_MODULES:
            script = PKG_ROOT / name
            with self.subTest(script=script.relative_to(ROOT)):
                self.assertTrue(script.is_file())
                self.assertEqual(
                    script.read_text(encoding="utf-8").splitlines()[0],
                    "#!/usr/bin/env python3",
                )
                self.assertTrue(script.stat().st_mode & stat.S_IXUSR)

    def test_cli_modules_start_from_isolated_package_copy(self) -> None:
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env["PYTHONNOUSERSITE"] = "1"
        with tempfile.TemporaryDirectory() as directory:
            isolated_pkg = Path(directory) / "agent_skills"
            shutil.copytree(
                PKG_ROOT,
                isolated_pkg,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            for name in CLI_MODULES:
                with self.subTest(script=name):
                    result = subprocess.run(
                        [sys.executable, str(isolated_pkg / name), "--help"],
                        cwd=directory,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    self.assertEqual(
                        result.returncode, 0, result.stdout + result.stderr
                    )

    def test_plugin_manifests_and_namespaces(self) -> None:
        for client in ("codex", "claude"):
            path = ROOT / f".{client}-plugin/plugin.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["name"], "poyokon")
            self.assertEqual(manifest["skills"], "./skills/")
            self.assertEqual((ROOT / manifest["skills"]).resolve(), SKILLS)
            for field in ("description", "version", "license"):
                self.assertTrue(manifest[field])
            self.assertTrue(manifest["author"]["name"])
        for folder in SKILLS.iterdir():
            if folder.is_dir():
                self.assertRegex(folder.name, r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
                self.assertFalse(folder.name.startswith("poyokon-"))
                for prefix in ("poyokon:", "poyokon-"):
                    self.assertLessEqual(len(prefix + folder.name), 64)

    def test_skill_metadata_matches_directory_and_invocation(self) -> None:
        skills = {p.parent.name for p in SKILLS.glob("*/SKILL.md")}
        expected = set(SKILL_ENTRYPOINTS) | {
            "design-principles",
            "project-goals",
            "empirical-research",
            "organize-workspace",
            "credentials",
            "development-workflow",
            "code-review",
            "github-create-empty-repo",
            "github-harden-existing-repo",
        }
        self.assertEqual(skills, expected)
        self.assertEqual({p.name for p in SKILLS.iterdir() if p.is_dir()}, expected)
        for name in sorted(skills):
            with self.subTest(skill=name):
                folder = SKILLS / name
                doc = (folder / "SKILL.md").read_text(encoding="utf-8")
                start, header, body = doc.split("---\n", 2)
                self.assertEqual(start, "")
                self.assertIn(f"name: {name}", header.splitlines())
                self.assertRegex(header, r"(?m)^description: \S")
                self.assertTrue(body.strip())
                ui = (folder / "agents/openai.yaml").read_text(encoding="utf-8")
                for key in ("display_name", "short_description", "default_prompt"):
                    self.assertRegex(ui, rf'(?m)^  {key}: "[^"\n]+"$')
                self.assertRegex(ui, rf'(?m)^  default_prompt: ".*\${name}\b')

    def test_gitea_skills_run_independently_after_copy(self) -> None:
        for module in GITEA_CLI_MODULES:
            skill = SKILLS / f"gitea-{Path(module).stem}"
            with self.subTest(skill=skill.name), tempfile.TemporaryDirectory() as tmp:
                doc = (skill / "SKILL.md").read_text(encoding="utf-8")
                paths = re.findall(r"scripts/[\w.-]+\.py", doc)
                self.assertEqual(set(paths), {f"scripts/{module}"})
                targets = {
                    module: module,
                    "agent_skills/__init__.py": "__init__.py",
                    "agent_skills/_gitea.py": "_gitea.py",
                }
                if module == "review.py":
                    targets["agent_skills/public_text.py"] = "public_text.py"
                self.assertEqual(
                    {p.name for p in (skill / "scripts").glob("*.py")}, {module}
                )
                for relative, source in targets.items():
                    link = skill / "scripts" / relative
                    self.assertFalse(link.readlink().is_absolute())
                    self.assertEqual(link.resolve(strict=True), PKG_ROOT / source)
                installed = shutil.copytree(skill, Path(tmp) / skill.name)
                script = installed / "scripts" / module
                self.assertTrue(os.access(script, os.X_OK))
                commands = [""]
                if module == "review.py":
                    commands.extend(
                        ["classify", "prepare", "snapshot", "show", "submit"]
                    )
                options = set()
                for command in commands:
                    result = subprocess.run(
                        [
                            sys.executable,
                            "-IS",
                            str(script),
                            *command.split(),
                            "--help",
                        ],
                        cwd=tmp,
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    self.assertEqual(
                        result.returncode, 0, result.stdout + result.stderr
                    )
                    self.assertIn(module, result.stdout)
                    options.update(re.findall(r"--[a-z][a-z0-9-]+", result.stdout))
                self.assertLessEqual(
                    set(re.findall(r"--[a-z][a-z0-9-]+", doc)), options
                )

    def test_github_app_review_runs_independently_after_copy(self) -> None:
        skill = SKILLS / "github-app-review"
        for name in (
            "gh_app_review.py",
            "agent_skills/public_text.py",
            "agent_skills/__init__.py",
        ):
            link = skill / "scripts" / name
            self.assertFalse(link.readlink().is_absolute())
            self.assertEqual(link.resolve(strict=True), PKG_ROOT / link.name)
        with tempfile.TemporaryDirectory() as tmp:
            installed = shutil.copytree(skill, Path(tmp) / skill.name)
            script = installed / "scripts/gh_app_review.py"
            for command in ("", "setup", "status", "list", "submit"):
                result = subprocess.run(
                    [sys.executable, "-IS", str(script), *command.split(), "--help"],
                    cwd=tmp,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("usage:", result.stdout)

    def test_public_text_skill_runs_independently_after_copy(self) -> None:
        skill = SKILLS / "public-text"
        module = "public_text.py"
        doc = (skill / "SKILL.md").read_text(encoding="utf-8")
        paths = re.findall(r"scripts/[\w.-]+\.py", doc)
        self.assertEqual(set(paths), {f"scripts/{module}"})
        scripts_dir = skill / "scripts"
        self.assertEqual([p.name for p in scripts_dir.iterdir()], [module])
        link = scripts_dir / module
        self.assertFalse(link.readlink().is_absolute())
        self.assertEqual(link.resolve(strict=True), PKG_ROOT / module)
        with tempfile.TemporaryDirectory() as tmp:
            installed = shutil.copytree(skill, Path(tmp) / skill.name)
            script = installed / "scripts" / module
            self.assertTrue(os.access(script, os.X_OK))
            result = subprocess.run(
                [sys.executable, "-IS", str(script), "--help"],
                cwd=tmp,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(module, result.stdout)
            options = set(re.findall(r"--[a-z][a-z0-9-]+", result.stdout))
            self.assertLessEqual(set(re.findall(r"--[a-z][a-z0-9-]+", doc)), options)

            clean = Path(tmp) / "clean.txt"
            clean.write_text("fix(ui): align rows\n", encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            env["HOME"] = tmp
            quiet = subprocess.run(
                [
                    sys.executable,
                    "-IS",
                    str(script),
                    "--quiet",
                    "--commit-file",
                    str(clean),
                ],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(quiet.returncode, 0, quiet.stdout + quiet.stderr)
            self.assertEqual(quiet.stdout, "")

            flagged = Path(tmp) / "flagged.txt"
            flagged.write_text("fix: bad\n\nsub-agent review\n", encoding="utf-8")
            failed = subprocess.run(
                [sys.executable, "-IS", str(script), "--commit-file", str(flagged)],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("Commit message, line 3", failed.stderr)

    def test_frontend_design_skill_runs_independently_after_copy(self) -> None:
        skill = SKILLS / "frontend-design"
        module = "frontend_design.py"
        doc = (skill / "SKILL.md").read_text(encoding="utf-8")
        paths = re.findall(r"scripts/[\w.-]+\.py", doc)
        self.assertEqual(set(paths), {f"scripts/{module}"})
        scripts_dir = skill / "scripts"
        self.assertEqual([p.name for p in scripts_dir.iterdir()], [module])
        link = scripts_dir / module
        self.assertFalse(link.readlink().is_absolute())
        self.assertEqual(link.resolve(strict=True), PKG_ROOT / module)
        with tempfile.TemporaryDirectory() as tmp:
            installed = shutil.copytree(skill, Path(tmp) / skill.name)
            script = installed / "scripts" / module
            self.assertTrue(os.access(script, os.X_OK))
            options: set[str] = set()
            for command in ("", "init", "compile", "validate"):
                result = subprocess.run(
                    [sys.executable, "-IS", str(script), *command.split(), "--help"],
                    cwd=tmp,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(module, result.stdout)
                options.update(re.findall(r"--[a-z][a-z0-9-]+", result.stdout))
            self.assertLessEqual(set(re.findall(r"--[a-z][a-z0-9-]+", doc)), options)

            workspace = Path(tmp) / "sample-app"
            workspace.mkdir()
            init_run = subprocess.run(
                [
                    sys.executable,
                    "-IS",
                    str(script),
                    "init",
                    "--dir",
                    str(workspace),
                    "--project",
                    "sample-app",
                    "--platform",
                    "web-modern",
                    "--stack",
                    "web-css",
                ],
                cwd=tmp,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(init_run.returncode, 0, init_run.stdout + init_run.stderr)

            compile_run = subprocess.run(
                [
                    sys.executable,
                    "-IS",
                    str(script),
                    "compile",
                    "--dir",
                    str(workspace),
                    "--components",
                    "button,modal",
                    "--stage",
                    "gate2",
                    "--write",
                ],
                cwd=tmp,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(
                compile_run.returncode, 0, compile_run.stdout + compile_run.stderr
            )

            validate_run = subprocess.run(
                [
                    sys.executable,
                    "-IS",
                    str(script),
                    "validate",
                    "--dir",
                    str(workspace),
                ],
                cwd=tmp,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(
                validate_run.returncode, 0, validate_run.stdout + validate_run.stderr
            )

    def test_readmes_link_to_current_skill_entrypoints(self) -> None:
        for filename in ("README.md", "README.zh-CN.md"):
            doc = (ROOT / filename).read_text(encoding="utf-8")
            for folder in SKILLS.glob("*/SKILL.md"):
                self.assertIn(f"]({folder.relative_to(ROOT).as_posix()})", doc)
            for skill_name, module in SKILL_ENTRYPOINTS.items():
                path = f"skills/{skill_name}/scripts/{module}"
                self.assertIn(f"]({path})", doc)
                self.assertIn(f"](src/agent_skills/{module})", doc)

    def test_legacy_unstructured_artifacts_do_not_reenter(self) -> None:
        for legacy in (
            "version.txt",
            "requirements-dev.txt",
            "scripts/check_workflows.rb",
            "tests/benchmark",
        ):
            with self.subTest(legacy=legacy):
                self.assertFalse((ROOT / legacy).exists())

    def test_shell_scripts_use_bash_strict_mode(self) -> None:
        shell_scripts = sorted(
            path
            for root in (ROOT / "scripts", SRC_ROOT, ROOT / "tests")
            if root.exists()
            for path in root.rglob("*.sh")
            if path.is_file()
        )
        self.assertTrue(shell_scripts, "expected repository shell scripts")
        for script in shell_scripts:
            with self.subTest(script=script.relative_to(ROOT)):
                lines = script.read_text(encoding="utf-8").splitlines()
                self.assertEqual(lines[0], "#!/usr/bin/env bash")
                self.assertIn("set -euo pipefail", lines[:5])
                self.assertTrue(script.stat().st_mode & stat.S_IXUSR)


if __name__ == "__main__":
    unittest.main()
