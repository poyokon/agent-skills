#!/usr/bin/env python3
"""Deterministic Release Please publication for Gitea repositories."""

from __future__ import annotations

import argparse
import functools
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

if __package__ in {None, ""}:
    _here = Path(__file__).resolve()
    sys.path.insert(0, str(_here.parent))
    sys.path.insert(0, str(_here.parents[1]))

from agent_skills._gitea import (
    MAX_API_PAGES,
    PAGE_SIZE,
    GiteaRepoRunner,
    api_response_message,
    api_response_status,
    format_api_failure,
    latest_decisive_review_states,
    run_cli_json,
    validate_repo_root,
)
from agent_skills._gitea import require_merge_commit_sha as _require_sha

RELEASE_TITLE = re.compile(
    r"^chore\((?P<branch>[^)]+)\): release (?:(?P<component>\S+)\s+)?v?(?P<version>\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)$"
)
UNSUPPORTED_GLOB_CHARS = set("{}")
FORCE_MERGE_GATE_MESSAGES = ("Not all required status checks successful",)


class ReleaseError(RuntimeError):
    pass


class NetworkAccessRequired(ReleaseError):
    pass


def require_merge_commit_sha(pr: dict[str, Any], number: int) -> str:
    return _require_sha(pr, number, ReleaseError, "Release PR")


def is_force_merge_gate_failure(result: subprocess.CompletedProcess[str]) -> bool:
    if api_response_status(result) != 405:
        return False
    msg = api_response_message(result).casefold()
    return any(
        msg == e.casefold() or msg.startswith(f"{e.casefold()}:")
        for e in FORCE_MERGE_GATE_MESSAGES
    )


@functools.lru_cache(maxsize=256)
def _glob_to_regex_src(pattern: str) -> str:
    out, i, n = [], 0, len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                has_slash = i + 2 < n and pattern[i + 2] == "/"
                out.append("(?:.*/)?" if has_slash else ".*")
                i += 3 if has_slash else 2
            else:
                out.append("[^/]*")
                i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "[" and (end := pattern.find("]", i + 1)) != -1:
            body = pattern[i + 1 : end]
            out.append(f"[{'^' + body[1:] if body.startswith('!') else body}]")
            i = end + 1
        else:
            out.append(re.escape(ch))
            i += 1
    return "".join(out)


@functools.lru_cache(maxsize=256)
def _compile_glob(pattern: str) -> re.Pattern[str]:
    return re.compile(f"^{_glob_to_regex_src(pattern)}$")


@functools.lru_cache(maxsize=128)
def _compile_glob_union(raw: str) -> re.Pattern[str] | None:
    parts: list[str] = []
    for item in raw.split(";"):
        cleaned = item.strip()
        if not cleaned:
            continue
        if any(ch in cleaned for ch in UNSUPPORTED_GLOB_CHARS):
            raise ReleaseError(
                f"unsupported branch-protection glob pattern {cleaned!r}; "
                "cannot safely verify protected files"
            )
        parts.append(_glob_to_regex_src(cleaned.lstrip("/")))
    return re.compile(f"^(?:{'|'.join(parts)})$") if parts else None


def glob_matches_path(path: str, pattern: str) -> bool:
    cleaned = pattern.strip()
    if not cleaned:
        return False
    if any(ch in cleaned for ch in UNSUPPORTED_GLOB_CHARS):
        raise ReleaseError(
            f"unsupported branch-protection glob pattern {cleaned!r}; "
            "cannot safely verify protected files"
        )
    return bool(_compile_glob(cleaned.lstrip("/")).match(path.lstrip("/")))


def matches_protected_file_patterns(
    paths: list[str], protected_raw: str, unprotected_raw: str
) -> list[str]:
    prot_re = _compile_glob_union(protected_raw)
    if prot_re is None:
        return []
    unprot_re = _compile_glob_union(unprotected_raw)
    if unprot_re is None:
        return [p for p in paths if prot_re.match(p.lstrip("/"))]
    return [
        p
        for p in paths
        if (norm := p.lstrip("/")) and prot_re.match(norm) and not unprot_re.match(norm)
    ]


def has_active_official_review_request(reviews: list[dict[str, Any]]) -> bool:
    return any(
        not r.get("dismissed") and str(r.get("state") or "").upper() == "REQUEST_REVIEW"
        for r in reviews
    )


