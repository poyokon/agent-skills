#!/usr/bin/env python3
"""Local GitHub App authentication and formal pull request reviews."""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections import Counter
from contextlib import suppress
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

if not __package__:
    here = Path(__file__).resolve().parent
    sys.path.insert(0, str(here.parent if here.name == "agent_skills" else here))

from agent_skills.public_text import check_public_text

DEFAULT_API = "https://api.github.com"
KEYCHAIN_SERVICE = "github-app-review"
SECRET_PATTERN = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)"
    r"|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
    r"|\bghs_[A-Za-z0-9_.-]+",
    re.DOTALL,
)
PROFILE = re.compile(r"[A-Za-z0-9._-]+")
CLIENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
SHA = re.compile(r"[0-9a-fA-F]{40}")
PR_PATH = r"([A-Za-z0-9_.-]{1,39})/([A-Za-z0-9_.-]{1,100})"
PEM = re.compile(
    rb"-----BEGIN ((?:RSA )?PRIVATE KEY)-----\r?\n"
    rb"(?:[A-Za-z0-9+/=]+\r?\n)+-----END \1-----"
)
EVENT_STATES = {
    "APPROVE": "APPROVED",
    "REQUEST_CHANGES": "CHANGES_REQUESTED",
    "COMMENT": "COMMENTED",
}
PAGE_SIZE = 100
MAX_PAGES = 20


class ReviewError(Exception):
    pass


class UsageError(ReviewError):
    pass


class APIError(ReviewError):
    def __init__(self, status: int):
        self.status = status
        super().__init__(f"GitHub API returned HTTP {status}.")


class Secrets:
    """Redact credentials before formatting any API data for display."""

    def __init__(self):
        self.values: set[str] = set()

    def add(self, value: str):
        if value:
            self.values.add(value)

    def add_pem(self, pem: bytes):
        self.add(pem.decode("ascii"))
        self.add(base64.b64encode(pem).decode("ascii"))
        self.add(pem.hex())
        self.add(pem.hex().upper())
        for line in pem.rstrip(b"\r\n").splitlines()[1:-1]:
            if len(line) >= 12:
                self.add(line.decode("ascii"))

    def redact(self, value):
        if isinstance(value, str):
            for secret in sorted(self.values, key=len, reverse=True):
                value = value.replace(secret, "[redacted]")
            return SECRET_PATTERN.sub("[redacted]", value)
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        if isinstance(value, dict):
            return {self.redact(key): self.redact(item) for key, item in value.items()}
        return value


@dataclass(frozen=True)
class PullRef:
    owner: str
    repo: str
    number: int

    @property
    def repo_path(self) -> str:
        return f"/repos/{self.owner}/{self.repo}"

    @property
    def pull_path(self) -> str:
        return f"{self.repo_path}/pulls/{self.number}"


def parse_pr_ref(value: str, *, allow_github_url: bool = True) -> PullRef:
    if not any(character.isspace() or ord(character) < 32 for character in value):
        found = re.fullmatch(PR_PATH + r"#([1-9][0-9]{0,17})", value)
        if not found:
            try:
                url = urlsplit(value)
            except ValueError:
                raise UsageError("Invalid pull request reference.") from None
            if url.scheme == "https" and url.netloc.lower() == "github.com":
                if not allow_github_url:
                    raise UsageError("Use owner/repo#123 with a non-default API base.")
                found = re.fullmatch(
                    "/"
                    + PR_PATH
                    + r"/pull/([1-9][0-9]{0,17})(?:/(?:files|commits|checks))?/?",
                    url.path,
                )
        if found and all(part not in (".", "..") for part in found.groups()[:2]):
            return PullRef(found[1], found[2], int(found[3]))
    raise UsageError("Use a GitHub PR URL or owner/repo#123.")


def service_for(profile: str) -> str:
    if not PROFILE.fullmatch(profile):
        raise UsageError("Profile must match ^[A-Za-z0-9._-]+$.")
    return KEYCHAIN_SERVICE if profile == "default" else f"{KEYCHAIN_SERVICE}:{profile}"


