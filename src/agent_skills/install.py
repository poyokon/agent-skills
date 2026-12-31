#!/usr/bin/env python3
"""Install independent poyokon plugin or Antigravity skill copies."""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import tempfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
ROOT = PACKAGE / "_bundle" if (PACKAGE / "_bundle").is_dir() else PACKAGE.parents[1]
SKILLS = ROOT / "skills"
NAMES = (
    "code-review",
    "credentials",
    "design-principles",
    "development-workflow",
    "empirical-research",
    "frontend-design",
    "gitea-merge",
    "gitea-release",
    "gitea-review",
    "github-app-review",
    "github-create-empty-repo",
    "github-harden-existing-repo",
    "organize-workspace",
    "project-goals",
    "public-text",
)
ALIASES = {
    "github-create-empty-repository": "github-create-empty-repo",
    "github-harden-existing-repository": "github-harden-existing-repo",
}
LEGACY_APP_SHA256 = {
    "SKILL.md": "80fdb6e2fe36221f8db51191e2b2b2208715ccf8319d2241082bf7450ca924c7",
    "scripts/gh_app_review.py": "039ac84b13c949f7110818f1279a0ed72b3b0e87ee9d9b9c3099d04c63840cfb",
    "scripts/test_gh_app_review.py": "61fd58f66b53a7595211bb024b41a60097c984aafca12052d3a37556acf3226b",
}
CLIENTS = ("codex", "claude", "antigravity")
MARKER = ".poyokon-managed"


def destinations(home: Path, target: str):
    for client in CLIENTS if target == "all" else (target,):
        if client == "antigravity":
            for name in NAMES:
                yield home / ".gemini/config/skills" / f"poyokon-{name}", client, name
        else:
            yield home / f".{client}/plugins/poyokon", client, None


def check_path(home: Path, path: Path) -> None:
    current = home
    for part in path.relative_to(home).parts:
        current /= part
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            raise ValueError(f"Refusing link or non-directory: {current}")


def check_owner(home: Path, path: Path, identity: str) -> None:
    check_path(home, path)
    marker = path / MARKER
    if path.exists() and (
        marker.is_symlink()
        or not marker.is_file()
        or marker.read_text(encoding="utf-8") != identity
    ):
        raise ValueError(f"Refusing unmanaged destination: {path}")


def legacy_matches(path: Path) -> bool:
    try:
        return _legacy_matches(path)
    except OSError:
        return False


def _legacy_matches(path: Path) -> bool:
    name = ALIASES.get(path.name, path.name)
    doc = path / "SKILL.md"
    if path.is_symlink() or doc.is_symlink() or not doc.is_file():
        return False
    source = SKILLS / name
    pending = list(path.iterdir())
    while pending:
        item = pending.pop()
        relative = item.relative_to(path)
        original = source / relative
        if (
            name == "github-app-review"
            and relative.as_posix() == "scripts/public_text.py"
        ):
            original = PACKAGE / "public_text.py"
        if item.is_symlink():
            if item.suffix != ".py":
                return False
        elif item.is_dir():
            if item.name != "__pycache__" and not original.is_dir():
                return False
            pending.extend(item.iterdir())
            continue
        if not item.is_file():
            return False
        if item.parent.name == "__pycache__" and item.suffix == ".pyc":
            continue
        digest = (
            LEGACY_APP_SHA256.get(relative.as_posix())
            if name == "github-app-review"
            else None
        )
        if not digest and not original.is_file():
            return False
        data = item.read_bytes()
        if digest and hashlib.sha256(data).hexdigest() == digest:
            continue
        if name in ALIASES.values():
            for old, new in ALIASES.items():
                data = data.replace(old.encode(), new.encode())
        if not original.is_file() or original.read_bytes() != data:
            return False
    return True


def copy_skill(name: str, dest: Path, mapped: bool) -> None:
    source = SKILLS / name
    if source.is_symlink():
        raise ValueError(f"Unexpected skill link: {source}")
    for link in source.rglob("*"):
        if link.is_symlink():
            resolved = link.resolve(strict=True)
            if (
                resolved.parent != PACKAGE
                or not resolved.is_file()
                or link.name != resolved.name
            ):
                raise ValueError(f"Unexpected skill link: {link}")
    shutil.copytree(
        source, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")
    )
    if mapped:
        for file in (dest / "SKILL.md", dest / "agents/openai.yaml"):
            text = file.read_text(encoding="utf-8")
            if name in ALIASES.values():
                for other in ALIASES.values():
                    text = text.replace(other, f"poyokon-{other}")
            else:
                text = text.replace(f"name: {name}\n", f"name: poyokon-{name}\n", 1)
                text = text.replace(f"${name}", f"$poyokon-{name}")
            for other in ("gitea-merge", "gitea-release"):
                text = text.replace(f"`{other}`", f"`poyokon-{other}`")
            file.write_text(text, encoding="utf-8")


def install(
    home: Path, path: Path, client: str, name: str | None, identity: str
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".poyokon-") as tmp:
        staged = Path(tmp) / "new"
        if name:
            copy_skill(name, staged, mapped=True)
        else:
            manifest = Path(f".{client}-plugin/plugin.json")
            (staged / manifest.parent).mkdir(parents=True)
            shutil.copy2(ROOT / manifest, staged / manifest)
            for skill in NAMES:
                copy_skill(skill, staged / "skills" / skill, mapped=False)
        (staged / MARKER).write_text(identity, encoding="utf-8")
        check_owner(home, path, identity)
        backup = Path(tmp + ".previous")
        replacing = path.exists()
        if replacing:
            path.rename(backup)
        try:
            staged.rename(path)
        except BaseException:
            if replacing:
                backup.rename(path)
            raise
        if replacing:
            shutil.rmtree(backup)


def run(args: argparse.Namespace) -> None:
    home = args.home.expanduser().absolute()
    if home.is_symlink():
        raise ValueError("Home must not be a symbolic link")
    targets = list(destinations(home, args.target))
    for path, client, name in targets:
        check_owner(home, path, f"{client}/{name or 'poyokon'}\n")
    cleanup = []
    if args.clean_legacy:
        legacy = home / ".agents/skills"
        check_path(home, legacy)
        for key in sorted((*NAMES, *ALIASES)):
            path = legacy / key
            if path.is_symlink() or path.exists():
                if legacy_matches(path):
                    cleanup.append(path)
                else:
                    print(f"Preserve unrecognized: {path}")
    for path, client, name in targets:
        identity = f"{client}/{name or 'poyokon'}\n"
        if args.uninstall:
            if path.exists():
                print(f"Uninstall: {path}")
                if not args.dry_run:
                    check_owner(home, path, identity)
                    shutil.rmtree(path)
        else:
            print(f"Install: {path}")
            if not args.dry_run:
                install(home, path, client, name, identity)
    for path in cleanup:
        print(f"Clean legacy: {path}")
        if not args.dry_run:
            check_path(home, path)
            if not legacy_matches(path):
                raise ValueError(f"Legacy skill changed: {path}")
            shutil.rmtree(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=(*CLIENTS, "all"), default="all")
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument(
        "--dry-run", action="store_true", help="List changes without writing"
    )
    parser.add_argument(
        "--uninstall", action="store_true", help="Remove selected managed copies"
    )
    parser.add_argument(
        "--clean-legacy",
        action="store_true",
        help="Remove recognized bare copies in .agents/skills",
    )
    try:
        run(parser.parse_args(argv))
    except (ValueError, OSError) as error:
        print(f"poyokon-install: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
