"""Check outgoing text without including the submitted content in errors."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

_OCTET = r"(?:25[0-5]|2[0-4][0-9]|[01]?[0-9]?[0-9])"
_RULES = (
    (
        "internal review language",
        re.compile(
            r"主代理|子代理|主智能体|子智能体|静态评审|模型核验|(?ai:\bsub[- ]?agents?\b)"
        ),
    ),
    (
        "model or agent name",
        re.compile(
            r"(?ai:\b(?:astra|neon|sol|codex|gemini|claude|qwen|gpt)(?=\b|[0-9]))"
        ),
    ),
    (
        "local environment",
        re.compile(r"本机|(?ai:\b(?:mac[ -]studio|keychain|vaultwarden)\b)"),
    ),
    (
        "local path",
        re.compile(r"/(?:Users|Volumes|home)/|(?ai:[a-z]:[/\\]users[/\\])|~/\."),
    ),
    (
        "private network address",
        re.compile(
            rf"(?<![0-9.])(?:10\.{_OCTET}|172\.(?:1[6-9]|2[0-9]|3[01])|192\.168)"
            rf"\.{_OCTET}\.{_OCTET}(?![0-9]|\.[0-9])"
        ),
    ),
)


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(
        dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))
    )


def _local_terms() -> tuple[str, ...]:
    """Optional per-user literal terms, one per line, never copied to CI."""
    path = Path.home() / ".config" / "git" / "public-text" / "terms.txt"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return ()
    except (OSError, UnicodeError) as exc:
        raise ValueError("Cannot read local public-text rules.") from exc
    return tuple(_normalize(s.strip()).casefold() for s in lines if s.strip())


def check_public_text(text: str, field: str, *, local: bool = False) -> None:
    """Raise on the first match. Field names must come from the caller."""
    normalized = _normalize(text)
    for reason, pattern in _RULES:
        match = pattern.search(normalized)
        if match:
            line = normalized.count("\n", 0, match.start()) + 1
            raise ValueError(f"{field}, line {line}: remove {reason}.")
    if local:
        folded = normalized.casefold()
        if any(term in folded for term in _local_terms()):
            raise ValueError(f"{field}: remove a private term.")