def validate_pem(value: bytes) -> bytes:
    value = value.rstrip(b"\r\n")
    if not PEM.fullmatch(value):
        raise ReviewError("Expected a single unencrypted PEM private key.")
    return value + b"\n"


def decode_keychain_value(value: bytes) -> bytes:
    value = value.rstrip(b"\r\n")
    hex_match = re.fullmatch(
        rb"(?:0[xX])?([a-fA-F0-9]+)(?:[ \t]+\x22[^\r\n]*\x22)?", value
    )
    if hex_match and len(hex_match[1]) % 2 == 0:
        return binascii.unhexlify(hex_match[1])
    return value


def decode_keychain_pem(value: bytes) -> bytes:
    try:
        decoded = decode_keychain_value(value)
        if decoded.startswith(b"-----BEGIN"):
            return validate_pem(decoded)
        return validate_pem(base64.b64decode(decoded, validate=True))
    except (ValueError, ReviewError):
        raise ReviewError(
            "Keychain private-key-b64 is not a valid Base64 PEM."
        ) from None


def run_tool(args: list[str], data: bytes, operation: str) -> bytes:
    try:
        result = subprocess.run(args, input=data, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        raise ReviewError(f"{operation} could not run.") from None
    if result.returncode:
        raise ReviewError(f"{operation} failed.")
    return result.stdout


def keychain_read(service: str, account: str) -> bytes:
    return run_tool(
        [
            "/usr/bin/security",
            "find-generic-password",
            "-s",
            service,
            "-a",
            account,
            "-w",
        ],
        b"",
        f"Keychain read ({account})",
    )


def keychain_write(service: str, account: str, value: str) -> None:
    line = f"add-generic-password -U -s {service} -a {account} -w {value}\n".encode(
        "ascii"
    )
    if len(line) >= 4096:
        raise ReviewError("Keychain input exceeds the security interactive line limit.")
    run_tool(["/usr/bin/security", "-i"], line, f"Keychain write ({account})")


def credentials(service: str, secrets: Secrets) -> tuple[str, bytes]:
    raw_id = keychain_read(service, "client-id").rstrip(b"\r\n")

    if raw_id.startswith(b"0x") or b" " in raw_id:
        raw_id = decode_keychain_value(raw_id)
    client_id = raw_id.decode("ascii", errors="replace")
    if not CLIENT_ID.fullmatch(client_id):
        raise ReviewError("Keychain client-id is invalid.")
    raw_pem = keychain_read(service, "private-key-b64")
    pem = decode_keychain_pem(raw_pem)
    secrets.add(raw_pem.rstrip(b"\r\n").decode("ascii", errors="ignore"))
    secrets.add_pem(pem)
    return client_id, pem


def wipe_file(handle) -> None:
    handle.seek(0)
    remaining = os.fstat(handle.fileno()).st_size
    while remaining:
        written = handle.write(b"\0" * min(remaining, 65536))
        if not written:
            raise OSError("Zero overwrite failed.")
        remaining -= written
    handle.flush()
    os.fsync(handle.fileno())


def sign_rs256(pem: bytes, message: bytes) -> bytes:
    with tempfile.TemporaryDirectory(prefix="github-app-review-") as directory:
        os.chmod(directory, 0o700)
        path = Path(directory) / "key.pem"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            try:
                handle.write(pem)
                handle.flush()

                return run_tool(
                    [
                        "openssl",
                        "dgst",
                        "-sha256",
                        "-sign",
                        str(path),
                        "-passin",
                        "pass:",
                        "-sigopt",
                        "rsa_padding_mode:pkcs1",
                    ],
                    message,
                    "OpenSSL RS256 signing",
                )
            finally:
                wipe_file(handle)


def make_jwt(client_id: str, pem: bytes, now: int | None = None) -> str:
    now = int(time.time()) if now is None else now

    def encode(data: bytes) -> bytes:
        return base64.urlsafe_b64encode(data).rstrip(b"=")

    header = encode(b'{"alg":"RS256","typ":"JWT"}')
    payload = encode(
        json.dumps(
            {"iat": now - 60, "exp": now + 540, "iss": client_id}, separators=(",", ":")
        ).encode("ascii")
    )
    message = header + b"." + payload
    return (message + b"." + encode(sign_rs256(pem, message))).decode("ascii")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class PaginatedResult:
    entries: list[dict]
    truncated: bool
    reported_total_count: int | None


class GitHubAPI:
    def __init__(self, base_url: str):
        try:
            parsed = urlsplit(base_url)
            _ = parsed.port
            valid = (
                parsed.scheme == "https"
                and parsed.hostname
                and not parsed.username
                and parsed.password is None
                and not parsed.query
                and not parsed.fragment
                and re.fullmatch(r"[A-Za-z0-9.\-\[\]:]+", parsed.netloc)
                and re.fullmatch(r"(/[A-Za-z0-9_-]+)*/?", parsed.path)
                and base_url == parsed.geturl()
            )
        except ValueError:
            valid = False
        if not valid:
            raise UsageError(
                "API base must be a trusted HTTPS URL without credentials, query or fragment."
            )
        self.base_url = base_url.rstrip("/")
        self.opener = build_opener(NoRedirect())

    def request(self, method: str, path: str, token: str, payload: dict | None = None):
        try:
            data = None if payload is None else json.dumps(payload).encode("utf-8")
            req = Request(
                "https://" + self.base_url.removeprefix("https://") + path,
                data=data,
                method=method,
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "User-Agent": "github-app-review",
                },
            )
            with self.opener.open(req, timeout=30) as response:
                return json.load(response)
        except HTTPError as error:
            error.close()
            raise APIError(error.code) from None
        except (OSError, HTTPException, ValueError, TypeError):
            raise ReviewError(
                "GitHub API communication failed or returned invalid JSON."
            ) from None

    def pages(
        self,
        path: str,
        token: str,
        array_key: str | None = None,
        *,
        max_pages: int = MAX_PAGES,
    ) -> PaginatedResult:
        entries = []
        reported_total_count = None
        separator = "&" if "?" in path else "?"
        for page in range(1, max_pages + 1):
            data = self.request(
                "GET", f"{path}{separator}per_page={PAGE_SIZE}&page={page}", token
            )
            if array_key is not None:
                wrapper = object_response(data)
                count = wrapper.get("total_count")
                if type(count) is int and count >= 0:
                    reported_total_count = max(reported_total_count or 0, count)
                data = wrapper.get(array_key)
            if not isinstance(data, list) or len(data) > PAGE_SIZE:
                raise ReviewError("GitHub returned an invalid page.")
            entries.extend(object_response(entry) for entry in data)
            if len(data) < PAGE_SIZE:
                return PaginatedResult(
                    entries,
                    (reported_total_count or 0) > len(entries),
                    reported_total_count,
                )
        return PaginatedResult(entries, True, reported_total_count)


