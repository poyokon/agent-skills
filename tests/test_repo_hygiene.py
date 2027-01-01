"""Executable repository hygiene, link, stdlib, and workflow security checks."""

from __future__ import annotations

import ast
import importlib.util
import io
import os
import re
import sys
import tempfile
import tokenize
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = ROOT / "src" / "agent_skills"
TEXT_SUFFIXES = {
    ".py",
    ".sh",
    ".md",
    ".yml",
    ".yaml",
    ".json",
    ".toml",
    ".txt",
}
HOST_PATH_PATTERNS = (
    re.compile(r"(?<![A-Za-z0-9_])/Users/[A-Za-z0-9._-]+"),
    re.compile(r"(?<![A-Za-z0-9_])/Volumes/[A-Za-z0-9._-]+"),
    re.compile(r"[A-Za-z]:\\\\Users\\\\[A-Za-z0-9._-]+"),
)
MARKDOWN_LINK = re.compile(r"\[[^\]]+\]\(([^)#\s]+)(?:#[^)\s]*)?\)")
FORBIDDEN_CALL_NAMES = frozenset({"eval", "exec", "compile", "__import__"})
FORBIDDEN_ATTR_CALLS = frozenset(
    {
        ("os", "system"),
        ("os", "popen"),
        ("pickle", "load"),
        ("pickle", "loads"),
        ("marshal", "load"),
        ("marshal", "loads"),
        ("yaml", "load"),
        ("ssl", "_create_unverified_context"),
    }
)


def iter_runtime_python_modules() -> list[Path]:
    return [
        *sorted(SRC_ROOT.glob("*.py")),
        *sorted((ROOT / "scripts").glob("*.py")),
    ]


def find_forbidden_footguns(source: str, filename: str) -> list[str]:
    tree = ast.parse(source, filename=filename)
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            hits.append(f"{filename}:{node.lineno}: forbidden assert in runtime code")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALL_NAMES:
                hits.append(
                    f"{filename}:{node.lineno}: forbidden call {node.func.id}()"
                )
            elif (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and (node.func.value.id, node.func.attr) in FORBIDDEN_ATTR_CALLS
            ):
                hits.append(
                    f"{filename}:{node.lineno}: forbidden call {node.func.value.id}.{node.func.attr}()"
                )
            hits.extend(
                f"{filename}:{node.lineno}: forbidden shell=True / dynamic shell argument"
                for kw in node.keywords
                if kw.arg == "shell"
                and not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
            )
    return hits


def find_disallowed_comments(source: str, filename: str) -> list[str]:
    hits: list[str] = []
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type != tokenize.COMMENT:
            continue
        if tok.start[0] == 1 and tok.string.startswith("#!"):
            continue
        hits.append(f"{filename}:{tok.start[0]}: disallowed comment {tok.string!r}")
    return hits


