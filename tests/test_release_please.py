"""Release Please and GitHub Actions workflow configuration regression tests."""

from __future__ import annotations

import importlib.util
import json
import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
SEMVER = re.compile(
    r"^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


def load_workflow_checker():
    spec = importlib.util.spec_from_file_location(
        "check_workflows", ROOT / "scripts" / "check_workflows.py"
    )
    if spec is None or spec.loader is None:
        raise ImportError("Unable to load scripts/check_workflows.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReleasePleaseConfigurationTests(unittest.TestCase):
    def test_manifest_matches_pyproject_version(self) -> None:
        manifest = json.loads(
            (ROOT / ".release-please-manifest.json").read_text(encoding="utf-8")
        )
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        version = str(pyproject["project"]["version"]).strip()

        self.assertEqual(manifest, {".": version})
        self.assertRegex(version, SEMVER)
        self.assertFalse((ROOT / "version.txt").exists())

    def test_root_package_uses_hardened_python_release_config(self) -> None:
        config = json.loads(
            (ROOT / "release-please-config.json").read_text(encoding="utf-8")
        )

        self.assertEqual(
            config["packages"]["."],
            {
                "draft": True,
                "include-component-in-tag": False,
                "include-v-in-tag": True,
                "initial-version": "1.0.0",
                "package-name": "agent-skills",
                "release-type": "python",
                "versioning": "default",
            },
        )

    def test_release_workflow_separates_draft_publish_and_pr_jobs(self) -> None:
        workflow = (WORKFLOWS_DIR / "release-please.yml").read_text(encoding="utf-8")

        checker = load_workflow_checker()
        lines = [checker.strip_comment(line) for line in workflow.splitlines()]
        jobs = checker.extract_block(lines, lines.index("jobs:"), 0)
        action = "googleapis/release-please-action"
        refs = []
        for job_name in ("prepare", "release-pr"):
            job_start = f"  {job_name}:"
            self.assertIn(job_start, jobs)
            job = checker.extract_block(jobs, jobs.index(job_start), 2)
            self.assertIn("    steps:", job)
            steps = checker.extract_block(job, job.index("    steps:"), 4)
            uses = [
                checker.unquote(match[1])
                for line in steps
                if (match := re.fullmatch(r"(?:      - |        )uses:\s*(.*)", line))
            ]
            release_refs = [ref for ref in uses if ref.partition("@")[0] == action]
            self.assertEqual(len(release_refs), 1, job_name)
            self.assertIsNotNone(
                checker.PINNED_ACTION.fullmatch(release_refs[0]), job_name
            )
            refs.append(release_refs[0].lower())
        self.assertEqual(
            refs[0], refs[1], "prepare and release-pr must use the same pin"
        )

        self.assertIn("actions/create-github-app-token@", workflow)
        self.assertIn("skip-github-pull-request: true", workflow)
        self.assertIn("skip-github-release: true", workflow)
        self.assertIn("--draft=false", workflow)
        self.assertIn("pyproject.toml", workflow)
        self.assertNotIn("version.txt", workflow)
        self.assertIn("RELEASE_APP_CLIENT_ID", workflow)
        self.assertIn("RELEASE_APP_PRIVATE_KEY", workflow)
        self.assertNotIn("RELEASE_PLEASE_TOKEN", workflow)


if __name__ == "__main__":
    unittest.main()