def object_response(data) -> dict:
    if not isinstance(data, dict):
        raise ReviewError("GitHub returned an invalid object.")
    return data


def positive_integer(value) -> bool:
    return type(value) is int and value > 0


def fields(data: dict, keys: str) -> dict:
    return {key: data.get(key) for key in keys.split()}


def app_info(api: GitHubAPI, jwt: str, *, include_url: bool = False) -> dict:
    data = object_response(api.request("GET", "/app", jwt))
    if not all(
        isinstance(data.get(key), str) and data[key] for key in ("slug", "name")
    ):
        raise ReviewError("GitHub returned invalid App metadata.")
    return fields(data, "slug name html_url" if include_url else "slug name")


def installation_token(
    api: GitHubAPI,
    ref: PullRef,
    jwt: str,
    command: str,
    secrets: Secrets,
    *,
    dry_run: bool = False,
) -> tuple[int, dict, str]:
    try:
        installation = object_response(
            api.request("GET", ref.repo_path + "/installation", jwt)
        )
    except APIError as error:
        if error.status == 404:
            raise ReviewError(
                f"Install this GitHub App on {ref.owner}/{ref.repo} first."
            ) from None
        raise
    installation_id = installation.get("id")
    granted = installation.get("permissions")
    if not positive_integer(installation_id) or not isinstance(granted, dict):
        raise ReviewError("GitHub returned invalid installation metadata.")
    need = "write" if command == "submit" else "read"
    allowed_grants = ("write",) if need == "write" else ("read", "write")
    if granted.get("pull_requests") not in allowed_grants:
        raise ReviewError(f"The installation needs pull_requests: {need}.")
    permissions = {"pull_requests": "read" if dry_run else need}
    if command != "submit" and granted.get("checks") in ("read", "write"):
        permissions["checks"] = "read"
    data = object_response(
        api.request(
            "POST",
            f"/app/installations/{installation_id}/access_tokens",
            jwt,
            {"repositories": [ref.repo], "permissions": permissions},
        )
    )
    token = data.get("token")
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
        raise ReviewError("GitHub returned an invalid installation token.")
    secrets.add(token)
    repositories = data.get("repositories")
    if (
        data.get("repository_selection") == "all"
        or not isinstance(repositories, list)
        or len(repositories) != 1
        or not isinstance(repositories[0], dict)
    ):
        raise ReviewError(
            "GitHub returned a token outside the requested repository scope."
        )
    full_name = repositories[0].get("full_name")
    if (
        not isinstance(full_name, str)
        or full_name.lower() != f"{ref.owner}/{ref.repo}".lower()
    ):
        raise ReviewError(
            "GitHub returned a token outside the requested repository scope."
        )
    issued_permissions = data.get("permissions")
    allowed = {"metadata": "read", **permissions}
    if not isinstance(issued_permissions, dict) or any(
        key not in allowed or allowed[key] != level
        for key, level in issued_permissions.items()
    ):
        raise ReviewError(
            "GitHub returned a token outside the requested permission scope."
        )
    return installation_id, granted, token


