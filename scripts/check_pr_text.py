"""Check outgoing messages only. Compatibility wrapper for agent_skills.public_text."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_skills.public_text import (
    SHA,
    check_commit_file,
    check_commit_hook,
    check_commits,
    check_pr,
    check_public_text,
    check_review,
    clean_git_commit_message,
    main,
    validate_pr_title,
)

__all__ = [
    "SHA",
    "check_commit_file",
    "check_commit_hook",
    "check_commits",
    "check_pr",
    "check_public_text",
    "check_review",
    "clean_git_commit_message",
    "main",
    "validate_pr_title",
]

if __name__ == "__main__":
    sys.exit(main())
