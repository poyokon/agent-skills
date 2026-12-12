"""Shared Gitea Keep-Alive HTTP client, gt/tea login discovery, and CLI runner base."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

PAGE_SIZE = 50
MAX_API_PAGES = 20
GT_AUTH_STATUS_FIELDS = "host,user,credential_store,credential_available"
GT_TOKEN_STORES = frozenset({"keyring", "file", "environment"})
DECISIVE_REVIEW_STATES = frozenset({"APPROVED", "REQUEST_CHANGES"})
HTTP_STATUS = re.compile(r"^HTTP/\S+\s+(?P<status>\d{3})\b", re.MULTILINE)
NETWORK_ERRORS = (
    "cannot reach",
    "connection refused",
    "connection reset",
    "context deadline exceeded",
    "could not resolve",
    "dial tcp",
    "eof",
    "i/o timeout",
    "name or service not known",
    "network is unreachable",
    "no such host",
    "operation not permitted",
    "temporary failure",
    "tls handshake timeout",
)


def available_gitea_clis() -> list[str]:
    return [exe for exe in ("gt", "tea") if shutil.which(exe)]


def is_network_error(detail: str) -> bool:
    low = detail.lower()
    return any(m in low for m in NETWORK_ERRORS)


def effective_http_port(parsed: Any) -> int | None:
    if parsed.scheme not in {"http", "https"}:
        return None
    return (
        parsed.port
        if parsed.port is not None
        else (443 if parsed.scheme == "https" else 80)
    )


def instance_key(url: str) -> tuple[str, str | None, int | None, str]:
    parsed = urlparse(url)
    return (
        parsed.scheme,
        parsed.hostname,
        effective_http_port(parsed),
        parsed.path.rstrip("/"),
    )


def login_matches_host(
    profile: dict[str, Any], host: str, instance_url: str | None
) -> bool:
    url = str(profile.get("url") or "")
    if instance_url:
        return instance_key(url) == instance_key(instance_url)
    return host in (urlparse(url).hostname, str(profile.get("ssh_host") or "").lower())


def parse_origin(
    value: str, error_cls: type[Exception]
) -> tuple[str, str | None, str, str]:
    instance = None
    if "://" in value:
        p = urlparse(value)
        host, path = p.hostname, p.path
        if p.scheme in {"http", "https"}:
            instance = value.rstrip("/").rsplit("/", 2)[0]
    else:
        m = re.fullmatch(r"(?:[^@]+@)?(\[[^\]]+\]|[^:]+):(.+)", value)
        if not m:
            raise error_cls("unsupported origin URL")
        host, path = m.group(1).strip("[]"), m.group(2)
    parts = [x for x in path.strip("/").removesuffix(".git").split("/") if x]
    if not host or len(parts) < 2 or (not instance and len(parts) != 2):
        raise error_cls("origin must identify one Gitea owner/repository")
    return host.lower(), instance, parts[-2], parts[-1]


def validate_repo_root(repo: Path, error_cls: type[Exception]) -> None:
    if not repo.is_dir():
        raise error_cls("--repo must be a local Git worktree root, not a slug or URL")
    if not shutil.which("git"):
        raise error_cls("required executable not found: git")
    res = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--show-toplevel"],
        text=True,
        capture_output=True,
        check=False,
    )
    if res.returncode or Path(res.stdout.strip()).resolve() != repo:
        raise error_cls("--repo must be the root of a Git clone or linked worktree")


def require_merge_commit_sha(
    pr: dict[str, Any], number: int, error_cls: type[Exception], label: str = "PR"
) -> str:
    if val := str(pr.get("merge_commit_sha") or ""):
        return val
    raise error_cls(
        f"{label} #{number} is merged but Gitea did not return merge_commit_sha"
    )


def latest_decisive_review_states(reviews: list[dict[str, Any]]) -> dict[int, str]:
    latest: dict[int, tuple[int, str]] = {}
    for rev in reviews:
        if rev.get("dismissed"):
            continue
        state = str(rev.get("state") or "").upper()
        uid = (rev.get("user") or {}).get("id")
        if state not in DECISIVE_REVIEW_STATES or uid is None:
            continue
        rid = int(rev.get("id") or 0)
        if uid not in latest or rid >= latest[uid][0]:
            latest[uid] = (rid, state)
    return {uid: st for uid, (_, st) in latest.items()}


def api_response_status(result: subprocess.CompletedProcess[str]) -> int | None:
    for stream in (result.stderr, result.stdout):
        matches = list(HTTP_STATUS.finditer(stream))
        if matches:
            return int(matches[-1].group("status"))
    return None


def api_response_body(result: subprocess.CompletedProcess[str]) -> str:
    body = result.stdout.strip()
    norm = body.replace("\r\n", "\n")
    matches = list(HTTP_STATUS.finditer(norm))
    if matches and (end := norm.find("\n\n", matches[-1].end())) >= 0:
        return norm[end + 2 :].strip()
    return body


def api_response_message(result: subprocess.CompletedProcess[str]) -> str:
    body = api_response_body(result)
    if not body:
        return ""
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return body
    if isinstance(payload, dict) and payload.get("message"):
        return str(payload["message"]).strip()
    return body


def format_api_failure(result: subprocess.CompletedProcess[str]) -> str:
    status, msg = api_response_status(result), api_response_message(result)
    return (
        f"HTTP {status}: {msg}"
        if status is not None and msg
        else (msg or result.stderr.strip())
    )


def _unquote(v: str) -> str:
    v = v.strip()
    return v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in {"'", '"'} else v


def load_gt_hosts() -> dict[str, dict[str, Any]]:
    """Parse gitea-cli's hosts.yml once (zero deps) for host metadata."""
    paths: list[Path] = []
    if cfg_dir := os.environ.get("GITEA_CLI_CONFIG_DIR"):
        paths.append(Path(cfg_dir).expanduser() / "hosts.yml")
    if xdg := os.environ.get("XDG_CONFIG_HOME"):
        paths.append(Path(xdg).expanduser() / "gitea-cli/hosts.yml")
    paths += [
        Path.home() / "Library/Application Support/gitea-cli/hosts.yml",
        Path.home() / ".config/gitea-cli/hosts.yml",
    ]
    cfg = next((p for p in paths if p.is_file()), None)
    if cfg is None:
        return {}
    try:
        lines = cfg.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    hosts: dict[str, dict[str, Any]] = {}
    in_hosts = False
    host_indent: int | None = None
    prop_indent: int | None = None
    cur_host: str | None = None
    for raw in lines:
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent == 0:
            in_hosts = s == "hosts:"
            host_indent = None
            prop_indent = None
            cur_host = None
            continue
        if not in_hosts:
            continue
        if host_indent is None:
            host_indent = indent
        if indent == host_indent and s.endswith(":"):
            cur_host = _unquote(s[:-1])
            hosts[cur_host] = {}
            prop_indent = None
            continue
        if cur_host is None or indent <= host_indent:
            continue
        if prop_indent is None:
            prop_indent = indent
        if indent != prop_indent or ":" not in s:
            continue
        k, _, v = s.partition(":")
        key, val = k.strip(), _unquote(v)
        if key == "ssh_host" and val:
            hosts[cur_host]["ssh_host"] = val
        elif key == "insecure":
            hosts[cur_host]["insecure"] = val.lower() == "true"
        elif key in {"headers", "client_cert", "client_key"} and (
            val or key == "headers"
        ):
            hosts[cur_host]["has_custom_transport"] = True
    return hosts