def secure_source(path: Path, delete: bool):
    mode = os.O_RDWR if delete else os.O_RDONLY
    fd = os.open(path, mode | os.O_NOFOLLOW | os.O_NONBLOCK)
    return os.fdopen(fd, "r+b" if delete else "rb")


def setup(args, service: str, api: GitHubAPI, secrets: Secrets) -> dict:
    if not CLIENT_ID.fullmatch(args.client_id):
        raise UsageError("Invalid GitHub App Client ID or App ID.")
    delete_pem = args.delete_pem and not args.skip_verify
    try:
        with secure_source(args.pem_file, delete_pem) as source:
            original = os.fstat(source.fileno())
            if not stat.S_ISREG(original.st_mode) or (
                delete_pem and original.st_nlink != 1
            ):
                raise ReviewError(
                    "Use a regular PEM file with one link when requesting deletion."
                )
            if original.st_size > 4096:
                raise ReviewError("PEM exceeds the Keychain import size limit.")
            pem = validate_pem(source.read(4097))
            encoded = base64.b64encode(pem).decode("ascii")
            if len(encoded) + len(service) + 61 >= 4096:
                raise ReviewError("PEM exceeds the Keychain import size limit.")
            secrets.add_pem(pem)
            sign_rs256(pem, b"github-app-review setup")
            keychain_write(service, "private-key-b64", encoded)
            keychain_write(service, "client-id", args.client_id)
            client_id, saved_pem = credentials(service, secrets)
            if (client_id, saved_pem) != (args.client_id, pem):
                raise ReviewError(
                    "Keychain read-back differs from the imported credentials."
                )
            result = {
                "profile": args.profile,
                "verified": not args.skip_verify,
                "pem_deleted": False,
            }
            if not args.skip_verify:
                jwt = make_jwt(client_id, saved_pem)
                secrets.add(jwt)
                result["app"] = app_info(api, jwt, include_url=True)
            if delete_pem:
                current = args.pem_file.lstat()
                if (
                    not os.path.samestat(original, current)
                    or current.st_nlink != 1
                    or current.st_size != original.st_size
                    or current.st_mtime_ns != original.st_mtime_ns
                    or current.st_ctime_ns != original.st_ctime_ns
                ):
                    raise ReviewError(
                        "The source PEM changed during setup. Deletion was skipped."
                    )
                wipe_file(source)
                args.pem_file.unlink()
                result["pem_deleted"] = True
            return result
    except OSError:
        raise ReviewError(
            "Could not open, read or securely remove the source PEM."
        ) from None


