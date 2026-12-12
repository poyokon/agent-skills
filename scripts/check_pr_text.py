"""Check outgoing messages only. Never enumerate repository files or read diffs."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_skills.public_text import check_public_text

TITLE = re.compile(r"[a-z][a-z0-9-]*(?:\([^\s()]+\))?!?: \S[^\r\n]*")
SHA = re.compile(r"[0-9a-f]{40}")


def _check_messages(*revisions: str, local: bool) -> None:
    log = subprocess.run(
        [
            "git",
            "log",
            "-z",
            "--no-patch",
            "--no-show-signature",
            "--no-notes",
            "--format=%H%x00%B",
            *revisions,
            "--",
        ],
        capture_output=True,
        check=True,
    ).stdout
    fields = log.removesuffix(b"\0").decode("utf-8").split("\0")
    if not log.endswith(b"\0") or len(fields) % 2:
        raise ValueError("Missing or malformed commit history.")
    for offset in range(0, len(fields), 2):
        sha, message = fields[offset : offset + 2]
        if not SHA.fullmatch(sha):
            raise ValueError("Invalid commit ID in history.")
        check_public_text(message, f"Commit {sha[:12]}", local=local)


def check_commits(base: str, head: str, *, local: bool) -> None:
    if not all(isinstance(s, str) and SHA.fullmatch(s) for s in (base, head)):
        raise ValueError("Expected full base and head commit IDs.")
    shallow = subprocess.check_output(
        ["git", "rev-parse", "--is-shallow-repository"], stderr=subprocess.PIPE
    )
    if shallow.strip() != b"false":
        raise ValueError("Fetch full history before checking PR commits.")
    _check_messages(f"{base}..{head}", local=local)


def check_pr(title: str, body: str | None, *, local: bool = False) -> None:
    if not isinstance(title, str) or not TITLE.fullmatch(title):
        raise ValueError("Use a Conventional Commits title, e.g. fix(ui): align rows.")
    if body is not None and not isinstance(body, str):
        raise ValueError("Invalid PR description.")
    check_public_text(title, "PR title", local=local)
    check_public_text(body or "", "PR description", local=local)


def check_review(body_file: Path | None, comments_file: Path | None) -> None:
    if body_file is not None:
        check_public_text(
            body_file.read_text(encoding="utf-8"), "Review body", local=True
        )
    if comments_file is not None:
        comments = json.loads(comments_file.read_text(encoding="utf-8"))
        if not isinstance(comments, list) or (not comments and body_file is None):
            raise ValueError("Expected a list of outgoing review comments.")
        for index, comment in enumerate(comments, 1):
            if not isinstance(comment, dict) or not isinstance(
                comment.get("body"), str
            ):
                raise ValueError(f"Inline comment {index}: invalid body.")
            check_public_text(comment["body"], f"Inline comment {index}", local=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--commit", help="Check one complete commit message (HEAD or full SHA)"
    )
    source.add_argument("--event", type=Path, help="GitHub pull_request event JSON")
    source.add_argument("--title", help="PR draft title")
    source.add_argument("--review-file", type=Path, help="Review body to publish")
    parser.add_argument(
        "--comments-file",
        type=Path,
        help="Outgoing review comments as a JSON array of objects with a body",
    )
    parser.add_argument("--body-file", type=Path, help="PR description to publish")
    parser.add_argument("--base")
    parser.add_argument("--head")
    args = parser.parse_args()
    if (args.title is None) != (args.body_file is None):
        parser.error("Supply --title and --body-file together.")
    if args.comments_file is not None and any(
        value is not None for value in (args.commit, args.event, args.title)
    ):
        parser.error("--comments-file is only valid for a review.")
    if (args.base is not None or args.head is not None) and (
        args.title is None or args.base is None or args.head is None
    ):
        parser.error("Supply --base and --head together with a PR draft.")
    try:
        if args.commit is not None:
            if args.commit != "HEAD" and not SHA.fullmatch(args.commit):
                parser.error("--commit requires HEAD or a full commit ID.")
            _check_messages("-1", args.commit, local=True)
        elif args.review_file is not None or args.comments_file is not None:
            check_review(args.review_file, args.comments_file)
        elif args.event is not None:
            pr = json.loads(args.event.read_text(encoding="utf-8"))["pull_request"]
            check_pr(pr["title"], pr["body"])
            check_commits(pr["base"]["sha"], pr["head"]["sha"], local=False)
        elif args.title is not None:
            check_pr(args.title, args.body_file.read_text(encoding="utf-8"), local=True)
            if args.base is not None:
                check_commits(args.base, args.head, local=True)
        else:
            parser.error("Select a commit, PR draft, pull_request event, or review.")
    except (KeyError, TypeError, OSError, UnicodeError, json.JSONDecodeError):
        print("Cannot read input. Check the files and event fields.", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError:
        print(
            "Cannot inspect commits. Check the IDs and available history.",
            file=sys.stderr,
        )
        return 1
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    print("Public text checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