def gt_auth_profiles(
    rows: list[dict[str, Any]],
    hosts_meta: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    meta_map = hosts_meta if hosts_meta is not None else load_gt_hosts()
    profiles: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("credential_available") is False:
            continue
        host_url = str(row.get("host") or "").strip()
        if not host_url:
            continue
        user = str(row.get("user") or "").strip()
        store = str(row.get("credential_store") or "").strip()
        meta = meta_map.get(host_url) or meta_map.get(host_url.rstrip("/")) or {}
        ssh_host = str(meta.get("ssh_host") or "")
        insecure = bool(meta.get("insecure"))
        if store == "environment":
            if not ssh_host:
                ssh_host = str(os.environ.get("GITEA_INSTANCE_SSH_HOST") or "")
            if os.environ.get("GITEA_INSTANCE_INSECURE", "").lower() == "true":
                insecure = True
        parsed = urlparse(host_url)
        name = user or parsed.netloc or host_url
        profiles.append(
            {
                "cli": "gt",
                "name": name,
                "host": host_url,
                "url": host_url,
                "user": user,
                "ssh_host": ssh_host,
                "insecure": insecure,
                "credential_store": store,
                "has_custom_transport": bool(meta.get("has_custom_transport")),
            }
        )
    return profiles


def build_api_command(
    profile: dict[str, Any],
    endpoint: str,
    *,
    method: str | None = None,
    raw_fields: Sequence[tuple[str, str]] = (),
    typed_fields: Sequence[tuple[str, str]] = (),
    include: bool = False,
    repo: str | None = None,
) -> list[str]:
    cli = profile["cli"]
    if cli == "gt":
        cmd = ["gt", "api", "--no-input", "--host", profile["host"]]
        if user := profile.get("user"):
            cmd.extend(["--user", user])
        method_flag, raw_flag, typed_flag = "-X", "-f", "-F"
    elif cli == "tea":
        cmd = ["tea", "api", "--login", profile["name"]]
        if repo:
            cmd.extend(["--repo", repo])
        method_flag, raw_flag, typed_flag = "--method", "--field", "--Field"
    else:
        raise ValueError(f"unknown Gitea CLI: {cli}")
    if include:
        cmd.append("--include")
    if method:
        cmd.extend([method_flag, method])
    for flag, fields in ((raw_flag, raw_fields), (typed_flag, typed_fields)):
        for key, value in fields:
            cmd.extend([flag, f"{key}={value}"])
    cmd.append(endpoint)
    return cmd


def load_gt_http_profile(profile: dict[str, Any]) -> dict[str, Any] | None:
    if profile.get("cli") != "gt" or profile.get("has_custom_transport"):
        return None
    store = str(profile.get("credential_store") or "")
    if store and store not in GT_TOKEN_STORES:
        return None
    host = str(profile.get("host") or profile.get("url") or "").strip()
    if not host:
        return None
    cmd = ["gt", "auth", "token", "--no-input", "--host", host]
    if user := str(profile.get("user") or "").strip():
        cmd.extend(["--user", user])
    res = subprocess.run(cmd, text=True, capture_output=True, check=False)
    token = res.stdout.strip() if res.returncode == 0 else ""
    if not token:
        return None
    return {
        "url": host,
        "token": token,
        "insecure": bool(profile.get("insecure")),
    }


def load_tea_logins() -> dict[str, dict[str, Any]]:
    """Parse Tea's local config.yml once (zero deps) for Keep-Alive HTTP reuse."""
    paths = (
        [Path(os.environ["XDG_CONFIG_HOME"]) / "tea/config.yml"]
        if os.environ.get("XDG_CONFIG_HOME")
        else []
    )
    paths += [
        Path.home() / ".config/tea/config.yml",
        Path.home() / "Library/Application Support/tea/config.yml",
    ]
    cfg = next((p for p in paths if p.is_file()), None)
    if cfg is None:
        return {}
    try:
        lines = cfg.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    logins: dict[str, dict[str, Any]] = {}
    in_logins, cur = False, None
    for raw in lines:
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if len(raw) == len(raw.lstrip(" ")):
            in_logins = s == "logins:"
            continue
        if not in_logins:
            continue
        if s.startswith("- "):
            cur = {}
            s = s[2:].strip()
        if cur is not None and ":" in s:
            k, _, v = s.partition(":")
            key, val = k.strip(), _unquote(v)
            cur[key] = val.lower() == "true" if key == "insecure" else val
            if name := cur.get("name"):
                logins[str(name)] = cur
    return logins


class KeepAliveGiteaHTTP:
    """Thread-local HTTP/1.1 Keep-Alive connection pool removing per-call tea forks."""

    _local = threading.local()

    @classmethod
    def _pool(cls) -> dict[tuple[str, str, int, bool], http.client.HTTPConnection]:
        if (pool := getattr(cls._local, "conns", None)) is None:
            pool = {}
            cls._local.conns = pool
        return pool

    @classmethod
    def request(
        cls,
        profile: dict[str, Any],
        endpoint: str,
        *,
        method: str = "GET",
        fields: dict[str, Any] | None = None,
        timeout: float = 30.0,
        retries: int = 1,
    ) -> tuple[int, str]:
        base = urlparse(str(profile.get("url") or ""))
        scheme = base.scheme or "https"
        host = base.hostname or ""
        port = effective_http_port(base) or (443 if scheme == "https" else 80)
        full_path = f"{base.path.rstrip('/')}{endpoint if endpoint.startswith('/api/v1') else '/api/v1' + endpoint}"
        headers = {
            "Accept": "application/json",
            "Connection": "keep-alive",
            "User-Agent": "agent-skills",
        }
        if tok := profile.get("token"):
            headers["Authorization"] = f"token {tok}"
        body = json.dumps(fields).encode("utf-8") if fields is not None else None
        if body is not None:
            headers["Content-Type"] = "application/json"
        key = (scheme, host, port, bool(profile.get("insecure")))
        pool = cls._pool()
        attempts = max(1, retries + 1) if method.upper() == "GET" else 1
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                if (conn := pool.get(key)) is None:
                    if scheme == "https":
                        ctx = ssl.create_default_context()
                        if key[3]:
                            ctx.check_hostname = False
                            ctx.verify_mode = ssl.CERT_NONE
                        conn = http.client.HTTPSConnection(
                            host, port, timeout=timeout, context=ctx
                        )
                    else:
                        conn = http.client.HTTPConnection(host, port, timeout=timeout)
                    pool[key] = conn
                conn.request(method.upper(), full_path, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8", errors="replace")
                if resp.will_close:
                    conn.close()
                    pool.pop(key, None)
                return resp.status, raw
            except (http.client.HTTPException, OSError) as exc:
                pool.pop(key, None)
                last_exc = exc
                if attempt + 1 >= attempts:
                    break
        raise OSError(str(last_exc)) from last_exc

    @classmethod
    def close_all(cls) -> None:
        pool = getattr(cls._local, "conns", None)
        if pool:
            for conn in list(pool.values()):
                with contextlib.suppress(OSError):
                    conn.close()
            pool.clear()


def paginate_list(
    fetch: Callable[[str], Any],
    endpoint: str,
    error_cls: type[Exception],
    *,
    page_size: int = PAGE_SIZE,
    max_pages: int = MAX_API_PAGES,
) -> list[Any]:
    items: list[Any] = []
    sep = "&" if "?" in endpoint else "?"
    for page in range(1, max_pages + 1):
        batch = fetch(f"{endpoint}{sep}{urlencode({'page': page, 'limit': page_size})}")
        if not isinstance(batch, list):
            raise error_cls(f"Gitea returned invalid list data for {endpoint}")
        items.extend(batch)
        if len(batch) < page_size:
            return items
    raise error_cls(
        f"Gitea API pagination exceeded {page_size * max_pages} items for {endpoint}"
    )


def _profile_matches_requested(profile: dict[str, Any], requested: str) -> bool:
    if profile.get("name") == requested:
        return True
    user = str(profile.get("user") or "")
    url = str(profile.get("url") or profile.get("host") or "")
    netloc = urlparse(url).netloc
    if user and requested in {user, f"{user}@{netloc}"}:
        return True
    return bool(not user and url and requested in {url, netloc})


def matching_profiles(
    host: str,
    instance_url: str | None,
    requested: str | None,
    host_label: str,
    run: Callable[[list[str]], subprocess.CompletedProcess[str]],
    error_cls: type[Exception],
) -> list[dict[str, Any]]:
    clis = available_gitea_clis()
    if not clis:
        raise error_cls("required executable not found: gt (or tea)")
    errors = []
    wrong_host = False
    for cli in clis:
        cmd = (
            ["gt", "auth", "status", "--no-input", "--json", GT_AUTH_STATUS_FIELDS]
            if cli == "gt"
            else ["tea", "login", "list", "--output", "json"]
        )
        result = run(cmd)
        label = " ".join(cmd[:3])
        if result.returncode:
            errors.append(result.stderr.strip() or f"{label} failed")
            continue
        try:
            rows = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise error_cls(f"{label} returned invalid JSON") from exc
        if not isinstance(rows, list):
            raise error_cls(f"{label} returned invalid JSON")
        profiles = (
            gt_auth_profiles(rows)
            if cli == "gt"
            else [
                {**row, "cli": "tea"}
                for row in rows
                if isinstance(row, dict) and row.get("name")
            ]
        )
        if requested:
            profiles = [p for p in profiles if _profile_matches_requested(p, requested)]
            wrong_host = wrong_host or bool(profiles)
        candidates = [p for p in profiles if login_matches_host(p, host, instance_url)]
        if candidates:
            return candidates
    if wrong_host:
        raise error_cls(f"Gitea login {requested!r} does not match {host_label} {host}")
    if requested:
        raise error_cls(f"Gitea login {requested!r} is not configured")
    detail = f": {'; '.join(errors)}" if errors else ""
    raise error_cls(f"no Gitea login (gt or tea) for {host_label} {host}{detail}")


def http_profile_for(profile: dict[str, Any]) -> dict[str, Any] | None:
    if profile["cli"] == "gt":
        return load_gt_http_profile(profile)
    entry = load_tea_logins().get(profile["name"])
    if (
        entry
        and entry.get("token")
        and entry.get("url")
        and instance_key(entry["url"]) == instance_key(profile.get("url") or "")
    ):
        return entry
    return None


class GiteaRepoRunner:
    """Shared base for repository-scoped Gitea CLI workflows."""

    error_cls: type[RuntimeError] = RuntimeError
    network_error_cls: type[RuntimeError] = RuntimeError
    decision_error_cls: type[RuntimeError] = RuntimeError

    action = "access"

    def __init__(self, repo: Path, base: str, login: str | None) -> None:
        self.repo, self.base, self.requested_login = repo, base, login
        self.auth_profile: dict[str, Any] | None = None
        self.can_force_merge = False
        self.owner: str | None = None
        self.repo_name: str | None = None
        self.repo_slug: str | None = None
        self.summary: dict[str, Any] = {}
        self._http_profiles: dict[tuple[str, str, str], dict[str, Any] | None] = {}

    def log(self, message: str) -> None:
        print(
            f"[{datetime.now().astimezone().strftime('%H:%M:%S')}] {message}",
            file=sys.stderr,
            flush=True,
        )

    def command(
        self, args: list[str], *, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        res = subprocess.run(
            args,
            cwd=self.repo,
            text=True,
            capture_output=True,
            check=False,
        )
        detail = res.stderr.strip() or res.stdout.strip()
        if res.returncode and is_network_error(detail):
            raise self.network_error_cls(
                f"Gitea network access failed; check network connectivity or rerun with network access enabled: {detail}"
            )
        if check and res.returncode:
            raise self.error_cls(f"command failed ({' '.join(args)}): {detail}")
        return res

    def api_for_profile(self, endpoint: str, profile: dict[str, Any]) -> Any:
        login = str(profile.get("name") or "")
        key = (profile["cli"], str(profile.get("url") or ""), login)
        if key not in self._http_profiles:
            self._http_profiles[key] = http_profile_for(profile)
        if prof := self._http_profiles[key]:
            try:
                status, raw = KeepAliveGiteaHTTP.request(prof, endpoint)
            except OSError as exc:
                cls = (
                    self.network_error_cls
                    if is_network_error(str(exc))
                    else self.error_cls
                )
                raise cls(f"Gitea API failed ({endpoint}): {exc}") from exc
            if status >= 400:
                raise self.error_cls(f"HTTP {status}: {raw.strip()}")
        else:
            cmd = build_api_command(profile, endpoint, include=True)
            res = self.command(cmd, check=False)
            status, raw = api_response_status(res), api_response_body(res)
            if res.returncode or (status is not None and status >= 400):
                raise self.error_cls(
                    format_api_failure(res)
                    or f"command failed ({cmd[0]} api {endpoint})"
                )
        if not raw.strip():
            return {}
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise self.error_cls(f"invalid JSON from Gitea API {endpoint}") from exc
        if (
            status is None
            and isinstance(payload, dict)
            and payload.get("message")
            and len(payload) <= 2
        ):
            raise self.error_cls(str(payload["message"]))
        return payload

    def api(self, endpoint: str) -> Any:
        if not (self.auth_profile and self.owner and self.repo_name):
            raise self.error_cls("Gitea repository context is not initialized")
        formatted = endpoint.format(owner=self.owner, repo=self.repo_name)
        return self.api_for_profile(formatted, self.auth_profile)

    def api_paginated(
        self,
        endpoint: str,
        *,
        page_size: int = PAGE_SIZE,
        max_pages: int = MAX_API_PAGES,
    ) -> list[dict[str, Any]]:
        return paginate_list(
            self.api, endpoint, self.error_cls, page_size=page_size, max_pages=max_pages
        )

    def resolve_repository(self) -> None:
        origin = self.command(["git", "remote", "get-url", "origin"]).stdout.strip()
        host, instance, owner, name = parse_origin(origin, self.error_cls)
        self.owner, self.repo_name, self.repo_slug = owner, name, f"{owner}/{name}"
        candidates = matching_profiles(
            host,
            instance,
            self.requested_login,
            "origin host",
            lambda cmd: self.command(cmd, check=False),
            self.error_cls,
        )
        cli = candidates[0]["cli"]
        errors: dict[str, str] = {}
        net_err: Exception | None = None
        accessible: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for prof in candidates:
            login_key = str(prof["name"])
            try:
                repo = self.api_for_profile(f"/repos/{self.repo_slug}", prof)
            except self.network_error_cls as exc:
                net_err, errors[login_key] = (net_err or exc), str(exc)
                continue
            except self.error_cls as exc:
                errors[login_key] = str(exc)
                continue
            if not isinstance(repo, dict):
                errors[login_key] = "Gitea returned unexpected repository data"
            elif (
                str(repo.get("full_name") or "").casefold() != self.repo_slug.casefold()
            ):
                errors[login_key] = str(repo.get("message") or "repository not found")
            elif not (
                (repo.get("permissions") or {}).get("push")
                or (repo.get("permissions") or {}).get("admin")
            ):
                errors[login_key] = (
                    "repository is visible but the login has no push permission"
                )
            else:
                accessible.append((prof, repo))

        if len(accessible) > 1:
            names = ", ".join(str(p["name"]) for p, _ in accessible)
            raise self.decision_error_cls(
                f"multiple {cli} logins can {self.action} {self.repo_slug}: {names}; pass --login"
            )
        if accessible:
            prof, repo = accessible[0]
            self.auth_profile = prof
            self.can_force_merge = bool((repo.get("permissions") or {}).get("admin"))
            canonical = str(repo["full_name"])
            self.owner, self.repo_name = canonical.split("/", 1)
            self.repo_slug = canonical
            self.summary["login"], self.summary["repository"] = (
                str(prof["name"]),
                canonical,
            )
            return

        if net_err is not None:
            raise net_err
        raise self.error_cls(
            f"no {cli} login with push access to {self.repo_slug}; pass --login. {'; '.join(f'{k}: {v}' for k, v in errors.items())}"
        )

    def stage(self, name: str):
        runner = self

        class _Stage:
            def __enter__(self):
                self.started = time.monotonic()
                runner.log(name)
                return self

            def __exit__(self, exc_type, exc, tb):
                runner.summary["stages"].append(
                    {
                        "name": name,
                        "duration_seconds": round(time.monotonic() - self.started, 2),
                        "status": "failed" if exc else "success",
                    }
                )
                return False

        return _Stage()

    def get_pr(self, number: int) -> dict[str, Any]:
        return self.api(f"/repos/{{owner}}/{{repo}}/pulls/{number}")

    def get_pr_at_head(self, number: int, expected_head: str) -> dict[str, Any]:
        pr = self.get_pr(number)
        actual = (pr.get("head") or {}).get("sha")
        if not actual or actual != expected_head:
            raise self.error_cls(
                f"PR #{number} head changed: expected={expected_head}, actual={actual}"
            )
        return pr

    def merge_and_read_back(
        self,
        number: int,
        expected_head: str,
        raw_fields: Sequence[tuple[str, str]],
        typed_fields: Sequence[tuple[str, str]],
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
        if not self.auth_profile or not self.repo_slug:
            raise self.error_cls("Gitea repository context is not initialized")
        cmd = build_api_command(
            self.auth_profile,
            f"/repos/{self.repo_slug}/pulls/{number}/merge",
            method="POST",
            raw_fields=[*raw_fields, ("head_commit_id", expected_head)],
            typed_fields=typed_fields,
            include=True,
        )
        try:
            res = self.command(cmd, check=False)
        except self.network_error_cls:
            ref = self.get_pr_at_head(number, expected_head)
            if not ref.get("merged"):
                raise
            return subprocess.CompletedProcess(cmd, 0, "", ""), ref
        return res, self.get_pr_at_head(number, expected_head)


def run_cli_json(
    fn: Callable[[], dict[str, Any]],
    error_cls: type[Exception],
    net_cls: type[Exception],
    decision_cls: type[Exception] | None = None,
    summary_ref: Callable[[], dict[str, Any] | None] | None = None,
) -> int:
    try:
        out = fn()
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    except (error_cls, OSError) as exc:
        summary = (summary_ref() if summary_ref else None) or {
            "status": "failed",
            "repository": None,
            "stages": [],
        }
        if isinstance(exc, net_cls):
            summary["status"] = "network_access_required"
        elif decision_cls is not None and isinstance(exc, decision_cls):
            summary["status"] = "decision_required"
        else:
            summary["status"] = "failed"
        summary["error"] = str(exc)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 1
    finally:
        KeepAliveGiteaHTTP.close_all()