def summarize_pr(data: dict, ref: PullRef) -> dict:
    head = object_response(data.get("head"))
    base = object_response(data.get("base"))
    sha = head.get("sha")
    if (
        not isinstance(sha, str)
        or not SHA.fullmatch(sha)
        or data.get("number") != ref.number
    ):
        raise ReviewError("GitHub returned an invalid PR number or head SHA.")
    return {
        **fields(data, "number title state draft html_url"),
        "author": object_response(data.get("user") or {}).get("login"),
        "base_ref": base.get("ref"),
        "head_ref": head.get("ref"),
        "head_sha": sha.lower(),
    }


def formal_reviews(api: GitHubAPI, ref: PullRef, token: str):
    reviews = api.pages(ref.pull_path + "/reviews", token)
    if reviews.truncated:
        raise ReviewError("The PR review list reached the pagination limit.")
    return (review for review in reviews.entries if review.get("state") != "PENDING")


def review_summary(review: dict, secrets: Secrets) -> dict:
    preview = secrets.redact(review.get("body") or "")
    return {
        **fields(review, "id state commit_id submitted_at html_url"),
        "user": object_response(review.get("user") or {}).get("login"),
        "body_preview": preview[:200] if isinstance(preview, str) else "",
    }


def checks_summary(api: GitHubAPI, ref: PullRef, token: str, sha: str) -> dict:
    checks = api.pages(
        f"{ref.repo_path}/commits/{sha}/check-runs?filter=latest", token, "check_runs"
    )
    statuses: Counter[str] = Counter()
    conclusions: Counter[str] = Counter()
    for check in checks.entries:
        statuses[check.get("status") or "unknown"] += 1
        if check.get("conclusion"):
            conclusions[check["conclusion"]] += 1
    return {
        "total_count": sum(statuses.values()),
        "reported_total_count": checks.reported_total_count,
        "truncated": checks.truncated,
        "statuses": dict(statuses),
        "conclusions": dict(conclusions),
    }


def status(
    api: GitHubAPI,
    ref: PullRef,
    jwt: str,
    installation_id: int,
    granted: dict,
    token: str,
) -> dict:
    pr = summarize_pr(object_response(api.request("GET", ref.pull_path, token)), ref)
    result = {
        "app": app_info(api, jwt),
        "installation_id": installation_id,
        "installation_permissions": granted,
        "pr": pr,
        "existing_reviews_count": sum(1 for _ in formal_reviews(api, ref, token)),
    }
    if granted.get("checks") in ("read", "write"):
        result["checks_summary"] = checks_summary(api, ref, token, pr["head_sha"])
    return result


def load_comments(path: Path) -> list[dict]:
    try:
        comments = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise UsageError("Could not read comments-file as UTF-8 JSON.") from None
    if not isinstance(comments, list):
        raise UsageError("Comments file must contain a JSON array.")
    allowed = {"path", "line", "body", "side", "start_line", "start_side"}
    for index, comment in enumerate(comments, 1):
        error = f"Invalid inline comment at array item {index}."
        if not isinstance(comment, dict) or comment.keys() - allowed:
            raise UsageError(error)
        for key in ("path", "body"):
            if not isinstance(comment.get(key), str) or not comment[key].strip():
                raise UsageError(error)
        file_path = comment["path"]
        if (
            file_path != file_path.strip()
            or "\\" in file_path
            or any(unicodedata.category(character) == "Cc" for character in file_path)
            or any(part in ("", ".", "..") for part in file_path.split("/"))
        ):
            raise UsageError(error)
        if not positive_integer(comment.get("line")):
            raise UsageError(error)
        for key in ("side", "start_side"):
            if key in comment and comment[key] not in ("LEFT", "RIGHT"):
                raise UsageError(error)
        if "start_line" in comment:
            if (
                not positive_integer(comment["start_line"])
                or comment["start_line"] >= comment["line"]
            ):
                raise UsageError(error)
        elif "start_side" in comment:
            raise UsageError(error)
    return comments