def load_workflow_checker():
    spec = importlib.util.spec_from_file_location(
        "check_workflows", ROOT / "scripts" / "check_workflows.py"
    )
    if spec is None or spec.loader is None:
        raise ImportError("Unable to load scripts/check_workflows.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def iter_repo_files(root: Path):
    for directory, dirs, files in os.walk(root):
        parent = Path(directory)
        if parent == root and ".venv" in dirs:
            dirs.remove(".venv")
        if ".git" in dirs:
            dirs.remove(".git")
        for name in files:
            yield parent / name


def iter_repo_text_files(root: Path = ROOT) -> list[Path]:
    files: list[Path] = []
    for path in sorted(iter_repo_files(root)):
        if not path.is_file():
            continue
        if any(
            part in {".git", "__pycache__", ".ruff_cache", "dist", "build"}
            for part in path.relative_to(root).parts
        ):
            continue
        if path.suffix in TEXT_SUFFIXES or path.name in {
            "LICENSE",
            ".editorconfig",
            ".gitattributes",
            ".gitignore",
        }:
            files.append(path)
    return files


def iter_markdown_files(root: Path = ROOT) -> list[Path]:
    return sorted(path for path in iter_repo_files(root) if path.match("*.md"))


class RepoHygieneTests(unittest.TestCase):
    def test_text_scan_ignores_build_only_inside_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "build" / "repo"
            (root / "build").mkdir(parents=True)
            (root / "build/generated.py").touch()
            source = root / "source.py"
            source.touch()
            self.assertEqual(iter_repo_text_files(root), [source])

    def test_only_root_virtualenv_is_excluded_from_both_scans(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for folder in (root / ".venv", root / "src", root / "src/.venv"):
                folder.mkdir(parents=True)
                for filename in ("direct_url.json", "finder.py", "README.md"):
                    (folder / filename).touch()
            expected = {path for path in (root / "src").rglob("*") if path.is_file()}
            self.assertEqual(set(iter_repo_text_files(root)), expected)
            self.assertEqual(
                set(iter_markdown_files(root)),
                {path for path in expected if path.suffix == ".md"},
            )

    def test_text_files_use_utf8_and_lf_without_bom(self) -> None:
        for path in iter_repo_text_files():
            with self.subTest(path=path.relative_to(ROOT)):
                raw = path.read_bytes()
                self.assertFalse(
                    raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM disallowed"
                )
                self.assertNotIn(b"\r\n", raw, "CRLF line endings disallowed")
                raw.decode("utf-8")

    def test_no_host_absolute_paths_in_repo_files(self) -> None:
        self_path = Path(__file__).resolve()
        for path in iter_repo_text_files():
            if path.resolve() == self_path:
                continue
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.relative_to(ROOT)):
                for pattern in HOST_PATH_PATTERNS:
                    self.assertIsNone(
                        pattern.search(text),
                        f"Host-specific absolute path matched {pattern.pattern} in {path}",
                    )

    def test_runtime_python_modules_use_stdlib_only(self) -> None:
        modules = iter_runtime_python_modules()
        self.assertTrue(modules)
        for script in modules:
            with self.subTest(script=script.relative_to(ROOT)):
                tree = ast.parse(
                    script.read_text(encoding="utf-8"), filename=str(script)
                )
                imported: set[str] = set()
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            imported.add(alias.name.split(".", 1)[0])
                    elif (
                        isinstance(node, ast.ImportFrom)
                        and node.module
                        and node.level == 0
                    ):
                        imported.add(node.module.split(".", 1)[0])
                non_stdlib = sorted(
                    mod
                    for mod in imported
                    if mod not in sys.stdlib_module_names and mod != "agent_skills"
                )
                self.assertEqual(
                    non_stdlib,
                    [],
                    f"Runtime modules must rely on Python stdlib only, found {non_stdlib}",
                )

    def test_runtime_python_modules_ban_footguns_and_negative_probes(self) -> None:
        for script in iter_runtime_python_modules():
            rel = str(script.relative_to(ROOT))
            with self.subTest(script=rel):
                self.assertEqual(
                    find_forbidden_footguns(script.read_text(encoding="utf-8"), rel),
                    [],
                )

        bad_source = "\n".join(
            [
                "import os, ssl, subprocess",
                "eval('1')",
                "exec('x = 1')",
                "os.system('true')",
                "subprocess.run(['echo', 'hi'], shell=True)",
                "ssl._create_unverified_context()",
                "assert True",
            ]
        )
        hits = "\n".join(find_forbidden_footguns(bad_source, "probe.py"))
        for expected in (
            "eval()",
            "exec()",
            "os.system()",
            "shell=True",
            "ssl._create_unverified_context()",
            "forbidden assert",
        ):
            self.assertIn(expected, hits)

    def test_python_files_forbid_inline_comments_and_negative_probes(
        self,
    ) -> None:
        all_py = [
            *iter_runtime_python_modules(),
            *sorted((ROOT / "tests").glob("*.py")),
        ]
        for script in all_py:
            rel = str(script.relative_to(ROOT))
            with self.subTest(script=rel):
                self.assertEqual(
                    find_disallowed_comments(script.read_text(encoding="utf-8"), rel),
                    [],
                )

        self.assertEqual(
            find_disallowed_comments(
                '#!/usr/bin/env python3\nTEXT = "# inside string"\n', "ok.py"
            ),
            [],
        )
        bad_comments = find_disallowed_comments(
            "x = 1  # temporary workaround\ny = 2  # noqa: E501\n", "bad.py"
        )
        self.assertEqual(len(bad_comments), 2)
        self.assertIn("temporary workaround", bad_comments[0])
        self.assertIn("noqa", bad_comments[1])

    def test_workflow_security_policy_and_negative_probes(self) -> None:
        checker = load_workflow_checker()
        self.assertEqual(checker.check_all(ROOT / ".github" / "workflows"), [])

        bad_workflow = """name: Bad
on: push
permissions:
  contents: write
jobs:
  build:
    runs-on: ubuntu-latest
    permissions: write-all
    steps:
      - uses: actions/checkout@v4
      - uses: actions/upload-artifact@0123456789abcdef0123456789abcdef01234567
      - uses: docker/build-push-action@0123456789abcdef0123456789abcdef01234567
"""
        problems = checker.check_workflow_text(bad_workflow, "bad.yml")
        joined = "\n".join(problems)
        self.assertIn("contents: read", joined)
        self.assertIn("ubuntu-24.04", joined)
        self.assertIn("declare job permissions individually", joined)
        self.assertIn("full commit SHA", joined)
        self.assertIn(
            "persist-credentials",
            joined.replace("checkout credential persistence", "persist-credentials"),
        )
        self.assertIn("downloadable Actions artifacts are disabled", joined)
        self.assertIn("Docker build record upload", joined)

    def test_markdown_relative_links_resolve(self) -> None:
        for md in iter_markdown_files():
            text = md.read_text(encoding="utf-8")
            with self.subTest(doc=md.relative_to(ROOT)):
                for target in MARKDOWN_LINK.findall(text):
                    if target.startswith(("http://", "https://", "mailto:", "#")):
                        continue
                    resolved = (md.parent / target).resolve()
                    self.assertTrue(
                        resolved.exists(),
                        f"Broken relative link {target!r} in {md.relative_to(ROOT)}",
                    )

    def test_readmes_and_templates_match_skills_and_cli_entrypoints(self) -> None:
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        commands = pyproject["project"]["scripts"]
        skills = sorted((ROOT / "skills").glob("*/SKILL.md"))
        self.assertTrue(skills)
        for readme_name in ("README.md", "README.zh-CN.md"):
            text = (ROOT / readme_name).read_text(encoding="utf-8")
            links = set(MARKDOWN_LINK.findall(text))
            with self.subTest(readme=readme_name):
                for doc in skills:
                    self.assertIn(doc.relative_to(ROOT).as_posix(), links)
                for cli, target in commands.items():
                    module = target.split(":")[0].replace(".", "/")
                    source = f"src/{module}.py"
                    self.assertIn(f"`{cli}`", text)
                    self.assertIn(source, links)
                    if cli == "poyokon-install":
                        self.assertEqual(source, "src/agent_skills/install.py")
                        self.assertFalse((ROOT / "skills" / cli).exists())
                        continue
                    entries = {
                        (ROOT / link).resolve()
                        for link in links
                        if link.startswith(f"skills/{cli}/scripts/")
                    }
                    self.assertEqual(entries, {ROOT / source})

        for template in sorted((ROOT / ".github" / "ISSUE_TEMPLATE").glob("*.yml")):
            if template.name == "config.yml":
                continue
            text = template.read_text(encoding="utf-8")
            with self.subTest(template=template.name):
                options = {line.strip() for line in text.splitlines()}
                for component in set(commands) | {doc.parent.name for doc in skills}:
                    self.assertIn(f"- {component}", options)

    def test_tests_do_not_reference_live_gitea_hosts(self) -> None:
        forbidden = re.compile(
            r"https?://(?!gitea\.example|gitea:|localhost|127\.0\.0\.1|github\.com)[a-z0-9.-]+/[^\s'\"]+/pulls/\d+"
        )
        for path in sorted((ROOT / "tests").rglob("*")):
            if (
                not path.is_file()
                or "__pycache__" in path.parts
                or path.resolve() == Path(__file__).resolve()
            ):
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertIsNone(forbidden.search(text))


if __name__ == "__main__":
    unittest.main()