def detect_include_v_in_tag(repo: Path) -> bool | None:
    cfg = repo / "release-please-config.json"
    if not cfg.is_file():
        return None
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    root_pkg = (
        (data.get("packages") or {}).get(".")
        if isinstance(data.get("packages"), dict)
        else None
    )
    if isinstance(root_pkg, dict) and isinstance(
        root_pkg.get("include-v-in-tag"), bool
    ):
        return root_pkg["include-v-in-tag"]
    return (
        data["include-v-in-tag"]
        if isinstance(data.get("include-v-in-tag"), bool)
        else None
    )


class Publisher(GiteaRepoRunner):
    action = "publish"
    error_cls = ReleaseError
    network_error_cls = NetworkAccessRequired
    decision_error_cls = ReleaseError

    def __init__(
        self,
        repo: Path,
        base: str,
        workflow: str,
        release_head_prefix: str,
        poll_interval: int,
        timeout: int,
        dry_run: bool,
        login: str | None,
        tag_prefix: str | None = None,
    ) -> None:
        super().__init__(repo, base, login)
        (
            self.workflow,
            self.release_head_prefix,
            self.poll_interval,
            self.timeout,
            self.tag_prefix,
        ) = (
            workflow,
            release_head_prefix,
            poll_interval,
            timeout,
            tag_prefix,
        )
        self.summary = {
            "repository": None,
            "login": None,
            "base": base,
            "workflow": workflow,
            "status": "running",
            "dry_run": dry_run,
            "release_pr": None,
            "version": None,
            "tag": None,
            "workflow_run": None,
            "force_merge_used": False,
            "warnings": [],
            "stages": [],
        }

    def wait(self, description: str, check_fn):
        deadline = time.monotonic() + self.timeout
        while True:
            if (val := check_fn()) is not None:
                return val
            if time.monotonic() >= deadline:
                raise ReleaseError(
                    f"timed out after {self.timeout}s waiting for {description}"
                )
            time.sleep(self.poll_interval)

    def open_release_prs(self) -> list[dict[str, Any]]:
        return [
            pr
            for pr in self.api_paginated("/repos/{owner}/{repo}/pulls?state=open")
            if (pr.get("base") or {}).get("ref") == self.base
            and (pr.get("head") or {})
            .get("ref", "")
            .startswith(self.release_head_prefix)
        ]

    def select_release_pr(self, explicit_pr: int | None) -> dict[str, Any]:
        if explicit_pr is not None:
            return self.get_pr(explicit_pr)
        cands = self.open_release_prs()
        if len(cands) != 1:
            raise ReleaseError(
                f"expected exactly one open Release PR, found {len(cands)}"
            )
        return cands[0]

    def validate_release_pr(self, pr: dict[str, Any]) -> str:
        num, merged = int(pr["number"]), bool(pr.get("merged"))
        title = str(pr.get("title") or "")
        match = RELEASE_TITLE.fullmatch(title)
        if match is None:
            raise ReleaseError(f"unexpected Release PR title: {title!r}")
        for cond, msg in (
            (
                pr.get("state") != "open" and not merged,
                f"Release PR #{num} is not open",
            ),
            (bool(pr.get("draft")) and not merged, f"Release PR #{num} is a draft"),
            (
                match.group("branch") != self.base,
                f"Release PR title targets {match.group('branch')}, not {self.base}",
            ),
            (
                (pr.get("base") or {}).get("ref") != self.base,
                f"Release PR does not target {self.base}",
            ),
            (
                not (pr.get("head") or {})
                .get("ref", "")
                .startswith(self.release_head_prefix),
                "PR is not a Release Please branch",
            ),
            (pr.get("mergeable") is False and not merged, "Release PR has conflicts"),
            (
                pr.get("mergeable") is not True and not merged,
                "Release PR conflict status is not confirmed",
            ),
        ):
            if cond:
                raise ReleaseError(msg)
        return match.group("version")

    def branch_protection_for_base(self) -> dict[str, Any]:
        try:
            prot = self.api(
                f"/repos/{{owner}}/{{repo}}/branch_protections/{quote(self.base, safe='')}"
            )
            if isinstance(prot, dict):
                return prot
        except NetworkAccessRequired:
            raise
        except ReleaseError:
            pass
        rules = self.api("/repos/{owner}/{repo}/branch_protections")
        if not isinstance(rules, list):
            raise ReleaseError("Gitea returned invalid branch protection data")
        matched = [
            (int(r.get("priority") or 0), idx, r)
            for idx, r in enumerate(rules)
            if isinstance(r, dict)
            and (p := str(r.get("rule_name") or r.get("branch_name") or ""))
            and glob_matches_path(self.base, p)
        ]
        if not matched:
            raise ReleaseError(
                f"no matching branch protection rule found for {self.base}"
            )
        return min(matched, key=lambda x: (x[0], x[1]))[2]

    def pr_reviews(self, number: int) -> list[dict[str, Any]]:
        return self.api_paginated(f"/repos/{{owner}}/{{repo}}/pulls/{number}/reviews")

    def pr_files(self, number: int) -> list[dict[str, Any]]:
        return self.api_paginated(f"/repos/{{owner}}/{{repo}}/pulls/{number}/files")

    def pr_commits(self, number: int) -> list[dict[str, Any]]:
        return self.api_paginated(f"/repos/{{owner}}/{{repo}}/pulls/{number}/commits")

    def validate_release_force_merge_policy(
        self, expected_head: str, pr: dict[str, Any]
    ) -> None:
        prot = self.branch_protection_for_base()
        if not isinstance(prot, dict):
            raise ReleaseError("Gitea returned invalid branch protection data")
        if not (
            bool(prot.get("enable_status_check"))
            and int(prot.get("required_approvals") or 0) > 0
        ):
            raise ReleaseError(
                "administrator force merge requires target branch protection to enable both CI status checks and required approvals"
            )
        head = quote(expected_head, safe="")
        combined = self.api(f"/repos/{{owner}}/{{repo}}/commits/{head}/status?limit=1")
        if (
            not isinstance(combined, dict)
            or "total_count" not in combined
            or (
                combined.get("statuses") is not None
                and not isinstance(combined.get("statuses"), list)
            )
        ):
            raise ReleaseError("Gitea returned invalid commit status data")
        if int(combined["total_count"]) != 0 or combined.get("statuses"):
            raise ReleaseError(
                "administrator force merge is limited to Release PR heads with no CI status results"
            )
        num = int(pr["number"])
        if pr.get("draft"):
            raise ReleaseError(
                "administrator force merge refused because the Release PR is a draft"
            )
        reviews = self.pr_reviews(num)
        if any(
            s == "REQUEST_CHANGES"
            for s in latest_decisive_review_states(reviews).values()
        ):
            raise ReleaseError(
                "administrator force merge refused because the Release PR has outstanding request-changes reviews"
            )
        if prot.get(
            "block_on_official_review_requests"
        ) and has_active_official_review_request(reviews):
            raise ReleaseError(
                "administrator force merge refused because the Release PR has pending official review requests"
            )
        if prot.get("block_on_outdated_branch"):
            bdata = self.api(
                f"/repos/{{owner}}/{{repo}}/branches/{quote(self.base, safe='')}"
            )
            commit = bdata.get("commit") if isinstance(bdata, dict) else None
            bsha = (
                (commit.get("id") or commit.get("sha"))
                if isinstance(commit, dict)
                else None
            )
            if not bsha:
                raise ReleaseError(
                    "could not verify base branch head for outdated-branch check"
                )
            cmp_data = self.api(
                f"/repos/{{owner}}/{{repo}}/compare/{head}...{quote(bsha, safe='')}"
            )
            if not isinstance(cmp_data, dict) or "total_commits" not in cmp_data:
                raise ReleaseError(
                    "could not verify whether the Release PR branch is outdated"
                )
            if int(cmp_data["total_commits"]) != 0:
                raise ReleaseError(
                    f"administrator force merge refused because the Release PR branch is behind {self.base}"
                )
        if (prot_raw := str(prot.get("protected_file_patterns") or "")).strip():
            changed = [
                p
                for f in self.pr_files(num)
                if isinstance(f, dict)
                for k in ("filename", "previous_filename")
                if (p := str(f.get(k) or "").strip())
            ]
            if blocked := matches_protected_file_patterns(
                changed, prot_raw, str(prot.get("unprotected_file_patterns") or "")
            ):
                raise ReleaseError(
                    f"administrator force merge refused because the Release PR modifies protected files: {', '.join(blocked)}"
                )
        if prot.get("require_signed_commits"):
            commits = self.pr_commits(num)
            if not commits:
                raise ReleaseError(
                    "administrator force merge refused because commit signatures could not be verified"
                )
            if any(
                ((c.get("commit") or {}).get("verification") or {}).get("verified")
                is not True
                for c in commits
            ):
                raise ReleaseError(
                    "administrator force merge refused because the Release PR contains unsigned or unverified commits"
                )

    def merge_release_pr(self, number: int, expected_head: str) -> dict[str, Any]:
        pr = self.get_pr_at_head(number, expected_head)
        if pr.get("merged"):
            return pr
        raw_fields = [("do", "rebase")]
        typed_fields = [("delete_branch_after_merge", "true")]
        res, ref = self.merge_and_read_back(
            number, expected_head, raw_fields, typed_fields
        )
        if ref.get("merged"):
            return ref
        detail = format_api_failure(res) or "merge state unchanged"

        def refuse(reason: str) -> ReleaseError:
            return ReleaseError(
                f"Release PR #{number} normal merge failed: {detail}; {reason}"
            )

        if not is_force_merge_gate_failure(res):
            raise refuse(
                "administrator force merge refused because Gitea did not report a recognized branch-protection gate"
            )
        try:
            self.validate_release_pr(ref)
            if not self.can_force_merge:
                raise ReleaseError(
                    f"Gitea login {self.summary['login']!r} has no repository administrator permission"
                )
            self.validate_release_force_merge_policy(expected_head, pr=ref)
        except (ReleaseError, TypeError, ValueError) as exc:
            raise refuse(f"administrator force merge refused: {exc}") from exc

        fres, fref = self.merge_and_read_back(
            number, expected_head, raw_fields, [*typed_fields, ("force_merge", "true")]
        )
        if fref.get("merged"):
            self.summary["force_merge_used"] = True
            return fref
        raise refuse(
            f"administrator force merge failed: {format_api_failure(fres) or 'merge state unchanged'}"
        )

    def workflow_runs(self) -> list[dict[str, Any]]:
        data = self.api(
            f"/repos/{{owner}}/{{repo}}/actions/runs?branch={quote(self.base, safe='')}&limit=30"
        )
        return data.get("workflow_runs") or data.get("runs") or []

    def workflow_jobs(self, run_id: int) -> list[dict[str, Any]]:
        jobs: list[dict[str, Any]] = []
        for page in range(1, MAX_API_PAGES + 1):
            data = self.api(
                f"/repos/{{owner}}/{{repo}}/actions/runs/{run_id}/jobs?page={page}&limit={PAGE_SIZE}"
            )
            if not isinstance(data, dict) or not isinstance(
                (batch := data.get("jobs") or []), list
            ):
                raise ReleaseError(
                    f"Gitea returned invalid jobs data for workflow #{run_id}"
                )
            jobs.extend(batch)
            if len(batch) < PAGE_SIZE or (
                isinstance(data.get("total_count"), int)
                and len(jobs) >= data["total_count"]
            ):
                return jobs
        raise ReleaseError(
            f"workflow #{run_id} jobs exceeded {PAGE_SIZE * MAX_API_PAGES} items"
        )

    def wait_for_workflow(self, head_sha: str) -> dict[str, Any]:
        return self.wait(
            "release workflow creation",
            lambda: max(
                (
                    r
                    for r in self.workflow_runs()
                    if r.get("head_sha") == head_sha
                    and Path(str(r.get("path") or "").split("@", 1)[0]).name
                    == self.workflow
                ),
                key=lambda x: x.get("id", 0),
                default=None,
            ),
        )

    def wait_for_workflow_completion(self, run_id: int) -> dict[str, Any]:
        run = self.wait(
            f"workflow #{run_id} completion",
            lambda: (
                r
                if str(
                    (
                        r := self.api(
                            f"/repos/{{owner}}/{{repo}}/actions/runs/{run_id}"
                        )
                    ).get("status")
                    or ""
                ).lower()
                in {"completed", "complete"}
                else None
            ),
        )
        if str(run.get("conclusion") or "").lower() != "success":
            raise ReleaseError(
                f"workflow #{run_id} concluded {run.get('conclusion') or 'without conclusion'}"
            )
        jobs = self.workflow_jobs(run_id)
        if failed := [
            j.get("name")
            for j in jobs
            if str(j.get("conclusion") or "").lower() not in {"success", "skipped"}
        ]:
            raise ReleaseError(f"workflow #{run_id} has unsuccessful jobs: {failed}")
        if not any(str(j.get("conclusion") or "").lower() == "success" for j in jobs):
            raise ReleaseError(f"workflow #{run_id} has no successful jobs")
        return run

    def candidate_tags(self, version: str) -> list[str]:
        if self.tag_prefix is not None:
            return [f"{self.tag_prefix}{version}"]
        return (
            [version, f"v{version}"]
            if detect_include_v_in_tag(self.repo) is False
            else [f"v{version}", version]
        )

    def verify_tag(self, version: str, expected_commit: str | None = None) -> str:
        cands, last_err = self.candidate_tags(version), ""
        for tag_name in cands:
            try:
                tag = self.api(
                    f"/repos/{{owner}}/{{repo}}/tags/{quote(tag_name, safe='')}"
                )
            except NetworkAccessRequired:
                raise
            except ReleaseError as exc:
                last_err = str(exc)
                continue
            if not isinstance(tag, dict) or tag.get("name") != tag_name:
                last_err = f"Tag API returned unexpected data for {tag_name}"
                continue
            if expected_commit is not None:
                sha = str((tag.get("commit") or {}).get("sha") or "")
                if not sha:
                    raise ReleaseError(
                        f"remote Tag {tag_name} did not include a target commit SHA"
                    )
                if sha != expected_commit:
                    raise ReleaseError(
                        f"remote Tag {tag_name} points to {sha}, expected {expected_commit}"
                    )
            return tag_name
        raise ReleaseError(
            f"remote Tag for {version} ({', '.join(cands)}) was not found{': ' + last_err if last_err else ''}"
        )

    def verify_release(self, tag_name: str) -> None:
        try:
            if (
                self.api(
                    f"/repos/{{owner}}/{{repo}}/releases/tags/{quote(tag_name, safe='')}"
                ).get("tag_name")
                != tag_name
            ):
                raise ReleaseError(f"Release API returned the wrong tag for {tag_name}")
        except NetworkAccessRequired:
            raise
        except ReleaseError as exc:
            w = f"Release API verification failed after workflow and Tag success: {exc}"
            self.summary["warnings"].append(w)
            self.log(f"warning: {w}")


