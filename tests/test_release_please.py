"""Release Please and GitHub Actions workflow configuration regression tests."""

from __future__ import annotations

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

        self.assertIn(
            "googleapis/release-please-action@45996ed1f6d02564a971a2fa1b5860e934307cf7",
            workflow,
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
