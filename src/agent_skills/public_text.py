#!/usr/bin/env python3
"""Check outgoing public text without echoing submitted content in errors."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

TITLE = re.compile(r"[a-z][a-z0-9-]*(?:\([^\s()]+\))?!?: \S[^\r\n]*")
SHA = re.compile(r"[0-9a-f]{40}")
_SCISSORS_TAIL = b"------------------------ >8 ------------------------"
_VERBOSE_DIFF_PREFIXES = (b"diff --git ", b"diff --cc ", b"diff --combined ")
_AUTO_COMMENT_CHARS = ("#", ";", "@", "!", "$", "%", "^", "&", "|", ":")
_COMMIT_CLEANUP_MODES = frozenset(
    {"default", "strip", "scissors", "whitespace", "verbatim"}
)
_BLANK_FILLERS = frozenset("\u115f\u1160\u2800\u3164\uffa0")
_FORBIDDEN_TITLE_CATEGORIES = frozenset(("Cc", "Cs", "Zl", "Zp"))
_HYPHEN_AND_APOS_MAP = {
    **dict.fromkeys(
        map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe63\uff0d"),
        ord("-"),
    ),
    ord("\u2018"): ord("'"),
    ord("\u2019"): ord("'"),
}
_STRIP_MATCH_CHARS = frozenset(
    "\u034f" + "".join(chr(code) for code in range(0xFE00, 0xFE10))
)
_FULLWIDTH_BREAK_MAP = dict.fromkeys(
    map(
        ord,
        "\uff0c\u3002\uff1b\uff1a\u3001\uff01\uff1f\uff08\uff09"
        "\u3010\u3011\u300a\u300b\u300c\u300d\u300e\u300f\u2026\u2014",
    ),
    ord(" "),
)

_OCTET = r"(?:25[0-5]|2[0-4][0-9]|[01]?[0-9]?[0-9])"
_PRIVATE_IP_RE = re.compile(
    rf"(?<![0-9])(?<![0-9]\.)(?:10\.{_OCTET}|172\.(?:1[6-9]|2[0-9]|3[01])|192\.168)"
    rf"\.{_OCTET}\.{_OCTET}(?![0-9]|\.[0-9])"
)

_ROLE_ZH = r"(?:主代理|主智能体|子代理|子智能体|双模型|跨模型|评审角色|评审会话)"
_REVIEW_ZH = r"(?:评审|复审|审查|核验|会审)"
_ACT_ZH = r"(?:负责|已|已经|完成了?|已完成|来|去|进行|参与|执行|做|给出|提交)"
_MOD_ZH = r"(?:代码|独立|完整|正式|交叉|全面|自动)"
_ZH_AI_ENTITY = (
    r"(?:人工智能|大模型|"
    r"(?ai:(?:anthropic[ \t]+)?claude(?:[-\s]+(?:code|cli|opus|sonnet|haiku|\d[\w.-]*))?|"
    r"(?:openai[ \t]+)?(?:codex|chatgpt|gpt(?:[-\s]\d[\w.-]*)?)|"
    r"(?:google[ \t]+)?gemini(?:[-\s]+(?:cli|code|pro|flash|ultra|\d[\w.-]*))?|"
    r"(?:github[ \t]+)?copilot|ai|llm))"
)
_ZH_PRODUCT_AFTER_GEN = (
    r"的[ \t]*(?:(?ai:tokens?)|词元|输出|内容|文本|回复|摘要|结果|消息|片段|建议|预测)"
)
_ZH_PUBLISH_SUBJECT = (
    r"(?:本次?[ \t]*(?:(?ai:pr)|合并请求|补丁|提交|修改|改动|变更|代码)|"
    r"该[ \t]*(?:(?ai:pr)|合并请求|补丁|提交|修改|改动)|提交说明|变更说明)"
)
_ZH_REVIEW_RE = re.compile(
    r"静态评审|模型核验"
    rf"|{_ROLE_ZH}(?:[ \t]*:[ \t]*|[ \t]*(?:{_ACT_ZH}[ \t]*)?(?:{_MOD_ZH}[ \t]*)?){_REVIEW_ZH}"
    rf"|(?:由|交由|交给|经|通过|派给)[ \t]*{_ROLE_ZH}[ \t]*(?:{_ACT_ZH}[ \t]*)?(?:{_MOD_ZH}[ \t]*)?{_REVIEW_ZH}"
    rf"|{_REVIEW_ZH}[ \t]*(?:已|已经)?(?:由|交由|交给|经)[ \t]*(?:{_ROLE_ZH}|{_ZH_AI_ENTITY}|模型)"
    rf"|(?:由|经)[ \t]*(?:{_ZH_AI_ENTITY}|模型)[ \t]*(?:自动|协助|辅助|独立|直接)?[ \t]*(?:撰写|编写|评审|复审|审查|核验)"
    rf"|(?:由|经)[ \t]*{_ZH_AI_ENTITY}[ \t]*(?:自动|协助|辅助|独立|直接)?[ \t]*生成(?!{_ZH_PRODUCT_AFTER_GEN})"
    rf"|{_ZH_PUBLISH_SUBJECT}[ \t]*由[ \t]*模型[ \t]*(?:自动|协助|辅助|独立|直接)?[ \t]*生成"
)

_AGENT_EN = r"(?:(?:main|primary|parent|sub[- ]?)?\s*agents?|orchestrator)"
_ROLE_AGENT_EN = r"(?:(?:main|primary|parent|sub[- ]?)\s*agents?|orchestrator)"
_REVIEW_NOUN_EN = (
    r"(?:(?:code\s+)?review|re-?review|verification|audit|sign[- ]?off|handoff)"
)
_REVIEW_VERB_EN = r"(?:reviewed|re-?reviewed|verified|audited)"
_AUTHOR_VERB_EN = r"(?:generated|authored|written|created|drafted|assisted)"
_UNAMBIGUOUS_AI_EN = (
    r"(?:ai|llm|assistant|"
    r"(?:openai\s+)?(?:codex|chatgpt|gpt(?:[-\s]\d[\w.-]*)?)|"
    r"(?:github\s+)?copilot|"
    r"anthropic\s+claude(?:[-\s]+(?:code|cli|opus|sonnet|haiku|\d[\w.-]*))?|"
    r"claude[-\s]+(?:code|cli|opus|sonnet|haiku|\d[\w.-]*)|"
    r"google\s+gemini(?:[-\s]+(?:cli|code|pro|flash|ultra|\d[\w.-]*))?|"
    r"gemini[-\s]+(?:cli|code|pro|flash|ultra|\d[\w.-]*))"
)
_PRODUCT_DATA_NOUN_RE = re.compile(
    r"(?ai:\b(?:tokens?|outputs?|texts?|responses?|repl(?:y|ies)|messages?|"
    r"summar(?:y|ies)|suggestions?|predictions?|prompts?|embeddings?|"
    r"completions?)[ \t]*$)"
)
_PUBLISH_SUBJECT_RE = re.compile(
    r"(?ai:\b(?:pr|pull[ \t]+request|commit|patch|change|diff|review)"
    r"[ \t]+(?:messages?|summar(?:y|ies)|descriptions?|bod(?:y|ies)|titles?|texts?)[ \t]*$)"
)
_EN_REVIEW_RE = re.compile(
    rf"(?ai:\b(?:main|primary|parent|sub[- ]?)\s*agent\s+{_REVIEW_NOUN_EN}\b)"
    rf"|(?ai:\b{_ROLE_AGENT_EN}\s+(?:(?:has|have|had)\s+)?(?:reviewed|re-?reviewed|verified|audited|approved|(?:performed|completed|conducted|did)\s+(?:the\s+|this\s+|a\s+)?{_REVIEW_NOUN_EN})\b)"
    rf"|(?ai:\b(?:code\s+)?(?:review|re-?review|verification|audit)\s+(?:(?:performed|completed|conducted|done)\s+)?by:?\s+(?:a\s+|an\s+|the\s+)?(?:{_AGENT_EN}|model|{_UNAMBIGUOUS_AI_EN})\b)"
    r"|(?ai:\b(?:dual|cross|multi)[- ]?model\s+(?:review|re-?review|verification|audit)\b)"
    r"|(?ai:\bstatic\s+review\b)"
    r"|(?ai:\breviewer\s+(?:role|session|agent)\b)"
    r"|(?ai:\b(?:ai|llm)[- ](?:generated|assisted|authored|written|reviewed|verified)\b)"
    rf"|(?ai:\b{_REVIEW_VERB_EN}\s+(?:by|with):?\s+(?:a\s+|an\s+|the\s+)?(?:{_AGENT_EN}|model|{_UNAMBIGUOUS_AI_EN})\b)"
)
_EN_AUTHOR_RE = re.compile(
    rf"(?ai:\b{_AUTHOR_VERB_EN}\s+(?:by|with):?\s+(?:a\s+|an\s+|the\s+)?(?:{_AGENT_EN}|model|{_UNAMBIGUOUS_AI_EN})\b)"
)
_EN_AMBIGUOUS_ATTR_RE = re.compile(
    rf"(?ai:\b(?P<verb>{_REVIEW_VERB_EN}|{_AUTHOR_VERB_EN}|"
    r"(?:code\s+)?(?:review|re-?review|verification|audit))"
    r"(?:\s+(?:performed|completed|conducted|done))?"
    r"\s+(?:by|with):?\s+(?:a\s+|an\s+|the\s+)?"
    r"(?P<name>claude|gemini)(?P<bot>\[bot\])?\b)"
)
_AUTHOR_VERBS_LOWER = frozenset(
    {"generated", "authored", "written", "created", "drafted", "assisted"}
)
_TRAILER_RE = re.compile(
    r"(?aim:^[ \t]*(?:[-*+][ \t]+)?(?:co-authored-by|reviewed-by|generated-by|authored-by|verified-by):[ \t]*(?P<display>[^<\r\n]*))"
)
_TRAILER_UNAMBIGUOUS_RE = re.compile(rf"(?ai:\b(?:{_AGENT_EN}|{_UNAMBIGUOUS_AI_EN})\b)")
_TRAILER_AMBIGUOUS_RE = re.compile(
    r"(?ai:^[ \t]*(?P<name>claude|gemini)(?:\[bot\])?\b(?P<tail>.*)$)"
)
_MD_LINK_RE = re.compile(r"\[([^\]\r\n]+)\]\([^)\r\n]+\)")
_MD_UNDER_RE = re.compile(r"__([^_\r\n]+)__")
_MD_DECOR_RE = re.compile(r"[*`]+")

_PRODUCT_SUFFIX_RE = re.compile(
    r"(?ai:^[ \t-]+(?:code|cli|opus|sonnet|haiku|\d[\w.-]*)\b)"
)
_NOBILITY_PREFIXES = frozenset(
    {"van", "von", "de", "del", "della", "da", "di", "du", "la", "le", "st", "st."}
)
_NON_SURNAME_WORDS = frozenset(
    {
        "AI",
        "AND",
        "API",
        "AS",
        "AT",
        "BOT",
        "BY",
        "CI",
        "CLI",
        "CODE",
        "FOR",
        "IN",
        "LLM",
        "OF",
        "OK",
        "ON",
        "OR",
        "PR",
        "TO",
        "WITH",
    }
)

_HIGH_CONFIDENCE_PATH_RE = re.compile(
    r"(?ai:\bfile://(?:localhost|127\.0\.0\.1)?/(?:Users|Volumes|home)/)"
    r"|(?ai:(?<![A-Za-z0-9._~-])-(?:I|L|isystem)/(?:Users|Volumes|home)/)"
    r"|(?ai:(?<![A-Za-z0-9._~/@-])[a-z]:(?:\\{1,2}|/)users(?:\\{1,2}|/))"
    r"|(?<![A-Za-z0-9._~/@-])~/\."
)
_URL_PAREN_INNER = (
    r"\((?!(?:/(?:Users|Volumes|home)/|~/\.|(?ai:[a-z]:[/\\]users)))"
    r"[^\s()<>\"':;,|`\[\]{}\\]*\)"
)
_URL_SEG = r"(?:[^\s<>\"'():;,|`\[\]{}\\]|" + _URL_PAREN_INNER + r")"
_PUBLIC_URL_RE = re.compile(
    rf"(?ai:\bhttps?://(?:\[[0-9a-f:.]+\]|[a-z0-9._~%-]+)(?::\d+)?"
    rf"(?:/{_URL_SEG}*)*"
    rf"(?:\?{_URL_SEG}*)?"
    rf"(?:#{_URL_SEG}*)?)"
)
_POSIX_CANDIDATE_RE = re.compile(r"(?<!/)(?P<slashes>/+)(?P<root>Users|Volumes|home)/")
_ASCII_PATH_CHAR = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._~@-"
)
_ASCII_ALNUM = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
)
_MULTI_SEG_REL_RE = re.compile(
    r"(?:^|[\s\"'()\[\]{}:;,|`])"
    r"(?:\.\.?/)?[A-Za-z0-9._-]+(?:/[^\s/\\<>\"'():;,|`\[\]{}=*_]+)+$"
)
_ZH_SHORT_DIR_RE = re.compile(
    r"(?:^|[\s\"'()\[\]{}:;,|`])(?P<dir>[\u4e00-\u9fff]{1,4})$"
)
_ZH_PATH_LEAD_WORDS = (
    "请",
    "打开",
    "查看",
    "保存",
    "输出",
    "导出",
    "位于",
    "路径",
    "配置",
    "文件",
    "日志",
    "到",
    "为",
    "在",
    "于",
    "自",
    "从",
    "见",
    "是",
    "的",
)
_RELATIVE_DOC_EXT_RE = re.compile(
    r"(?ai:^[^\s<>\"'():;,|`\[\]{}]*\.(?:md|mdx|txt|html?|css|tsx?|jsx?|py|json|ya?ml|toml|svg|png)\b)"
)


def normalize_text(text: str) -> str:
    """Normalize text with NFKC and strip invisible format control characters."""
    return "".join(
        ch
        for ch in unicodedata.normalize("NFKC", text)
        if unicodedata.category(ch) != "Cf"
    )


def _normalize_for_match(text: str) -> str:
    normalized = normalize_text(text).translate(_HYPHEN_AND_APOS_MAP)
    return "".join(ch for ch in normalized if ch not in _STRIP_MATCH_CHARS)


def _strip_markdown_inline(text: str) -> str:
    without_links = _MD_LINK_RE.sub(r"\1", text)
    without_under = _MD_UNDER_RE.sub(r"\1", without_links)
    return _MD_DECOR_RE.sub("", without_under)


def _line_number(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def _is_name_token(token: str) -> bool:
    if len(token) < 2:
        return False
    if not (token[0].isalpha() and token[0].isupper()):
        return False
    if not token[-1].isalpha():
        return False
    if not all(ch.isalpha() or ch in ("'", "-") for ch in token):
        return False
    return token.upper() not in _NON_SURNAME_WORDS


def _extract_name_tokens(text: str, limit: int = 2) -> list[str]:
    tokens: list[str] = []
    index = 0
    length = len(text)
    while index < length and len(tokens) < limit:
        while index < length and text[index] in (" ", "\t"):
            index += 1
        start = index
        while index < length and (text[index].isalpha() or text[index] in ("'", "-")):
            index += 1
        if index == start:
            break
        tokens.append(text[start:index])
        if index < length and text[index] == "." and tokens[-1].lower() == "st":
            tokens[-1] = tokens[-1] + "."
            index += 1
    return tokens


def _looks_like_human_full_name(tail: str) -> bool:
    if not tail or _PRODUCT_SUFFIX_RE.match(tail):
        return False
    if tail.startswith("-"):
        tokens = _extract_name_tokens(tail[1:], limit=1)
        return bool(tokens) and _is_name_token(tokens[0])
    if tail[0] not in (" ", "\t"):
        return False
    tokens = _extract_name_tokens(tail, limit=2)
    if not tokens:
        return False
    first = tokens[0]
    if first.lower() in _NOBILITY_PREFIXES and len(tokens) >= 2:
        return _is_name_token(tokens[1])
    return _is_name_token(first)


def _is_exempt_product_prefix(prefix: str) -> bool:
    return bool(
        _PRODUCT_DATA_NOUN_RE.search(prefix) and not _PUBLISH_SUBJECT_RE.search(prefix)
    )


def _check_review_and_attribution(matched_text: str, field: str) -> None:
    plain = _strip_markdown_inline(matched_text)
    zh_match = _ZH_REVIEW_RE.search(plain)
    if zh_match:
        line = _line_number(plain, zh_match.start())
        raise ValueError(
            f"{field}, line {line}: remove internal review or attribution language."
        )

    en_match = _EN_REVIEW_RE.search(plain)
    if en_match:
        line = _line_number(plain, en_match.start())
        raise ValueError(
            f"{field}, line {line}: remove internal review or attribution language."
        )

    for author_match in _EN_AUTHOR_RE.finditer(plain):
        line_start = plain.rfind("\n", 0, author_match.start()) + 1
        prefix = plain[line_start : author_match.start()]
        if _is_exempt_product_prefix(prefix):
            continue
        line = _line_number(plain, author_match.start())
        raise ValueError(
            f"{field}, line {line}: remove internal review or attribution language."
        )

    for amb_match in _EN_AMBIGUOUS_ATTR_RE.finditer(plain):
        if amb_match.group("bot"):
            line = _line_number(plain, amb_match.start())
            raise ValueError(
                f"{field}, line {line}: remove internal review or attribution language."
            )
        if amb_match.group("verb").lower() in _AUTHOR_VERBS_LOWER:
            line_start = plain.rfind("\n", 0, amb_match.start()) + 1
            prefix = plain[line_start : amb_match.start()]
            if _is_exempt_product_prefix(prefix):
                continue
        line_end = plain.find("\n", amb_match.end())
        tail = plain[amb_match.end() : None if line_end == -1 else line_end]
        if _looks_like_human_full_name(tail):
            continue
        line = _line_number(plain, amb_match.start())
        raise ValueError(
            f"{field}, line {line}: remove internal review or attribution language."
        )

    for trailer_match in _TRAILER_RE.finditer(plain):
        display = trailer_match.group("display").strip()
        if not display:
            continue
        if _TRAILER_UNAMBIGUOUS_RE.search(display):
            line = _line_number(plain, trailer_match.start())
            raise ValueError(
                f"{field}, line {line}: remove internal review or attribution language."
            )
        amb_trailer = _TRAILER_AMBIGUOUS_RE.match(display)
        if amb_trailer and not _looks_like_human_full_name(amb_trailer.group("tail")):
            line = _line_number(plain, trailer_match.start())
            raise ValueError(
                f"{field}, line {line}: remove internal review or attribution language."
            )


def _is_relative_posix_candidate(
    text: str, start: int, end: int, root: str, slashes: str
) -> bool:
    if len(slashes) > 1 or start == 0:
        return False
    window_start = max(0, start - 64)
    prefix_chunk = text[window_start:start]
    nl = prefix_chunk.rfind("\n")
    prefix = prefix_chunk[nl + 1 :] if nl != -1 else prefix_chunk
    if not prefix or prefix.endswith("..."):
        return False
    prev = prefix[-1]
    if prev == "_":
        trimmed = prefix.rstrip("_")
        return bool(trimmed) and trimmed[-1] in _ASCII_ALNUM
    if prev in _ASCII_PATH_CHAR:
        return True
    if _MULTI_SEG_REL_RE.search(prefix):
        return True
    if root == "home":
        dir_match = _ZH_SHORT_DIR_RE.search(prefix)
        if dir_match is not None:
            folder = dir_match.group("dir")
            if not any(word in folder for word in _ZH_PATH_LEAD_WORDS):
                after_chunk = text[end : end + 96]
                nl_after = after_chunk.find("\n")
                after = after_chunk[:nl_after] if nl_after != -1 else after_chunk
                if _RELATIVE_DOC_EXT_RE.match(after):
                    return True
    return False


def _check_local_paths(raw_text: str, field: str) -> None:
    separated = _normalize_for_match(raw_text.translate(_FULLWIDTH_BREAK_MAP))
    direct_match = _HIGH_CONFIDENCE_PATH_RE.search(separated)
    if direct_match:
        line = _line_number(separated, direct_match.start())
        raise ValueError(f"{field}, line {line}: remove local path.")

    without_urls = _PUBLIC_URL_RE.sub(" ", separated)
    for match in _POSIX_CANDIDATE_RE.finditer(without_urls):
        if _is_relative_posix_candidate(
            without_urls,
            match.start(),
            match.end(),
            match.group("root"),
            match.group("slashes"),
        ):
            continue
        line = _line_number(without_urls, match.start())
        raise ValueError(f"{field}, line {line}: remove local path.")


def _is_visible_base(ch: str) -> bool:
    if ch in _BLANK_FILLERS:
        return False
    return unicodedata.category(ch)[0] in ("L", "N", "P", "S")


def validate_pr_title(title: str) -> None:
    """Validate Conventional Commits format and require visible title text."""
    if not isinstance(title, str):
        raise ValueError("Use a Conventional Commits title, e.g. fix(ui): align rows.")
    normalized_title = normalize_text(title)
    if (
        not TITLE.fullmatch(title)
        or not TITLE.fullmatch(normalized_title)
        or any(unicodedata.category(ch) in _FORBIDDEN_TITLE_CATEGORIES for ch in title)
        or any(
            unicodedata.category(ch) in _FORBIDDEN_TITLE_CATEGORIES
            for ch in normalized_title
        )
    ):
        raise ValueError("Use a Conventional Commits title, e.g. fix(ui): align rows.")
    description = normalized_title.split(": ", 1)[1]
    if not any(_is_visible_base(ch) for ch in description):
        raise ValueError("Use a Conventional Commits title, e.g. fix(ui): align rows.")


def _local_terms() -> tuple[str, ...]:
    """Optional per-user literal terms, one per line, never copied to CI."""
    path = Path.home() / ".config" / "git" / "public-text" / "terms.txt"
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return ()
    except (OSError, UnicodeError) as exc:
        raise ValueError("Cannot read local public-text rules.") from exc
    terms: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        folded = _normalize_for_match(stripped).casefold()
        if folded:
            terms.append(folded)
    return tuple(terms)


def check_public_text(text: str, field: str, *, local: bool = False) -> None:
    """Raise on the first match. Field names must come from the caller."""
    matched_text = _normalize_for_match(text)
    _check_review_and_attribution(matched_text, field)
    ip_match = _PRIVATE_IP_RE.search(matched_text)
    if ip_match:
        line = _line_number(matched_text, ip_match.start())
        raise ValueError(f"{field}, line {line}: remove private network address.")
    _check_local_paths(text, field)
    if local:
        folded = matched_text.casefold()
        if any(term in folded for term in _local_terms()):
            raise ValueError(f"{field}: remove a private term.")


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
    """Check every commit message in the full-SHA range base..head."""
    if not all(isinstance(s, str) and SHA.fullmatch(s) for s in (base, head)):
        raise ValueError("Expected full base and head commit IDs.")
    shallow = subprocess.check_output(
        ["git", "rev-parse", "--is-shallow-repository"], stderr=subprocess.PIPE
    )
    if shallow.strip() != b"false":
        raise ValueError("Fetch full history before checking PR commits.")
    _check_messages(f"{base}..{head}", local=local)


def check_commit_file(path: Path, *, local: bool = True) -> None:
    """Check a raw commit message file verbatim without stripping comments."""
    check_public_text(path.read_text(encoding="utf-8"), "Commit message", local=local)


def _split_lf_bytes(data: bytes) -> list[bytes]:
    if not data:
        return []
    parts = data.split(b"\n")
    lines = [part + b"\n" for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def _split_lf_str(text: str) -> list[str]:
    if not text:
        return []
    parts = text.split("\n")
    lines = [part + "\n" for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def _strip_crlf_bytes(raw_line: bytes) -> bytes:
    line = raw_line[:-1] if raw_line.endswith(b"\n") else raw_line
    if line.endswith(b"\r"):
        return line[:-1]
    return line


def _strip_crlf_str(line: str) -> str:
    bare = line[:-1] if line.endswith("\n") else line
    if bare.endswith("\r"):
        return bare[:-1]
    return bare


def _git_stripspace_strips_prefix(config_dir: Path, prefix: str) -> bool | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(config_dir), "stripspace", "-s"],
            input=prefix.encode("utf-8") + b" x\n",
            capture_output=True,
            check=False,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return result.stdout == b""


def _git_supports_comment_string(config_dir: Path) -> bool | None:
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(config_dir),
                "-c",
                "core.commentString=;;",
                "stripspace",
                "-s",
            ],
            input=b";; x\n; y\n",
            capture_output=True,
            check=False,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return result.stdout == b"; y\n"


def _parse_git_verbose(value: str | None) -> bool:
    if value is None:
        return True
    lowered = value.strip().lower()
    if lowered in {"true", "yes", "on"}:
        return True
    if lowered in {"false", "no", "off", ""}:
        return False
    try:
        return int(lowered) > 0
    except ValueError:
        return False


def _git_commit_hook_config(path: Path) -> tuple[str, str, bool]:
    parent = path.parent
    if parent.is_dir() and (
        (parent / "HEAD").is_file() or (parent / "config").is_file()
    ):
        config_dir = parent
    else:
        config_dir = Path.cwd()
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(config_dir),
                "config",
                "--null",
                "--get-regexp",
                r"^(commit\.(cleanup|verbose)|core\.comment(char|string))$",
            ],
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise ValueError("Cannot read Git commit configuration.") from exc
    if result.returncode == 1:
        return "default", "#", False
    if result.returncode != 0:
        raise ValueError("Cannot read Git commit configuration.")
    if not result.stdout:
        return "default", "#", False

    cleanup = "default"
    verbose = False
    comment_entries: list[tuple[str, str]] = []
    for record in result.stdout.rstrip(b"\x00").split(b"\x00"):
        if not record:
            continue
        if b"\n" not in record:
            key = record.decode("utf-8", errors="replace").lower()
            if key == "commit.verbose":
                verbose = _parse_git_verbose(None)
            continue
        raw_key, raw_value = record.split(b"\n", 1)
        key = raw_key.decode("utf-8", errors="replace").lower()
        value = raw_value.decode("utf-8", errors="replace")
        if key == "commit.cleanup":
            candidate = value.strip().lower()
            if candidate in _COMMIT_CLEANUP_MODES:
                cleanup = candidate
        elif key == "commit.verbose":
            verbose = _parse_git_verbose(value)
        elif key in {"core.commentchar", "core.commentstring"}:
            comment_entries.append((key, value))

    if not comment_entries:
        return cleanup, "#", verbose

    for key, value in reversed(comment_entries):
        if value.lower() == "auto":
            if key == "core.commentchar":
                return cleanup, "auto", verbose
            supported = _git_supports_comment_string(config_dir)
            if supported is None:
                raise ValueError("Cannot read Git commit configuration.")
            if supported:
                return cleanup, "auto", verbose
            continue
        if not value:
            continue
        stripped = _git_stripspace_strips_prefix(config_dir, value)
        if stripped is None:
            raise ValueError("Cannot read Git commit configuration.")
        if stripped:
            return cleanup, value, verbose
    return cleanup, "#", verbose


def _is_comment_line_bytes(raw_line: bytes, prefix: str) -> bool:
    return _strip_crlf_bytes(raw_line).startswith(prefix.encode("utf-8"))


def _is_scissors_line(raw_line: bytes, prefix: str) -> bool:
    prefix_bytes = prefix.encode("utf-8")
    body = _strip_crlf_bytes(raw_line).rstrip(b" \t")
    if prefix_bytes.endswith(b" ") and body == prefix_bytes + _SCISSORS_TAIL:
        return True
    return body == prefix_bytes + b" " + _SCISSORS_TAIL


def _find_scissors_index(raw_lines: list[bytes], comment_prefix: str) -> int | None:
    if comment_prefix == "auto":
        return None
    for index, line in enumerate(raw_lines):
        if _is_scissors_line(line, comment_prefix):
            return index
    return None


def _is_verbose_diff_after(
    raw_lines: list[bytes], scissors_idx: int, prefix: str
) -> bool:
    for raw_line in raw_lines[scissors_idx + 1 :]:
        if _is_comment_line_bytes(raw_line, prefix):
            continue
        bare = _strip_crlf_bytes(raw_line)
        if not bare:
            continue
        return bare.startswith(_VERBOSE_DIFF_PREFIXES)
    return False


def _strip_comment_lines(text: str, prefix: str) -> str:
    return "".join(
        line
        for line in _split_lf_str(text)
        if not _strip_crlf_str(line).startswith(prefix)
    )


def _effective_cleanup_mode(cleanup: str, *, editor_used: bool) -> str:
    mode = cleanup.lower()
    if mode not in _COMMIT_CLEANUP_MODES:
        mode = "default"
    if not editor_used and mode in {"default", "scissors"}:
        return "whitespace"
    if mode == "default":
        return "strip"
    return mode


def clean_git_commit_message(
    raw_bytes: bytes,
    *,
    cleanup: str = "default",
    comment_prefix: str = "#",
    editor_used: bool = True,
    verbose: bool = False,
) -> str:
    """Apply Git commit-msg cleanup semantics before checking public text."""
    mode = _effective_cleanup_mode(cleanup, editor_used=editor_used)
    raw_lines = _split_lf_bytes(raw_bytes)
    scissors_idx = _find_scissors_index(raw_lines, comment_prefix)
    if (
        scissors_idx is not None
        and editor_used
        and (
            mode == "scissors"
            or (
                verbose
                and _is_verbose_diff_after(raw_lines, scissors_idx, comment_prefix)
            )
        )
    ):
        raw_lines = raw_lines[:scissors_idx]

    text = b"".join(raw_lines).decode("utf-8")
    if mode == "strip" and comment_prefix != "auto":
        return _strip_comment_lines(text, comment_prefix)
    return text


def _commit_hook_texts(
    raw_bytes: bytes,
    *,
    cleanup: str = "default",
    comment_prefix: str = "#",
    editor_used: bool = True,
    verbose: bool = False,
) -> list[str]:
    primary = clean_git_commit_message(
        raw_bytes,
        cleanup=cleanup,
        comment_prefix=comment_prefix,
        editor_used=editor_used,
        verbose=verbose,
    )
    texts = [primary]
    mode = _effective_cleanup_mode(cleanup, editor_used=editor_used)
    if mode == "strip" and comment_prefix == "auto":
        lines = _split_lf_str(primary)
        texts.extend(
            _strip_comment_lines(primary, candidate)
            for candidate in _AUTO_COMMENT_CHARS
            if any(_strip_crlf_str(line).startswith(candidate) for line in lines)
        )
    return texts


def check_commit_hook(path: Path, *, local: bool = True) -> None:
    """Check a Git commit-msg hook file using repository cleanup and comment config."""
    cleanup, comment_prefix, verbose = _git_commit_hook_config(path)
    editor_used = os.environ.get("GIT_EDITOR") != ":"
    for text in _commit_hook_texts(
        path.read_bytes(),
        cleanup=cleanup,
        comment_prefix=comment_prefix,
        editor_used=editor_used,
        verbose=verbose,
    ):
        check_public_text(text, "Commit message", local=local)


def check_pr(title: str, body: str | None, *, local: bool = False) -> None:
    """Validate a PR title and check both title and description."""
    validate_pr_title(title)
    if body is not None and not isinstance(body, str):
        raise ValueError("Invalid PR description.")
    check_public_text(title, "PR title", local=local)
    check_public_text(body or "", "PR description", local=local)


def check_review(body_file: Path | None, comments_file: Path | None) -> None:
    """Check an outgoing review body file and/or inline comments JSON file."""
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


class _SafeArgumentParser(argparse.ArgumentParser):
    def fail(self, message: str) -> NoReturn:
        self.exit(2, f"{self.prog}: error: {message}\n")

    def error(self, message: str) -> NoReturn:
        trusted_flag = ""
        if message.startswith("argument ") and ": " in message:
            candidate = message[len("argument ") : message.index(": ")]
            if candidate in self._option_string_actions:
                trusted_flag = candidate
        if "unrecognized arguments:" in message:
            safe = (
                "Unrecognized or extra arguments. Quote flag values and check --help."
            )
        elif "not allowed with argument" in message:
            safe = "Conflicting input options. Choose only one input source."
        elif "expected one argument" in message:
            safe = (
                f"argument {trusted_flag}: expected one argument."
                if trusted_flag
                else "Missing required argument value. Check --help."
            )
        elif "ignored explicit argument" in message:
            safe = (
                f"Boolean option {trusted_flag} does not take a value."
                if trusted_flag
                else "Boolean option does not take a value."
            )
        else:
            safe = "Invalid command-line arguments. Check --help."
        self.fail(safe)


class _StoreOnceAction(argparse.Action):
    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        if getattr(namespace, self.dest, None) is not None:
            flag = option_string or self.dest
            if isinstance(parser, _SafeArgumentParser):
                parser.fail(f"{flag} may only be specified once.")
            parser.error(f"{flag} may only be specified once.")
        setattr(namespace, self.dest, values)


def main(argv: Sequence[str] | None = None) -> int:
    """Check outgoing messages only. Never walk repository files or read diffs."""
    parser = _SafeArgumentParser(description=main.__doc__, allow_abbrev=False)
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--commit",
        action=_StoreOnceAction,
        help="Check one complete commit message (HEAD or full SHA)",
    )
    source.add_argument(
        "--commit-file",
        action=_StoreOnceAction,
        type=Path,
        help="Check a raw commit message file verbatim without stripping comments",
    )
    source.add_argument(
        "--commit-hook",
        action=_StoreOnceAction,
        type=Path,
        help="Check a Git commit-msg hook file using Git cleanup and comment settings",
    )
    source.add_argument(
        "--event",
        action=_StoreOnceAction,
        type=Path,
        help="GitHub pull_request event JSON",
    )
    source.add_argument(
        "--title",
        action=_StoreOnceAction,
        help="PR draft title",
    )
    source.add_argument(
        "--review-file",
        action=_StoreOnceAction,
        type=Path,
        help="Review body to publish",
    )
    parser.add_argument(
        "--comments-file",
        action=_StoreOnceAction,
        type=Path,
        help="Outgoing review comments as a JSON array of objects with a body",
    )
    parser.add_argument(
        "--body-file",
        action=_StoreOnceAction,
        type=Path,
        help="PR description to publish",
    )
    parser.add_argument(
        "--base",
        action=_StoreOnceAction,
        help="Base full commit SHA when checking PR commits with --title and --body-file",
    )
    parser.add_argument(
        "--head",
        action=_StoreOnceAction,
        help="Head full commit SHA when checking PR commits with --title and --body-file",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress the success message (useful for Git hooks)",
    )
    args = parser.parse_args(argv)
    if (args.title is None) != (args.body_file is None):
        parser.fail("Supply --title and --body-file together.")
    if args.comments_file is not None and any(
        value is not None
        for value in (
            args.commit,
            args.commit_file,
            args.commit_hook,
            args.event,
            args.title,
        )
    ):
        parser.fail("--comments-file is only valid for a review.")
    if (args.base is not None or args.head is not None) and (
        args.title is None or args.base is None or args.head is None
    ):
        parser.fail("Supply --base and --head together with a PR draft.")
    try:
        if args.commit is not None:
            if args.commit != "HEAD" and not SHA.fullmatch(args.commit):
                parser.fail("--commit requires HEAD or a full commit ID.")
            _check_messages("-1", args.commit, local=True)
        elif args.commit_file is not None:
            check_commit_file(args.commit_file, local=True)
        elif args.commit_hook is not None:
            check_commit_hook(args.commit_hook, local=True)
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
            parser.fail("Select a commit, PR draft, pull_request event, or review.")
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
    if not args.quiet:
        print("Public text checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
