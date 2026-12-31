"""Unit tests for the frontend_design CLI (init, compile, validate)."""

from __future__ import annotations

import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_frontend_design():
    spec = importlib.util.spec_from_file_location(
        "agent_skills_frontend_design_under_test",
        ROOT / "src/agent_skills/frontend_design.py",
    )
    if spec is None or spec.loader is None:
        raise ImportError("Unable to load src/agent_skills/frontend_design.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


frontend_design = load_frontend_design()


def run_cli(argv: list[str]) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = frontend_design.main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


class FrontendDesignCliTests(unittest.TestCase):
    def test_init_supports_all_stack_adapters_and_passes_validate(self) -> None:
        cases = (
            ("web-modern", "web-css", "semantic"),
            ("plugin-host", "host-theme", "host"),
            ("macos-native", "native", "system"),
        )
        for platform, stack, expected_color_group in cases:
            with (
                self.subTest(platform=platform, stack=stack),
                tempfile.TemporaryDirectory() as tmp,
            ):
                project_dir = Path(tmp) / "demo"
                project_dir.mkdir()
                code, out, err = run_cli(
                    [
                        "init",
                        "--dir",
                        str(project_dir),
                        "--project",
                        "demo-app",
                        "--platform",
                        platform,
                        "--stack",
                        stack,
                        "--json",
                    ]
                )
                self.assertEqual(code, 0, err)
                payload = json.loads(out)
                self.assertTrue(payload["initialized"])
                self.assertLessEqual(payload["contract_lines"], 120)

                tokens = json.loads(
                    (project_dir / ".design" / "tokens.json").read_text(
                        encoding="utf-8"
                    )
                )
                self.assertIn(expected_color_group, tokens["color"])

                val_code, val_out, val_err = run_cli(
                    ["validate", "--dir", str(project_dir), "--json"]
                )
                self.assertEqual(val_code, 0, val_err)
                val_payload = json.loads(val_out)
                self.assertTrue(val_payload["valid"])
                self.assertEqual(val_payload["errors"], [])

                direct_code, _, direct_err = run_cli(
                    ["validate", "--dir", str(project_dir / ".design")]
                )
                self.assertEqual(direct_code, 0, direct_err)

    def test_init_refuses_overwrite_without_force_and_allows_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "app"
            project_dir.mkdir()
            first_code, _, first_err = run_cli(
                [
                    "init",
                    "--dir",
                    str(project_dir),
                    "--project",
                    "sample",
                    "--platform",
                    "web-modern",
                    "--stack",
                    "web-css",
                ]
            )
            self.assertEqual(first_code, 0, first_err)

            second_code, _, second_err = run_cli(
                [
                    "init",
                    "--dir",
                    str(project_dir),
                    "--project",
                    "sample",
                    "--platform",
                    "web-modern",
                    "--stack",
                    "web-css",
                ]
            )
            self.assertNotEqual(second_code, 0)
            self.assertIn("--force", second_err)

            forced_code, _, forced_err = run_cli(
                [
                    "init",
                    "--dir",
                    str(project_dir),
                    "--project",
                    "sample",
                    "--platform",
                    "win-fluent2",
                    "--stack",
                    "native",
                    "--style",
                    "fluent-pro",
                    "--force",
                ]
            )
            self.assertEqual(forced_code, 0, forced_err)
            lock = json.loads(
                (project_dir / ".design" / "design.lock.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(lock["style_pack"], "fluent-pro")
            self.assertEqual(lock["platform_pack"], "win-fluent2")

    def test_compile_slices_top5_by_components_stage_and_skips_graduated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "app"
            project_dir.mkdir()
            code, _, err = run_cli(
                [
                    "init",
                    "--dir",
                    str(project_dir),
                    "--project",
                    "slice-app",
                    "--platform",
                    "plugin-host",
                    "--stack",
                    "host-theme",
                ]
            )
            self.assertEqual(code, 0, err)

            extra_ap = Path(tmp) / "extra.jsonl"
            records = [
                {
                    "id": "ap-table-virtualization-miss",
                    "severity": "P0",
                    "platforms": ["plugin-host"],
                    "tags": ["table", "list"],
                    "gates": ["gate1", "gate3"],
                    "dont": "Render unbounded 1000-row tables without virtualization.",
                    "do": "Virtualize long lists and cap default page size.",
                },
                {
                    "id": "ap-modal-nested-dialog",
                    "severity": "P0",
                    "platforms": ["all"],
                    "tags": ["modal", "dialog"],
                    "gates": ["gate1", "gate3"],
                    "dont": "Stack a second modal dialog on top of an open modal.",
                    "do": "Use inline steps or a drawer instead of nested modals.",
                },
                {
                    "id": "ap-graduated-rule-hidden",
                    "severity": "P0",
                    "status": "graduated",
                    "platforms": ["all"],
                    "tags": ["modal", "table"],
                    "gates": ["gate2"],
                    "dont": "Already enforced by CI.",
                    "do": "Should never appear in compiled prompt slice.",
                },
            ]
            extra_ap.write_text(
                "\n".join(json.dumps(record) for record in records) + "\n",
                encoding="utf-8",
            )

            comp_code, comp_out, comp_err = run_cli(
                [
                    "compile",
                    "--dir",
                    str(project_dir),
                    "--components",
                    "modal,table",
                    "--stage",
                    "gate3",
                    "--anti-patterns",
                    str(extra_ap),
                    "--write",
                    "--json",
                ]
            )
            self.assertEqual(comp_code, 0, comp_err)
            payload = json.loads(comp_out)
            self.assertTrue(payload["written"])
            self.assertLessEqual(payload["contract_lines"], 120)
            selected = payload["selected_anti_patterns"]
            self.assertEqual(len(selected), 5)
            self.assertIn("ap-table-virtualization-miss", selected)
            self.assertIn("ap-modal-nested-dialog", selected)
            self.assertNotIn("ap-graduated-rule-hidden", selected)

            contract_text = (project_dir / ".design" / "DESIGN_CONTRACT.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("stage=`gate3`", contract_text)
            self.assertIn("`modal`", contract_text)
            self.assertIn("ap-modal-nested-dialog", contract_text)

            val_code, _, val_err = run_cli(["validate", "--dir", str(project_dir)])
            self.assertEqual(val_code, 0, val_err)

    def test_validate_catches_missing_files_bad_json_oversized_contract_and_drift(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty_dir = Path(tmp) / "empty"
            empty_dir.mkdir()
            code, _, err = run_cli(["validate", "--dir", str(empty_dir)])
            self.assertNotEqual(code, 0)
            self.assertIn("design.lock.json", err)

            project_dir = Path(tmp) / "broken"
            project_dir.mkdir()
            init_code, _, _ = run_cli(
                [
                    "init",
                    "--dir",
                    str(project_dir),
                    "--project",
                    "broken-app",
                    "--platform",
                    "ios-native",
                    "--stack",
                    "native",
                ]
            )
            self.assertEqual(init_code, 0)

            lock_path = project_dir / ".design" / "design.lock.json"
            lock = json.loads(lock_path.read_text(encoding="utf-8"))
            lock["typography"]["max_font_sizes_per_view"] = 7
            lock["thresholds"]["min_contrast_text_aa"] = 3.0
            lock["last_verified"] = "2026/12/29"
            lock_path.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")

            contract_path = project_dir / ".design" / "DESIGN_CONTRACT.md"
            contract_path.write_text("line\n" * 125, encoding="utf-8")

            val_code, val_out, _ = run_cli(
                ["validate", "--dir", str(project_dir), "--json"]
            )
            self.assertNotEqual(val_code, 0)
            summary = json.loads(val_out)
            self.assertFalse(summary["valid"])
            joined = "\n".join(summary["errors"])
            self.assertIn("max_font_sizes_per_view", joined)
            self.assertIn("min_contrast_text_aa", joined)
            self.assertIn("last_verified", joined)
            self.assertIn("exceeding limit", joined)
            self.assertIn("cross-reference", joined)

    def test_validate_accepts_compound_stack_adapter_slug(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "compound"
            project_dir.mkdir()
            init_code, _, init_err = run_cli(
                [
                    "init",
                    "--dir",
                    str(project_dir),
                    "--project",
                    "host-plugin",
                    "--platform",
                    "plugin-host",
                    "--stack",
                    "host-theme",
                ]
            )
            self.assertEqual(init_code, 0, init_err)

            lock_path = project_dir / ".design" / "design.lock.json"
            lock = json.loads(lock_path.read_text(encoding="utf-8"))
            lock["stack_adapter"] = "react-native-host-theme"
            lock_path.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")

            val_code, _, val_err = run_cli(["validate", "--dir", str(project_dir)])
            self.assertEqual(val_code, 0, val_err)


if __name__ == "__main__":
    unittest.main()