def review_input(args) -> tuple[str, str, list[dict]]:
    expected = args.head_sha.lower()
    if not re.fullmatch(r"[0-9a-f]{7,40}", expected):
        raise UsageError("Head SHA must contain 7 to 40 hexadecimal characters.")
    try:
        body = (
            args.body_file.read_text(encoding="utf-8")
            if args.body_file is not None
            else args.body or ""
        )
    except (OSError, ValueError):
        raise UsageError("Could not read review body as UTF-8.") from None
    comments = (
        load_comments(args.comments_file) if args.comments_file is not None else []
    )
    if args.event != "APPROVE" and not (body.strip() or comments):
        raise UsageError(
            "REQUEST_CHANGES and COMMENT require a body or inline comments."
        )
    if not args.allow_flagged_text:
        try:
            check_public_text(body, "Review body", local=True)
            for index, comment in enumerate(comments, 1):
                check_public_text(
                    comment["body"], f"Inline comment {index}", local=True
                )
        except ValueError as exc:
            raise UsageError(str(exc)) from None
    return expected, body, comments


def open_head(api: GitHubAPI, ref: PullRef, token: str) -> tuple[str, dict]:
    pr = object_response(api.request("GET", ref.pull_path, token))
    if pr.get("state") != "open":
        raise ReviewError("The pull request is not open.")
    head = object_response(pr.get("head")).get("sha")
    if (
        not isinstance(head, str)
        or not SHA.fullmatch(head)
        or pr.get("number") != ref.number
    ):
        raise ReviewError("GitHub returned an invalid PR number or head SHA.")
    return head.lower(), pr


def checked_head(api: GitHubAPI, ref: PullRef, token: str, expected: str) -> str:
    head, pr = open_head(api, ref, token)
    if not head.startswith(expected):
        raise ReviewError("The expected head SHA does not match the current PR head.")
    if len(expected) == 40:
        return head

    count = pr.get("commits")
    if not positive_integer(count) or count > 250:
        raise ReviewError(
            "Cannot verify SHA prefix uniqueness. Use the full 40-character SHA."
        )
    commit_shas = set()
    commits = api.pages(ref.pull_path + "/commits", token)
    if commits.truncated:
        raise ReviewError(
            "Cannot verify SHA prefix uniqueness. Use the full 40-character SHA."
        )
    for commit in commits.entries:
        sha = commit.get("sha")
        if not isinstance(sha, str) or not SHA.fullmatch(sha):
            raise ReviewError("GitHub returned an invalid PR commit SHA.")
        commit_shas.add(sha.lower())
    if len(commit_shas) != count or {
        sha for sha in commit_shas if sha.startswith(expected)
    } != {head}:
        raise ReviewError(
            "Cannot verify SHA prefix uniqueness. Use the full 40-character SHA."
        )
    current, _ = open_head(api, ref, token)
    if current != head:
        raise ReviewError("The expected head SHA does not match the current PR head.")
    return current


def submit(
    args,
    api: GitHubAPI,
    ref: PullRef,
    token: str,
    review: tuple[str, str, list[dict]],
    secrets: Secrets,
) -> dict:
    expected, body, comments = review
    head = checked_head(api, ref, token, expected)
    if args.dry_run:
        return {
            "dry_run": True,
            "request": {
                "repository": f"{ref.owner}/{ref.repo}",
                "pull_number": ref.number,
                "commit_id": head,
                "event": args.event,
                "has_body": bool(body.strip()),
                "inline_comments_count": len(comments),
            },
        }
    payload = {"commit_id": head, "event": args.event}
    if body.strip():
        payload["body"] = body
    elif args.event != "APPROVE":
        payload["body"] = "See the inline review comments."
    if comments:
        payload["comments"] = comments
    path = ref.pull_path + "/reviews"
    try:
        created = object_response(api.request("POST", path, token, payload))
    except APIError as error:
        if 400 <= error.status < 500:
            raise
        raise ReviewError(
            "Review submission could not be confirmed. Run list before retrying."
        ) from None
    except ReviewError:
        raise ReviewError(
            "Review submission could not be confirmed. Run list before retrying."
        ) from None
    review_id = created.get("id")
    if not positive_integer(review_id):
        raise ReviewError(
            "GitHub did not return a review ID. Run list before retrying."
        )
    try:
        saved = object_response(api.request("GET", f"{path}/{review_id}", token))
        if (
            saved.get("id") != review_id
            or saved.get("state") != EVENT_STATES[args.event]
            or str(saved.get("commit_id") or "").lower() != head
        ):
            raise ReviewError("Saved review does not match the submission.")
        return {"review": review_summary(saved, secrets), "verified": True}
    except ReviewError:
        raise ReviewError(
            f"Review {review_id} was created but read-back could not be verified. Run list before retrying."
        ) from None


class JSONArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError("Invalid command or arguments. See --help.")


def parser() -> argparse.ArgumentParser:
    root = JSONArgumentParser(description=__doc__, allow_abbrev=False)
    commands = root.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("setup", "Import credentials into macOS Keychain."),
        ("status", "Inspect a PR, reviews and available check runs."),
        ("list", "List formal PR reviews."),
        ("submit", "Submit a review for an explicitly selected PR head."),
    ):
        command = commands.add_parser(
            name, help=help_text, description=help_text, allow_abbrev=False
        )
        command.add_argument(
            "--profile", default="default", help="Keychain profile (default: default)."
        )
        command.add_argument(
            "--api-base",
            default=DEFAULT_API,
            help="Trusted HTTPS GitHub REST API base.",
        )
        if name == "setup":
            command.add_argument(
                "--client-id",
                required=True,
                help="GitHub App Client ID or numeric App ID.",
            )
            command.add_argument("--pem-file", type=Path, required=True)
            command.add_argument(
                "--delete-pem",
                action="store_true",
                help="Overwrite and remove PEM after online verification.",
            )
            command.add_argument(
                "--skip-verify",
                action="store_true",
                help="Verify Keychain read-back only.",
            )
        else:
            command.add_argument(
                "pr_ref", metavar="PR_REF", help="GitHub PR URL or owner/repo#123."
            )
        if name == "submit":
            command.add_argument("--head-sha", required=True)
            command.add_argument("--event", required=True, choices=tuple(EVENT_STATES))
            body = command.add_mutually_exclusive_group(required=False)
            body.add_argument("--body-file", type=Path)
            body.add_argument("--body")
            command.add_argument("--comments-file", type=Path)
            command.add_argument(
                "--allow-flagged-text",
                action="store_true",
                help="Human override for a reviewed false positive in this submission only.",
            )
            command.add_argument(
                "--dry-run",
                action="store_true",
                help="Validate and show a redacted summary without creating a review.",
            )
    return root


def execute(args, secrets: Secrets) -> dict:
    service = service_for(args.profile)
    api = GitHubAPI(args.api_base)
    if args.command == "setup":
        return setup(args, service, api, secrets)

    ref = parse_pr_ref(args.pr_ref, allow_github_url=api.base_url == DEFAULT_API)
    review = review_input(args) if args.command == "submit" else None
    jwt = make_jwt(*credentials(service, secrets))
    secrets.add(jwt)
    installation_id, granted, token = installation_token(
        api,
        ref,
        jwt,
        args.command,
        secrets,
        dry_run=args.command == "submit" and args.dry_run,
    )
    if args.command == "status":
        return status(api, ref, jwt, installation_id, granted, token)
    if args.command == "list":
        return {
            "reviews": [
                review_summary(r, secrets) for r in formal_reviews(api, ref, token)
            ]
        }
    return submit(args, api, ref, token, review, secrets)


def main(argv: list[str] | None = None) -> int:
    secrets = Secrets()
    message, code = "Unexpected error during GitHub App review.", 1
    with suppress(Exception):
        try:
            result = execute(parser().parse_args(argv), secrets)
            print(json.dumps({"ok": True, **secrets.redact(result)}, ensure_ascii=True))
            return 0
        except UsageError as error:
            message, code = str(error), 2
        except ReviewError as error:
            message, code = str(error), 1
        except KeyboardInterrupt:
            message, code = (
                "Operation interrupted. Check list before retrying a submission.",
                130,
            )
    print(
        json.dumps({"ok": False, "error": secrets.redact(message)}, ensure_ascii=True),
        file=sys.stderr,
    )
    return code


if __name__ == "__main__":
    sys.exit(main())
