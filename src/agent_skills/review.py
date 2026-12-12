#!/usr/bin/env python3
"""Fast, API-only Gitea pull-request review helper."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, urlparse

if __package__ in {None, ""}:
    _here = Path(__file__).resolve()
    sys.path.insert(0, str(_here.parent))
    sys.path.insert(0, str(_here.parents[1]))

from agent_skills._gitea import (
    MAX_API_PAGES,
    PAGE_SIZE,
    KeepAliveGiteaHTTP,
    api_response_body,
    api_response_status,
    build_api_command,
    effective_http_port,
    http_profile_for,
    is_network_error,
    matching_profiles,
    paginate_list,
)
from agent_skills.public_text import check_public_text

MAX_FILE_PAGES = 8
SNAPSHOT_VERSION = 2
MAX_REVIEW_BODY_CHARS = 4_000
NON_SUBMITTED_REVIEW_STATES = frozenset({"PENDING", "REQUEST_REVIEW"})
GIT_C_ESCAPES = {
    "a": 7,
    "b": 8,
    "f": 12,
    "n": 10,
    "r": 13,
    "t": 9,
    "v": 11,
    "\\": 92,
    '"': 34,
}
_ISSUE_SCAN = re.compile(
    r"```.*?```|`[^`]*`|https?://\S+"
    r"|(?<![\w./-])(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)#(?P<xnum>[1-9]\d*)\b"
    r"|(?<![\w/#-])#(?P<num>[1-9]\d*)\b",
    re.DOTALL,
)
_MD_BACKTICK = re.compile(r"`([^`]+\.md)`")
_HIGH_RISK_PARTS = frozenset(
    {
        "api",
        "auth",
        "security",
        "crypto",
        "permission",
        "permissions",
        "migration",
        "migrations",
        "sql",
        "schema",
        "billing",
        "payment",
        "payments",
        "deploy",
        "infra",
        "k8s",
        "helm",
        "terraform",
        "docker",
    }
)
_CONFIG_EXTS = frozenset(
    {".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".env", ".json"}
)
_GENERATED = (
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "poetry.lock",
    "uv.lock",
    "cargo.lock",
    "go.sum",
    ".min.js",
    ".min.css",
    ".pb.go",
    "_pb2.py",
)


@dataclass(frozen=True)
class PullRef:
    host: str
    owner: str
    repo: str
    index: int
    url: str
    port: int | None = None

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repo}"

    @property
    def instance_url(self) -> str:
        suffix = f"/{self.owner}/{self.repo}/pulls/{self.index}"
        if self.url.endswith(suffix):
            return self.url[: -len(suffix)]
        parsed = urlparse(self.url)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
        port_part = f":{self.port}" if self.port is not None else ""
        return f"https://{self.host}{port_part}"


def parse_pull_url(value: str) -> PullRef:
    p = urlparse(value.strip())
    parts = [x for x in p.path.split("/") if x]
    if p.scheme not in {"http", "https"} or not p.hostname or "pulls" not in parts:
        raise ValueError(f"Unable to parse Gitea PR URL: {value}")
    idx = len(parts) - 1 - parts[::-1].index("pulls")
    if idx < 2 or idx + 1 >= len(parts) or not parts[idx + 1].isdigit():
        raise ValueError(f"Unable to parse Gitea PR URL: {value}")
    owner, repo, num = parts[idx - 2], parts[idx - 1], int(parts[idx + 1])
    prefix = f"/{'/'.join(parts[: idx - 2])}" if idx > 2 else ""
    return PullRef(
        p.hostname.lower(),
        owner,
        repo,
        num,
        f"{p.scheme}://{p.netloc}{prefix}/{owner}/{repo}/pulls/{num}",
        effective_http_port(p),
    )


def cache_root() -> Path:
    if cfg := os.environ.get("GITEA_REVIEW_CACHE"):
        return Path(cfg).expanduser()
    xdg = os.environ.get("XDG_CACHE_HOME")
    return (Path(xdg).expanduser() if xdg else Path.home() / ".cache") / "gitea-review"


def safe_part(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip(".") or "_"


def worker_name_for(pull: PullRef) -> str:
    o = re.sub(r"[^a-z0-9]+", "_", pull.owner.lower()).strip("_") or "owner"
    r = re.sub(r"[^a-z0-9]+", "_", pull.repo.lower()).strip("_") or "repo"
    return f"review_{o}_{r}_{pull.index}"


def resolve_auth(pull: PullRef, requested: str | None) -> dict[str, Any]:
    candidates = matching_profiles(
        pull.host,
        pull.instance_url,
        requested,
        "PR host",
        lambda cmd: subprocess.run(cmd, text=True, capture_output=True, check=False),
        RuntimeError,
    )
    cli = candidates[0]["cli"]
    errors: dict[str, str] = {}
    net_err: str | None = None
    accessible: list[dict[str, Any]] = []
    for prof in candidates:
        login_key = str(prof["name"])
        cmd = build_api_command(
            prof,
            f"/repos/{pull.slug}",
            include=(cli == "gt"),
        )
        p = subprocess.run(
            cmd,
            text=True,
            capture_output=True,
            check=False,
        )
        detail = p.stderr.strip() or p.stdout.strip()
        if p.returncode or (api_response_status(p) or 0) >= 400:
            if is_network_error(detail):
                net_err = net_err or detail
            errors[login_key] = detail
            continue
        raw_body = api_response_body(p)
        try:
            repo = json.loads(raw_body)
        except json.JSONDecodeError:
            errors[login_key] = "Gitea returned invalid JSON"
            continue
        if not isinstance(repo, dict):
            errors[login_key] = "Gitea returned unexpected data"
        elif (msg := str(repo.get("message") or "")) and is_network_error(msg):
            net_err, errors[login_key] = (net_err or msg), msg
        elif str(repo.get("full_name") or "").casefold() == pull.slug.casefold():
            accessible.append(prof)
        else:
            errors[login_key] = str(repo.get("message") or "repository not found")
    if len(accessible) > 1:
        names = ", ".join(str(p["name"]) for p in accessible)
        raise RuntimeError(
            f"multiple {cli} logins can access {pull.slug}: {names}; pass --login"
        )
    if accessible:
        return accessible[0]
    if net_err is not None:
        raise RuntimeError(
            f"network_access_required: check network connectivity or rerun with network access enabled: {net_err}"
        )
    raise RuntimeError(
        f"no {cli} login can access {pull.slug}; pass --login. {'; '.join(f'{k}: {v}' for k, v in errors.items())}"
    )


class GiteaClient:
    def __init__(self, pull: PullRef, profile: dict[str, Any]) -> None:
        self.pull = pull
        self.auth_profile = profile
        self.login = str(profile["name"])
        self.cli = str(profile["cli"])
        self.http_profile = http_profile_for(profile)

    def run(self, *args: str, retries: int = 2) -> str:
        cmd, last = [self.cli, *args], ""
        for attempt in range(retries + 1):
            p = subprocess.run(
                cmd,
                check=False,
                capture_output=True,
                text=True,
            )
            status = api_response_status(p) if "--include" in args else None
            if p.returncode == 0 and (status is None or status < 400):
                return p.stdout
            if status == 404:
                raise FileNotFoundError(f"Gitea HTTP 404: {args[-1]}")
            last = (p.stderr or p.stdout).strip()
            if is_network_error(last):
                raise RuntimeError(
                    f"network_access_required: check network connectivity or rerun with network access enabled: {last}"
                )
            if attempt < retries:
                time.sleep(0.4 * (2**attempt))
        raise RuntimeError(f"{self.cli} command failed: {' '.join(cmd[:3])}: {last}")

    def api_text(self, endpoint: str) -> str:
        if prof := self.http_profile:
            try:
                status, raw = KeepAliveGiteaHTTP.request(prof, endpoint, retries=2)
            except OSError as exc:
                prefix = (
                    "network_access_required: "
                    if is_network_error(str(exc))
                    else "Gitea HTTP request failed: "
                )
                raise RuntimeError(f"{prefix}{endpoint}: {exc}") from exc
            if status == 404:
                raise FileNotFoundError(endpoint)
            if status >= 400:
                raise RuntimeError(f"Gitea HTTP {status}: {raw.strip()}")
            return raw
        cmd = build_api_command(
            self.auth_profile,
            endpoint,
            include=(self.cli == "gt"),
            repo=self.pull.slug,
        )
        return self.run(*cmd[1:])

    def api_json(self, endpoint: str) -> Any:
        try:
            val = json.loads(self.api_text(endpoint))
        except json.JSONDecodeError as err:
            raise RuntimeError(f"Gitea returned invalid JSON: {endpoint}") from err
        if isinstance(val, dict) and val.get("message") == "not found":
            raise FileNotFoundError(endpoint)
        if isinstance(val, dict) and is_network_error(str(val.get("message") or "")):
            raise RuntimeError(f"network_access_required: {val['message']}")
        return val

    def api_paginated(
        self,
        endpoint: str,
        *,
        page_size: int = PAGE_SIZE,
        max_pages: int = MAX_API_PAGES,
    ) -> list[Any]:
        return paginate_list(
            self.api_json,
            endpoint,
            RuntimeError,
            page_size=page_size,
            max_pages=max_pages,
        )

    def raw_optional(self, path: str, ref: str) -> str | None:
        try:
            out = self.api_text(
                f"/repos/{self.pull.slug}/raw/{quote(path.lstrip('/'), safe='/')}?ref={quote(ref, safe='')}"
            )
        except FileNotFoundError:
            return None
        except RuntimeError as exc:
            if "network_access_required" in str(exc):
                raise
            return None
        if out.lstrip().startswith("{"):
            try:
                parsed = json.loads(out)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict) and (msg := str(parsed.get("message") or "")):
                if is_network_error(msg):
                    raise RuntimeError(f"network_access_required: {msg}")
                return None
        return out


def pr_endpoint(pull: PullRef) -> str:
    return f"/repos/{pull.slug}/pulls/{pull.index}"


def extract_issue_refs(body: str, current: PullRef) -> list[tuple[str, str, int]]:
    refs: set[tuple[str, str, int]] = set()
    for m in _ISSUE_SCAN.finditer(body):
        if xnum := m.group("xnum"):
            refs.add((m.group("owner"), m.group("repo"), int(xnum)))
        elif num := m.group("num"):
            refs.add((current.owner, current.repo, int(num)))
    return sorted(refs)


def unescape_git_path(token: str) -> str:
    val = token.strip()
    if not (len(val) >= 2 and val[0] == '"' and val[-1] == '"'):
        return val
    inner, raw, i, n = val[1:-1], bytearray(), 0, len(val) - 2
    while i < n:
        ch = inner[i]
        if ch != "\\" or i + 1 >= n:
            raw.extend(ch.encode("utf-8"))
            i += 1
        elif (nxt := inner[i + 1]) in GIT_C_ESCAPES:
            raw.append(GIT_C_ESCAPES[nxt])
            i += 2
        elif (
            len(octal := inner[i + 1 : i + 4]) == 3
            and all(d in "01234567" for d in octal)
            and int(octal, 8) <= 0xFF
        ):
            raw.append(int(octal, 8))
            i += 4
        else:
            raw.extend(nxt.encode("utf-8"))
            i += 2
    return raw.decode("utf-8", errors="replace")


def strip_diff_prefix(path: str) -> str:
    return path[2:] if path.startswith(("a/", "b/")) else path


def parse_header_path(raw_value: str, *, strip_ab: bool = True) -> str | None:
    val = raw_value.rstrip("\r\n").removesuffix("\t")
    if not val or val == "/dev/null":
        return None
    u = unescape_git_path(val)
    return strip_diff_prefix(u) if strip_ab else u


def parse_diff_git_line(line: str) -> str | None:
    rest = line[11:].rstrip("\r\n")
    if not rest:
        return None
    if rest.startswith('"') or ' "' in rest:
        tokens, i, n = [], 0, len(rest)
        while i < n:
            while i < n and rest[i] == " ":
                i += 1
            if i >= n:
                break
            start = i
            if rest[i] == '"':
                i += 1
                while i < n:
                    if rest[i] == "\\" and i + 1 < n:
                        i += 2
                    elif rest[i] == '"':
                        i += 1
                        break
                    else:
                        i += 1
            else:
                while i < n and rest[i] != " ":
                    i += 1
            tokens.append(rest[start:i])
        return (
            strip_diff_prefix(unescape_git_path(tokens[-1]))
            if len(tokens) >= 2
            else None
        )
    if rest.startswith("a/"):
        pos = 2
        while (pos := rest.find(" b/", pos)) != -1:
            if rest[2:pos] == rest[pos + 3 :]:
                return rest[pos + 3 :]
            pos += 1
        if (last := rest.rfind(" b/")) != -1:
            return rest[last + 3 :]
    parts = rest.split(" ")
    return strip_diff_prefix(parts[1]) if len(parts) == 2 else None


def section_path_from_chunk(chunk: str) -> str | None:
    deleted, nl0 = None, chunk.find("\n")
    first, pos, n = (
        (chunk if nl0 == -1 else chunk[:nl0]),
        (len(chunk) if nl0 == -1 else nl0 + 1),
        len(chunk),
    )
    while pos < n:
        nl = chunk.find("\n", pos)
        line = chunk[pos:] if nl == -1 else chunk[pos:nl]
        pos = n if nl == -1 else nl + 1
        if (
            line.startswith("+++ ")
            and (t := parse_header_path(line[4:], strip_ab=True)) is not None
        ):
            return t
        if (
            line.startswith("rename to ")
            and (t := parse_header_path(line[10:], strip_ab=False)) is not None
        ):
            return t
        if (
            line.startswith("copy to ")
            and (t := parse_header_path(line[8:], strip_ab=False)) is not None
        ):
            return t
        if line.startswith("--- ") and deleted is None:
            deleted = parse_header_path(line[4:], strip_ab=True)
        elif line.startswith("@@ "):
            break
    return deleted if deleted is not None else parse_diff_git_line(first)


def split_diff(diff: str) -> dict[str, str]:
    if not diff:
        return {}
    starts: list[int] = []
    if diff.startswith("diff --git "):
        starts.append(0)
        pos = 11
    else:
        pos = 0
    marker = "\ndiff --git "
    while (idx := diff.find(marker, pos)) != -1:
        starts.append(idx + 1)
        pos = idx + 12
    out: dict[str, str] = {}
    n = len(diff)
    for i, s in enumerate(starts):
        chunk = diff[s : starts[i + 1] if i + 1 < len(starts) else n]
        if (path := section_path_from_chunk(chunk)) is not None:
            out[path] = chunk
    return out


def risk_tags(path: str) -> list[str]:
    low, pure = path.lower(), PurePosixPath(path.lower())
    parts, tags = set(pure.parts), []
    if any(low.endswith(g) or pure.name == g for g in _GENERATED):
        tags.append("generated")
    if (
        parts & _HIGH_RISK_PARTS
        or "dockerfile" in pure.name
        or ".github" in parts
        or ".gitea" in parts
    ):
        tags.append("high-risk")
    if pure.suffix in _CONFIG_EXTS:
        tags.append("config")
    if pure.suffix in {".md", ".rst", ".txt"} or "docs" in parts:
        tags.append("docs")
    if (
        parts & {"test", "tests"}
        or pure.name.startswith("test_")
        or ".test." in pure.name
        or ".spec." in pure.name
    ):
        tags.append("test")
    return tags


def file_score(file: dict[str, Any]) -> int:
    tags = set(file.get("risk_tags") or [])
    score = (
        10
        + (30 if "high-risk" in tags else 0)
        + (15 if "config" in tags else 0)
        - (5 if "test" in tags else 0)
        - (50 if "generated" in tags else 0)
        - (15 if tags == {"docs"} else 0)
    )
    return score + min(int(file.get("changes") or 0), 500) // 50


def compact_review(review: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": review.get("id"),
        "reviewer": _reviewer_name(review),
        "state": review.get("state"),
        "dismissed": bool(review.get("dismissed")),
        "commit_id": review.get("commit_id") or review.get("commitId"),
        "submitted_at": review.get("submitted_at") or review.get("created_at"),
        "body": review.get("body") or "",
    }


def _reviewer_name(review: dict[str, Any]) -> str:
    rev = review.get("reviewer") or review.get("user") or {}
    return str(
        (rev.get("login") or rev.get("username") or rev.get("name") or "")
        if isinstance(rev, dict)
        else (rev or "")
    )


def latest_own_review(
    reviews: list[dict[str, Any]], reviewer_login: str
) -> dict[str, Any] | None:
    target = reviewer_login.lower()
    own = [
        (int(r.get("id") or 0), idx, r)
        for idx, r in enumerate(reviews)
        if _reviewer_name(r).lower() == target
        and str(r.get("state") or "").upper() not in NON_SUBMITTED_REVIEW_STATES
    ]
    return max(own, key=lambda x: (x[0], x[1]))[2] if own else None


def bounded_review_history(
    reviews: list[dict[str, Any]], reviewer_login: str, limit: int = 6
) -> list[dict[str, Any]]:
    recent = list(reviews[-limit:])
    own = latest_own_review(reviews, reviewer_login)
    if (
        own
        and own not in recent
        and not any(
            r.get("id") is not None and r.get("id") == own.get("id") for r in recent
        )
    ):
        recent = [own, *recent[-(limit - 1) :]] if limit > 1 else [own]
    return recent


def choose_review_profile(
    stats: dict[str, Any], own_review: dict[str, Any] | None, head_sha: str
) -> dict[str, Any]:
    if own_review and own_review.get("commit_id") == head_sha:
        return {
            "lane": "focused-rereview",
            "reason": "Latest own review already targets this head.",
            "patch_mode": "none",
            "max_supplemental_rounds": 1,
            "size": "small",
            "worker": {"capability_tier": "standard"},
        }
    f, ln, hr = (
        int(stats.get("files") or 0),
        int(stats.get("changed_lines") or 0),
        int(stats.get("high_risk_files") or 0),
    )
    if f <= 20 and ln <= 800 and hr <= 2:
        return {
            "lane": "fast",
            "reason": "Small change set (<=20 files, <=800 lines, <=2 high-risk).",
            "patch_mode": "review-set",
            "max_supplemental_rounds": 1,
            "size": "small",
            "worker": {"capability_tier": "standard"},
        }
    if f <= 50 and ln <= 3_000 and hr <= 10:
        return {
            "lane": "medium",
            "reason": "Medium change set (<=50 files, <=3000 lines, <=10 high-risk).",
            "patch_mode": "high-risk",
            "max_supplemental_rounds": 1,
            "size": "medium",
            "worker": {"capability_tier": "advanced"},
        }
    return {
        "lane": "large",
        "reason": "Large or cross-cutting change set.",
        "patch_mode": "high-risk",
        "max_supplemental_rounds": 1,
        "size": "large",
        "worker": {"capability_tier": "highest"},
    }


def compact_snapshot(bundle: dict[str, Any], reviewer_login: str) -> dict[str, Any]:
    revs = bundle.get("reviews", [])
    own = latest_own_review(revs, reviewer_login)
    sel = ([own] if own else []) + [
        r for r in revs[-3:] if not own or r.get("id") != own.get("id")
    ]
    return {
        k: bundle.get(k)
        for k in (
            "pr",
            "review_profile",
            "stats",
            "files",
            "issues",
            "since_last_own_review",
            "commands",
            "cache",
        )
    } | {
        "schema_version": SNAPSHOT_VERSION,
        "reviewer_login": reviewer_login,
        "commits": bundle.get("commits", [])[-10:],
        "reviews": sel[:4],
    }


def select_review_files(files: list[dict[str, Any]]) -> list[str]:
    return [
        str(f["filename"])
        for f in files
        if f.get("filename") and "generated" not in (f.get("risk_tags") or [])
    ]


def fetch_file_pages(client: GiteaClient) -> list[dict[str, Any]]:
    ep = f"{pr_endpoint(client.pull)}/files"
    first = client.api_json(f"{ep}?page=1&limit={PAGE_SIZE}")
    if not isinstance(first, list):
        raise RuntimeError("Unexpected PR files payload format")
    pages = list(first)
    if len(first) == PAGE_SIZE:
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=MAX_FILE_PAGES - 1
        ) as pool:
            for fut in [
                pool.submit(client.api_json, f"{ep}?page={p}&limit={PAGE_SIZE}")
                for p in range(2, MAX_FILE_PAGES + 1)
            ]:
                batch = fut.result()
                if not isinstance(batch, list):
                    raise RuntimeError("Unexpected PR files payload format")
                pages.extend(batch)
                if len(batch) < PAGE_SIZE:
                    break
    if len(pages) >= PAGE_SIZE * MAX_FILE_PAGES:
        raise RuntimeError(f"PR exceeds {PAGE_SIZE * MAX_FILE_PAGES} files")
    return pages


def fetch_issues(
    client: GiteaClient,
    refs: Iterable[tuple[str, str, int]],
) -> list[dict[str, Any]]:
    ref_list = list(refs)
    if not ref_list:
        return []

    def one(ref: tuple[str, str, int]) -> dict[str, Any] | None:
        o, r, n = ref
        try:
            v = client.api_json(f"/repos/{o}/{r}/issues/{n}")
        except FileNotFoundError:
            return None
        except RuntimeError as exc:
            if "network_access_required" in str(exc):
                raise
            return None
        if not isinstance(v, dict) or (v.get("message") and not v.get("title")):
            return None
        return {
            "repo": f"{o}/{r}",
            "number": n,
            "title": v.get("title"),
            "state": v.get("state"),
            "updated_at": v.get("updated_at"),
            "body": v.get("body") or "",
            "url": v.get("html_url") or v.get("url"),
        }

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=min(8, len(ref_list))
    ) as pool:
        return [x for x in pool.map(one, ref_list) if x is not None]


def is_safe_repo_markdown_path(value: str) -> bool:
    if not value or value.startswith(("http://", "https://", "/")):
        return False
    if any(
        ord(c) < 0x20 or ord(c) == 0x7F or c in (" ", "\\", "#", "?") for c in value
    ):
        return False
    low = value.lower()
    if any(t in low for t in ("%2e", "%2f", "%5c")) or not low.endswith(".md"):
        return False
    parts = PurePosixPath(value).parts
    return bool(parts) and all(p not in {".", ".."} for p in parts)


def instruction_candidates(files: list[dict[str, Any]], root_text: str) -> list[str]:
    paths = {"AGENTS.md"} | {
        str(PurePosixPath(*parts[:i]) / "AGENTS.md")
        for f in files
        for parts in [PurePosixPath(str(f.get("filename") or "")).parts[:-1]]
        for i in range(1, len(parts) + 1)
    }
    paths |= {
        v for v in _MD_BACKTICK.findall(root_text) if is_safe_repo_markdown_path(v)
    }
    return sorted(paths)[:30]


def normalize_file_entry(
    item: dict[str, Any], *, patch_chars: int | None = None
) -> dict[str, Any]:
    path, adds, dels = (
        str(item.get("filename") or ""),
        int(item.get("additions") or 0),
        int(item.get("deletions") or 0),
    )
    entry: dict[str, Any] = {
        "filename": path,
        "status": item.get("status"),
        "additions": adds,
        "deletions": dels,
        "changes": int(item.get("changes") or (adds + dels)),
        "risk_tags": risk_tags(path),
    }
    if patch_chars is not None:
        entry["patch_chars"] = patch_chars
    entry["risk_score"] = file_score(entry)
    return entry


def pull_cache_dir(pull: PullRef) -> Path:
    instance = hashlib.sha256(pull.instance_url.encode()).hexdigest()[:16]
    return (
        cache_root()
        / f"{safe_part(pull.host)}-{instance}"
        / safe_part(pull.owner)
        / safe_part(pull.repo)
        / str(pull.index)
    )


def cache_dir_for(pull: PullRef, head_sha: str) -> Path:
    return pull_cache_dir(pull) / safe_part(head_sha)


def change_stats(files: list[dict[str, Any]], diff_chars: int | None) -> dict[str, Any]:
    additions = sum(i["additions"] for i in files)
    deletions = sum(i["deletions"] for i in files)
    return {
        "files": len(files),
        "additions": additions,
        "deletions": deletions,
        "changed_lines": additions + deletions,
        "diff_chars": diff_chars,
        "high_risk_files": sum(i["risk_score"] >= 30 for i in files),
    }


def reviewer_and_head(user: dict[str, Any], pr: dict[str, Any]) -> tuple[str, str]:
    reviewer = str(user.get("login") or user.get("username") or "").strip()
    head = pr["head"]["sha"]
    if not reviewer or not head:
        raise RuntimeError("Unable to identify current Gitea user or PR head SHA")
    return reviewer, head


def classify_pull(client: GiteaClient) -> dict[str, Any]:
    pull = client.pull
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        uf, pf, ff, rf = (
            pool.submit(client.api_json, "/user"),
            pool.submit(client.api_json, pr_endpoint(pull)),
            pool.submit(fetch_file_pages, client),
            pool.submit(fetch_reviews, client),
        )
        user, pr, files, reviews = (
            uf.result(),
            normalize_pr(pf.result(), pull),
            ff.result(),
            rf.result(),
        )
    reviewer, head = reviewer_and_head(user, pr)
    stats = change_stats([normalize_file_entry(i) for i in files], None)
    return {
        "login": client.login,
        "worker_name": worker_name_for(pull),
        "pr": {"url": pr["url"], "head": pr["head"]},
        "review_profile": choose_review_profile(
            stats,
            latest_own_review([compact_review(r) for r in reviews], reviewer),
            head,
        ),
        "stats": stats,
        "cache_reused": False,
    }


def write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write_json(path: Path, value: Any) -> None:
    write_text_atomic(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def normalize_pr(value: dict[str, Any], pull: PullRef) -> dict[str, Any]:
    b, h = value.get("base") or {}, value.get("head") or {}
    return {
        "number": value.get("number") or pull.index,
        "title": value.get("title") or "",
        "body": value.get("body") or "",
        "state": value.get("state"),
        "draft": bool(value.get("draft")),
        "mergeable": value.get("mergeable"),
        "updated_at": value.get("updated_at"),
        "url": value.get("html_url") or pull.url,
        "base": {"ref": b.get("ref"), "sha": b.get("sha")},
        "head": {"ref": h.get("ref"), "sha": h.get("sha")},
    }


def fetch_reviews(client: GiteaClient) -> list[dict[str, Any]]:
    return client.api_paginated(f"{pr_endpoint(client.pull)}/reviews")


def fetch_commits(client: GiteaClient) -> list[dict[str, Any]]:
    return client.api_paginated(f"{pr_endpoint(client.pull)}/commits")


def fetch_compare(
    client: GiteaClient, prev_sha: str | None, head_sha: str
) -> dict[str, Any] | None:
    if not prev_sha or prev_sha == head_sha:
        return None
    data = client.api_json(
        f"/repos/{client.pull.slug}/compare/{quote(prev_sha, safe='')}...{quote(head_sha, safe='')}"
    )
    if not isinstance(data, dict):
        return None
    return {
        "from": prev_sha,
        "to": head_sha,
        "total_commits": data.get("total_commits"),
        "files": [
            {"filename": f.get("filename"), "status": f.get("status")}
            for f in (data.get("files") or [])
            if isinstance(f, dict)
        ],
    }


def cache_matches_pr(bundle: dict[str, Any], pr: dict[str, Any]) -> bool:
    cached = bundle.get("pr")
    base = pr["base"]
    return (
        bundle.get("schema_version") == SNAPSHOT_VERSION
        and isinstance(cached, dict)
        and cached.get("number") == pr["number"]
        and cached.get("head") == pr["head"]
        and bool(base.get("ref") and base.get("sha"))
        and cached.get("base") == base
        and isinstance(bundle.get("files"), list)
        and isinstance(bundle.get("stats"), dict)
        and "changed_lines" in bundle["stats"]
        and isinstance(bundle.get("instructions"), dict)
        and isinstance(bundle.get("commits"), list)
    )


def fetch_review_context(client: GiteaClient) -> tuple[str, dict[str, Any], str]:
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        uf = pool.submit(client.api_json, "/user")
        pf = pool.submit(client.api_json, pr_endpoint(client.pull))
        pr = normalize_pr(pf.result(), client.pull)
        reviewer, head = reviewer_and_head(uf.result(), pr)
    return reviewer, pr, head


def build_snapshot(client: GiteaClient, refresh: bool) -> dict[str, Any]:
    pull = client.pull
    reviewer, pr, head = fetch_review_context(client)
    target = cache_dir_for(pull, head)
    bpath, dpath = target / "bundle.json", target / "full.diff"

    bundle, cached = {}, False
    if bpath.exists() and dpath.exists() and not refresh:
        try:
            cand = load_json(bpath)
        except (OSError, json.JSONDecodeError):
            cand = None
        if isinstance(cand, dict) and cache_matches_pr(cand, pr):
            bundle, cached = cand, True

    refs = extract_issue_refs(pr["body"], pull)
    if cached:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            rf, isf = (
                pool.submit(fetch_reviews, client),
                pool.submit(fetch_issues, client, refs),
            )
            reviews, issues = rf.result(), isf.result()
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            cf, rf, isf, ff, df, af = (
                pool.submit(fetch_commits, client),
                pool.submit(fetch_reviews, client),
                pool.submit(fetch_issues, client, refs),
                pool.submit(fetch_file_pages, client),
                pool.submit(
                    client.api_text, f"/repos/{pull.slug}/pulls/{pull.index}.diff"
                ),
                pool.submit(client.raw_optional, "AGENTS.md", head),
            )
            commits, reviews, issues, files_raw, full_diff, root_inst = (
                cf.result(),
                rf.result(),
                isf.result(),
                ff.result(),
                df.result(),
                (af.result() or ""),
            )
        patches = split_diff(full_diff)
        files = sorted(
            [
                normalize_file_entry(
                    i, patch_chars=len(patches.get(str(i.get("filename") or ""), ""))
                )
                for i in files_raw
            ],
            key=lambda i: (-i["risk_score"], i["filename"]),
        )
        instructions = {"AGENTS.md": root_inst} if root_inst else {}
        if extra := [
            p for p in instruction_candidates(files, root_inst) if p != "AGENTS.md"
        ]:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(8, len(extra))
            ) as pool:
                for p, fut in {
                    p: pool.submit(client.raw_optional, p, head) for p in extra
                }.items():
                    if txt := fut.result():
                        instructions[p] = txt
        bundle = {
            "stats": change_stats(files, len(full_diff)),
            "commits": [
                {
                    "sha": c.get("sha"),
                    "message": (c.get("commit") or {}).get("message"),
                    "created": c.get("created"),
                }
                for c in commits
            ],
            "files": files,
            "instructions": instructions,
        }
        write_text_atomic(dpath, full_diff)

    bundle.update(
        {
            "schema_version": SNAPSHOT_VERSION,
            "pr": pr,
            "reviewer_login": reviewer,
            "reviews": bounded_review_history(
                [compact_review(r) for r in reviews], reviewer
            ),
            "issues": issues,
            "cache": {
                "directory": str(target),
                "diff": str(dpath),
                "reused_code_snapshot": cached,
                "head_sha256": hashlib.sha256(head.encode()).hexdigest(),
                "base_ref": pr["base"].get("ref"),
                "base_sha": pr["base"].get("sha"),
            },
        }
    )
    own = latest_own_review(bundle.get("reviews", []), reviewer)
    prev = own.get("commit_id") if own else None
    try:
        bundle["since_last_own_review"] = fetch_compare(client, prev, head)
    except (FileNotFoundError, RuntimeError):
        bundle["since_last_own_review"] = {
            "from": prev,
            "to": head,
            "unavailable": True,
        }
    bundle["review_profile"] = choose_review_profile(bundle.get("stats", {}), own, head)
    cmd, qurl, larg = (
        shlex.quote("gitea-review" if __package__ else str(Path(__file__).absolute())),
        shlex.quote(pull.url),
        f" --login {shlex.quote(client.login)}",
    )
    bundle["commands"] = {
        "show_review_set": f"{cmd} show {qurl} --head {head} --review-set --max-chars 50000",
        "show_high_risk": f"{cmd} show {qurl} --head {head} --risk high",
        "show_files": f"{cmd} show {qurl} --head {head} --files PATH [PATH ...]",
        "submit": f"{cmd} submit {qurl}{larg} --expected-head {head} --state STATE --body-file REVIEW.md",
    }
    write_json(bpath, bundle)
    return bundle


def _pack_patches(
    patches: dict[str, str], paths: list[str], max_chars: int, trunc_marker: str
) -> tuple[list[str], list[str], list[str], list[str]]:
    frags, inc, omit, by_path, emitted = [], [], [], {}, 0
    for p in paths:
        if not (txt := patches.get(p)):
            omit.append(p)
            continue
        by_path[p] = txt
        if emitted + len(txt) > max_chars:
            omit.append(p)
            continue
        frags.append(txt)
        inc.append(p)
        emitted += len(txt)
    trunc: list[str] = []
    if (
        not frags
        and omit
        and max_chars > 0
        and (p := next((x for x in omit if x in by_path), None))
    ):
        marker = trunc_marker.format(path=p, max_chars=max_chars)
        frag = (
            (by_path[p][: max_chars - len(marker)] + marker)
            if len(marker) < max_chars
            else by_path[p][:max_chars]
        )
        if frag:
            frags.append(frag)
            trunc.append(p)
    return frags, inc, omit, trunc


def build_review_packet(
    client: GiteaClient,
    refresh: bool,
    max_chars: int,
) -> dict[str, Any]:
    pull = client.pull
    snap = build_snapshot(client, refresh)
    lane = snap["review_profile"]["lane"]
    if lane == "fast":
        sel = select_review_files(snap.get("files", []))
    elif lane == "focused-rereview":
        sel = []
    else:
        sel = [
            str(i["filename"])
            for i in snap.get("files", [])
            if int(i.get("risk_score") or 0) >= 30
            and "generated" not in i.get("risk_tags", [])
        ] or select_review_files(snap.get("files", []))[:10]
    patches = {}
    if sel:
        diff = cache_dir_for(pull, snap["pr"]["head"]["sha"]) / "full.diff"
        patches = split_diff(diff.read_text(encoding="utf-8"))
    frags, inc, omit, trunc = _pack_patches(
        patches,
        sel,
        max_chars,
        "\n===== {path} truncated; fetch its full patch in the supplemental read =====\n",
    )
    return {
        "snapshot": compact_snapshot(snap, snap["reviewer_login"]),
        "instructions": snap.get("instructions", {}),
        "initial_patch_files": inc,
        "initial_patch": "".join(frags),
        "initial_patch_limited": bool(omit),
        "initial_patch_omitted_files": omit,
        "initial_patch_truncated_files": trunc,
    }


def latest_cache_dir(pull: PullRef) -> Path:
    root = pull_cache_dir(pull)
    cands = [p for p in root.glob("*/bundle.json") if p.is_file()]
    if not cands:
        raise FileNotFoundError("No cached snapshot found; run snapshot first")
    return max(cands, key=lambda p: p.stat().st_mtime).parent


def show_cached(args: argparse.Namespace) -> None:
    pull = parse_pull_url(args.url)
    target = cache_dir_for(pull, args.head) if args.head else latest_cache_dir(pull)
    if not (target / "bundle.json").is_file():
        raise FileNotFoundError(f"No cached snapshot found for head: {args.head}")
    bundle = load_json(target / "bundle.json")
    if args.instructions:
        for p, txt in bundle.get("instructions", {}).items():
            print(f"===== {p} =====\n{txt.rstrip()}")
        return
    patches = split_diff((target / "full.diff").read_text(encoding="utf-8"))
    sel = args.files or (
        select_review_files(bundle.get("files", []))
        if args.review_set
        else [
            f["filename"]
            for f in bundle.get("files", [])
            if f.get("risk_score", 0) >= (30 if args.risk == "high" else 10)
            and "generated" not in f.get("risk_tags", [])
        ]
    )
    frags, _, omit, trunc = _pack_patches(
        patches,
        sel,
        args.max_chars,
        "\n===== {path} truncated at {max_chars} chars; pass a larger --max-chars to view more =====\n",
    )
    for frag in frags:
        print(frag, end="" if frag.endswith("\n") else "\n")
    for p in omit:
        if p not in patches:
            print(f"===== {p} (patch unavailable) =====")
    if omit and not trunc and any(p in patches for p in omit):
        print(
            f"===== output limited at {args.max_chars} chars; remaining files omitted ====="
        )


def read_review_body(args: argparse.Namespace) -> str:
    if args.body is not None:
        return args.body
    if args.body_file:
        return Path(args.body_file).read_text(encoding="utf-8")
    if not sys.stdin.isatty():
        return sys.stdin.read()
    raise ValueError("Provide a review body via --body, --body-file, or stdin")


def verify_submitted_review(
    latest: dict[str, Any] | None,
    reviewer_login: str,
    expected_event: str,
    expected_head: str,
) -> dict[str, bool]:
    if not isinstance(latest, dict):
        return {
            "ok": False,
            "reviewer_matches": False,
            "state_matches": False,
            "head_matches": False,
            "multiline_body": False,
        }
    actual_login = _reviewer_name(latest).lower()
    r_ok = bool(actual_login) and actual_login == reviewer_login.lower()
    s_ok = str(latest.get("state") or "").upper() == expected_event
    h_ok = str(latest.get("commit_id") or "") == expected_head
    m_ok = "\n" in str(latest.get("body") or "")
    return {
        "ok": r_ok and s_ok and h_ok and m_ok,
        "reviewer_matches": r_ok,
        "state_matches": s_ok,
        "head_matches": h_ok,
        "multiline_body": m_ok,
    }


def submit_review(client: GiteaClient | None, args: argparse.Namespace) -> None:
    body = read_review_body(args).strip()
    if not body:
        raise ValueError("Review body must not be empty")
    if "\n" not in body:
        raise ValueError("Review body must contain newlines (multiline Markdown)")
    if len(body) > MAX_REVIEW_BODY_CHARS:
        raise ValueError(
            f"Review body too long ({len(body)} > {MAX_REVIEW_BODY_CHARS} chars); trim to reproducible blocking issues"
        )
    if not getattr(args, "allow_flagged_text", False):
        check_public_text(body, "Review body", local=True)
    if client is None:
        pull = parse_pull_url(args.url)
        client = GiteaClient(pull, resolve_auth(pull, args.login))
    pull = client.pull
    reviewer, _, head = fetch_review_context(client)
    if head != args.expected_head:
        raise RuntimeError(
            f"PR head changed; refusing to submit: expected={args.expected_head}, actual={head}"
        )
    if args.dry_run:
        print(
            json.dumps(
                {"head": head, "state": args.state, "body": body},
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    event = {
        "approve": "APPROVED",
        "request-changes": "REQUEST_CHANGES",
        "comment": "COMMENT",
    }[args.state]
    if prof := client.http_profile:
        status, result = KeepAliveGiteaHTTP.request(
            prof,
            f"{pr_endpoint(pull)}/reviews",
            method="POST",
            fields={"body": body, "event": event, "commit_id": head},
            retries=0,
        )
        if status >= 400:
            raise RuntimeError(
                f"Review submission failed HTTP {status}: {result.strip()}"
            )
        result = result.strip()
    else:
        post_cmd = build_api_command(
            client.auth_profile,
            f"{pr_endpoint(pull)}/reviews",
            method="POST",
            raw_fields=[("body", body), ("event", event), ("commit_id", head)],
            include=(client.cli == "gt"),
            repo=pull.slug,
        )
        result = client.run(*post_cmd[1:], retries=0).strip()
    posted = json.loads(result)
    if not isinstance(posted, dict) or not posted.get("id"):
        raise RuntimeError("Review submission returned no review ID")
    reviews = [compact_review(r) for r in fetch_reviews(client)]
    latest = latest_own_review(reviews, reviewer)
    ver = verify_submitted_review(latest, reviewer, event, head)
    ver["id_matches"] = bool(latest and latest["id"] == posted["id"])
    ver["ok"] = ver["ok"] and ver["id_matches"]
    if not ver["ok"]:
        raise RuntimeError(f"Review readback verification failed: {json.dumps(ver)}")
    print(
        json.dumps(
            {
                "result": result,
                "head": head,
                "latest_review": latest,
                "multiline_body": ver["multiline_body"],
                "verification": ver,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def create_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    for name, desc in (
        ("snapshot", "Fetch and cache PR metadata and diff"),
        ("prepare", "Build review context and initial patch batch"),
        ("classify", "Print head SHA, worker_name, and review profile"),
    ):
        sp = sub.add_parser(name, help=desc)
        sp.add_argument("url")
        sp.add_argument(
            "--login", help="Gitea account/login profile (gt user or tea login)"
        )
        if name in {"snapshot", "prepare"}:
            sp.add_argument("--refresh", action="store_true")
        if name == "snapshot":
            sp.add_argument("--full", action="store_true")
        if name == "prepare":
            sp.add_argument("--max-chars", type=int, default=50_000)
    sh = sub.add_parser("show", help="Print selected patches from the local cache")
    sh.add_argument("url")
    sh.add_argument("--head")
    sh.add_argument("--files", nargs="+")
    sh.add_argument("--review-set", action="store_true")
    sh.add_argument("--risk", choices=["high", "medium"], default="high")
    sh.add_argument("--instructions", action="store_true")
    sh.add_argument("--max-chars", type=int, default=120_000)
    s = sub.add_parser(
        "submit",
        allow_abbrev=False,
        help="Validate head SHA and multiline body, submit review, and verify readback",
    )
    s.add_argument("url")
    s.add_argument("--login")
    s.add_argument("--expected-head", required=True)
    s.add_argument(
        "--state", choices=["approve", "request-changes", "comment"], required=True
    )
    bg = s.add_mutually_exclusive_group()
    bg.add_argument("--body", help="Multiline Markdown review body")
    bg.add_argument("--body-file", help="Path to Markdown review body file")
    s.add_argument(
        "--allow-flagged-text",
        action="store_true",
        help="Human override for a reviewed false positive in this submission only",
    )
    s.add_argument("--dry-run", action="store_true")
    return p


def main() -> int:
    parser = create_parser()
    args = parser.parse_args()
    if args.command in {"prepare", "show"} and args.max_chars < 1:
        parser.error("--max-chars must be positive")
    try:
        if args.command == "show":
            show_cached(args)
            return 0
        if args.command == "submit":
            submit_review(None, args)
            return 0
        pull = parse_pull_url(args.url)
        client = GiteaClient(pull, resolve_auth(pull, args.login))
        if args.command == "snapshot":
            snapshot = build_snapshot(client, args.refresh)
            result = (
                snapshot
                if args.full
                else compact_snapshot(snapshot, snapshot["reviewer_login"])
            )
        elif args.command == "prepare":
            result = build_review_packet(client, args.refresh, args.max_chars)
        else:
            result = classify_pull(client)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (
        RuntimeError,
        ValueError,
        OSError,
        KeyError,
        subprocess.SubprocessError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        KeepAliveGiteaHTTP.close_all()


if __name__ == "__main__":
    raise SystemExit(main())