def detect_workflow(repo: Path, requested: str | None) -> str:
    if requested:
        return Path(requested).name
    for name in ("release.yaml", "release.yml"):
        if (repo / ".gitea/workflows" / name).is_file():
            return name
    raise ReleaseError("release workflow not found; pass --workflow <filename>")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", required=True, type=Path, help="Gitea worktree root")
    p.add_argument("--release-pr", type=int, help="specific Release Please PR")
    p.add_argument("--base", default="main", help="release target branch")
    p.add_argument(
        "--login",
        help="Gitea account/login profile (gt user or tea login); auto-detected by default",
    )
    p.add_argument("--workflow", help="release workflow filename")
    p.add_argument("--release-head-prefix", help="Release Please branch prefix")
    p.add_argument("--tag-prefix", help="expected Git tag prefix")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--poll-interval", type=int, default=2)
    p.add_argument("--timeout", type=int, default=900)
    args = p.parse_args()
    if args.poll_interval < 1 or args.timeout < 1:
        p.error("poll interval and timeout must be positive")
    return args


def main() -> int:
    args = parse_args()
    repo = args.repo.expanduser().resolve()
    holder: dict[str, Any] = {}

    def run() -> dict[str, Any]:
        validate_repo_root(repo, ReleaseError)
        pub = Publisher(
            repo,
            args.base,
            detect_workflow(repo, args.workflow),
            args.release_head_prefix or f"release-please--branches--{args.base}",
            args.poll_interval,
            args.timeout,
            args.dry_run,
            args.login,
            args.tag_prefix,
        )
        holder["s"] = pub.summary
        with pub.stage("validate environment"):
            pub.resolve_repository()
        with pub.stage("select Release PR"):
            pr = pub.select_release_pr(args.release_pr)
        with pub.stage("validate Release PR"):
            version = pub.validate_release_pr(pr)
            num, head = int(pr["number"]), (pr.get("head") or {}).get("sha")
            if not head:
                raise ReleaseError(f"Release PR #{num} has no head SHA")
            pub.summary["version"] = version
            pub.summary["release_pr"] = {
                "number": num,
                "url": pr.get("html_url"),
                "already_merged": bool(pr.get("merged")),
                "expected_head": head,
            }
        if args.dry_run:
            pub.summary["status"] = "dry-run"
            return pub.summary
        with pub.stage(f"rebase merge Release PR #{num}"):
            rhead = require_merge_commit_sha(pub.merge_release_pr(num, head), num)
        with pub.stage("wait for release workflow"):
            run_id = int((wf := pub.wait_for_workflow(rhead))["id"])
            pub.summary["workflow_run"] = {"id": run_id, "url": wf.get("html_url")}
        with pub.stage(f"wait for workflow #{run_id}"):
            pub.summary["workflow_run"]["url"] = (
                pub.wait_for_workflow_completion(run_id).get("html_url")
                or pub.summary["workflow_run"]["url"]
            )
        with pub.stage(f"verify release {version}"):
            pub.summary["tag"] = (tag := pub.verify_tag(version, expected_commit=rhead))
            pub.verify_release(tag)
        pub.summary["status"] = "success"
        return pub.summary

    return run_cli_json(
        run, ReleaseError, NetworkAccessRequired, None, lambda: holder.get("s")
    )


if __name__ == "__main__":
    raise SystemExit(main())
