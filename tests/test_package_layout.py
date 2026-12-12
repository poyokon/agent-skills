"""Package layout, CLI entrypoints, standalone execution, and shell strictness tests."""

from __future__ import annotations

import importlib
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
CLI_MODULES = ("merge.py", "release.py", "review.py")
SKILLS = ROOT / "skills"


class PackageLayoutTests(unittest.TestCase):
    def test_pyproject_scripts_resolve_to_callable_entrypoints(self) -> None:
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        scripts = pyproject["project"]["scripts"]
        self.assertEqual(
            scripts,
            {
                "gitea-merge": "agent_skills.merge:main",
                "gitea-release": "agent_skills.release:main",
                "gitea-review": "agent_skills.review:main",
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

    def test_skill_metadata_matches_directory_and_invocation(self) -> None:
        skills = {p.parent.name for p in SKILLS.glob("*/SKILL.md")}
        expected = {f"gitea-{Path(module).stem}" for module in CLI_MODULES}
        self.assertLessEqual(expected | {"organize-workspace"}, skills)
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
        for module in CLI_MODULES:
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

    def test_readmes_link_to_current_skill_entrypoints(self) -> None:
        for filename in ("README.md", "README.zh-CN.md"):
            doc = (ROOT / filename).read_text(encoding="utf-8")
            for folder in SKILLS.glob("*/SKILL.md"):
                self.assertIn(f"]({folder.relative_to(ROOT).as_posix()})", doc)
            for module in CLI_MODULES:
                path = f"skills/gitea-{Path(module).stem}/scripts/{module}"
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
