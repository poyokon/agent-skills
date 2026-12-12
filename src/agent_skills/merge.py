#!/usr/bin/env python3
"""Deterministically validate and merge one ordinary Gitea pull request."""

from __future__ import annotations

import argparse
import concurrent.futures
import re
import sys
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    _here = Path(__file__).resolve()
    sys.path.insert(0, str(_here.parent))
    sys.path.insert(0, str(_here.parents[1]))

from agent_skills._gitea import (
    GiteaRepoRunner,
    latest_decisive_review_states,
    run_cli_json,
    validate_repo_root,
)
from agent_skills._gitea import require_merge_commit_sha as _require_sha

CONVENTIONAL_TITLE = re.compile(
    r"^(?P<type>feat|fix|perf|refactor|docs|test|build|ci|chore|style|revert)"
    r"(?:\((?P<scope>[^)]+)\))?(?P<breaking>!)?:\s+(?P<description>\S.*)"
)
BREAKING_CHANGE_FOOTER = re.compile(
    r"^BREAKING[ -]CHANGE:\s*(?P<detail>\S.*)", re.MULTILINE
)
TEMPORARY_TITLE = re.compile(
    r"(?:^fixup!|^squash!|\bWIP\b|debug|临时|修复(?:测试|CI)|address(?:ing)? review|review (?:fix|change|adjustment))",
    re.IGNORECASE,
)
ISSUE_REFERENCE = re.compile(r"(?<![\w/])#(\d+)\b")
RELEASE_BRANCH_PREFIX = "release-please--branches--"
PROTECTED_BRANCHES = frozenset({"main", "master", "dev", "develop"})


class MergeError(RuntimeError):
    pass


class DecisionRequired(MergeError):
    pass


class NetworkAccessRequired(MergeError):
    pass


def require_merge_commit_sha(pr: dict[str, Any], number: int) -> str:
    return _require_sha(pr, number, MergeError, "PR")


def validate_squash_title(title: str | None) -> str:
    candidate = str(title or "").strip()
    m = CONVENTIONAL_TITLE.fullmatch(candidate)
    if not m or (
        m.group("type") not in {"feat", "fix", "perf"} and not m.group("breaking")
    ):
        raise MergeError(
            "squash merge requires a release-triggering Conventional Commit title "
            "(feat, fix, perf, or breaking type!); rename the PR or pass --squash-title"
        )
    return candidate


def promote_breaking_title(title: str, match: re.Match[str]) -> str:
    if match.group("breaking"):
        return title
    scope = match.group("scope")
    return f"{match.group('type')}{f'({scope})' if scope else ''}!: {match.group('description')}"


def extract_breaking_change_footers(commits: list[dict[str, Any]]) -> str | None:
    footers: list[str] = []
    for c in commits:
        for m in BREAKING_CHANGE_FOOTER.finditer(
            str(c.get("commit", {}).get("message") or "")
        ):
            line = f"BREAKING CHANGE: {m.group('detail').strip()}"
            if line not in footers:
                footers.append(line)
    return "\n".join(footers) if footers else None


def _commits_have_breaking(commits: list[dict[str, Any]]) -> bool:
    for c in commits:
        msg = str(c.get("commit", {}).get("message") or "")
        first = msg.splitlines()[0].strip() if msg.splitlines() else ""
        m = CONVENTIONAL_TITLE.fullmatch(first)
        if BREAKING_CHANGE_FOOTER.search(msg) or (m and m.group("breaking")):
            return True
    return False


def select_squash_title(
    commits: list[dict[str, Any]],
    pr_title: str | None = None,
    explicit_title: str | None = None,
) -> tuple[str, str]:
    if explicit_title is not None:
        return validate_squash_title(explicit_title), "explicit"
    any_breaking = _commits_have_breaking(commits)
    if pr_title is not None and not TEMPORARY_TITLE.search(
        cleaned := str(pr_title).strip()
    ):
        try:
            validated = validate_squash_title(cleaned)
            if any_breaking and (m := CONVENTIONAL_TITLE.fullmatch(validated)):
                validated = promote_breaking_title(validated, m)
            return validated, "pull request"
        except MergeError:
            pass
    ranks = {"feat": 1, "fix": 2, "perf": 3}
    cands: list[tuple[int, int, str]] = []
    for idx, c in enumerate(commits):
        msg = str(c.get("commit", {}).get("message") or "")
        title = msg.splitlines()[0].strip() if msg.splitlines() else ""
        m = CONVENTIONAL_TITLE.fullmatch(title)
        if not m or TEMPORARY_TITLE.search(title):
            continue
        if m.group("breaking") or BREAKING_CHANGE_FOOTER.search(msg):
            cands.append((0, idx, promote_breaking_title(title, m)))
        elif (rank := ranks.get(m.group("type"))) is not None:
            cands.append((rank, idx, title))
    if not cands:
        raise MergeError(
            "squash merge has no release-triggering Conventional Commit title; pass --squash-title"
        )
    selected = min(cands)[2]
    if any_breaking and (m := CONVENTIONAL_TITLE.fullmatch(selected)):
        selected = promote_breaking_title(selected, m)
    return selected, "pull request commits"


class Merger(GiteaRepoRunner):
    action = "merge"
    error_cls = MergeError
    network_error_cls = NetworkAccessRequired
    decision_error_cls = DecisionRequired

    def __init__(
        self,
        repo: Path,
        base: str,
        merge_strategy: str,
        dry_run: bool,
        skip_ci_check: bool,
        login: str | None,
    ) -> None:
        super().__init__(repo, base, login)
        self.requested_merge_strategy, self.skip_ci_check = (
            merge_strategy,
            skip_ci_check,
        )
        self._commit_cache: dict[int, list[dict[str, Any]]] = {}
        self.summary = {
            "repository": None,
            "login": None,
            "base": base,
            "status": "running",
            "dry_run": dry_run,
            "pr": None,
            "merge_strategy": None,
            "merge_commit_sha": None,
            "cleanup": None,
            "stages": [],
        }

    def is_protected_branch(self, branch: str | None) -> bool:
        return (
            not branch
            or branch in (PROTECTED_BRANCHES | {self.base})
            or branch.startswith(RELEASE_BRANCH_PREFIX)
        )

    def latest_review_states(self, number: int) -> dict[int, str]:
        return latest_decisive_review_states(
            self.api_paginated(f"/repos/{{owner}}/{{repo}}/pulls/{number}/reviews")
        )

    def pr_commits(self, number: int) -> list[dict[str, Any]]:
        if number not in self._commit_cache:
            self._commit_cache[number] = self.api_paginated(
                f"/repos/{{owner}}/{{repo}}/pulls/{number}/commits"
            )
        return self._commit_cache[number]

    def select_merge_strategy(self, number: int) -> dict[str, Any]:
        if self.requested_merge_strategy != "auto":
            return {
                "requested": self.requested_merge_strategy,
                "selected": self.requested_merge_strategy,
                "reason": "explicitly selected by the user",
            }
        titles = [
            (
                ls[0].strip()
                if (ls := str(c.get("commit", {}).get("message") or "").splitlines())
                else ""
            )
            for c in self.pr_commits(number)
        ]
        ev: dict[str, Any] = {
            "requested": "auto",
            "commit_count": len(titles),
            "titles": titles,
        }
        if len(titles) == 1:
            return {**ev, "selected": "rebase", "reason": "the PR contains one commit"}
        if temp := [t for t in titles if TEMPORARY_TITLE.search(t)]:
            return {
                **ev,
                "selected": "squash",
                "reason": "temporary, CI, debug, or review-only commits were detected",
                "temporary_commits": temp,
            }
        matches = [CONVENTIONAL_TITLE.match(t) for t in titles]
        if all(matches):
            issue_sets = [set(ISSUE_REFERENCE.findall(t)) for t in titles]
            issues = set().union(*issue_sets) if issue_sets else set()
            if all(issue_sets):
                sel = "rebase" if len(issues) > 1 else "squash"
                why = (
                    "clean conventional commits independently reference multiple Issues"
                    if sel == "rebase"
                    else "multiple conventional commits belong to one Issue"
                )
                return {**ev, "selected": sel, "reason": why, "issues": sorted(issues)}
            areas = {m.group("scope") or m.group("type") for m in matches if m}
            if not issues and len(areas) > 1:
                return {
                    **ev,
                    "selected": "rebase",
                    "reason": "clean conventional commits represent distinct scopes",
                    "scopes": sorted(areas),
                }
        ev.update(
            {
                "selected": None,
                "recommended": "squash",
                "alternatives": ["rebase", "merge"],
                "reason": "commit history does not provide enough evidence for a safe automatic choice",
            }
        )
        self.summary["merge_strategy"] = ev
        raise DecisionRequired(ev["reason"])

    def validate_pr(self, pr: dict[str, Any]) -> None:
        num = int(pr["number"])
        if str((pr.get("head") or {}).get("ref") or "").startswith(
            RELEASE_BRANCH_PREFIX
        ):
            raise MergeError(
                f"PR #{num} is a Release Please PR; use gitea-release instead"
            )
        if (pr.get("base") or {}).get("ref") != self.base:
            raise MergeError(f"PR #{num} does not target {self.base}")
        if pr.get("merged"):
            return
        for cond, msg in (
            (pr.get("state") != "open", f"PR #{num} is not open"),
            (bool(pr.get("draft")), f"PR #{num} is a draft"),
            (pr.get("mergeable") is False, f"PR #{num} has conflicts"),
            (
                pr.get("mergeable") is not True,
                f"PR #{num} conflict status is not confirmed",
            ),
        ):
            if cond:
                raise MergeError(msg)
        head = (pr.get("head") or {}).get("sha")
        if not head:
            raise MergeError(f"PR #{num} has no head SHA")
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            sf = (
                None
                if self.skip_ci_check
                else pool.submit(
                    self.api, f"/repos/{{owner}}/{{repo}}/commits/{head}/status"
                )
            )
            rf = pool.submit(self.latest_review_states, num)
            cf = (
                pool.submit(
                    self.api_paginated, f"/repos/{{owner}}/{{repo}}/pulls/{num}/commits"
                )
                if self.requested_merge_strategy in {"auto", "squash"}
                else None
            )
            status, reviews = (sf.result() if sf else None), rf.result()
            if cf:
                self._commit_cache[num] = cf.result()
        if not self.skip_ci_check:
            state = status.get("state") if isinstance(status, dict) else None
            if str(state or "").lower() != "success":
                raise MergeError(
                    f"PR #{num} CI is {state or 'missing'}, expected success"
                )
        if any(s == "REQUEST_CHANGES" for s in reviews.values()):
            raise MergeError(f"PR #{num} has outstanding request-changes reviews")

    def merge_pr(
        self,
        number: int,
        strategy: str,
        expected_head: str,
        delete_branch: bool,
        squash_title: str | None = None,
        squash_message: str | None = None,
    ) -> dict[str, Any]:
        raw_fields = [("do", strategy)]
        typed_fields = [("delete_branch_after_merge", str(delete_branch).lower())]
        if strategy == "squash":
            raw_fields.append(
                ("merge_title_field", validate_squash_title(squash_title))
            )
            if squash_message:
                raw_fields.append(("merge_message_field", squash_message))
        res, ref = self.merge_and_read_back(
            number, expected_head, raw_fields, typed_fields
        )
        if ref.get("merged"):
            return ref
        raise MergeError(
            f"PR #{number} merge failed: {res.stderr.strip() or res.stdout.strip() or 'merge state unchanged'}"
        )

    def checked_out_branches(self) -> set[str] | None:
        res = self.command(["git", "worktree", "list", "--porcelain"], check=False)
        if res.returncode or not res.stdout.startswith("worktree "):
            return None
        return {
            line.removeprefix("branch ")
            for line in res.stdout.splitlines()
            if line.startswith("branch ")
        }

    def cleanup(
        self,
        feature_branch: str | None,
        expected_head: str | None,
        remote_cleanup_requested: bool,
    ) -> None:
        if feature_branch and feature_branch.startswith(RELEASE_BRANCH_PREFIX):
            raise MergeError("refusing to clean a Release Please branch")
        protected = self.is_protected_branch(feature_branch)
        remote = (
            "skipped: feature branch is protected"
            if protected
            else (
                "requested atomically with merge"
                if remote_cleanup_requested
                else "skipped: PR was already merged"
            )
        )
        outcome: dict[str, Any] = {
            "requested": True,
            "local": "not-needed",
            "remote": remote,
        }
        self.summary["cleanup"] = outcome
        if protected or not feature_branch or not expected_head:
            return
        if (
            self.command(["git", "branch", "--show-current"]).stdout.strip()
            == feature_branch
        ):
            if self.command(["git", "status", "--porcelain"]).stdout.strip():
                outcome["local"] = "skipped: feature branch is checked out and dirty"
                return
            if self.command(["git", "switch", self.base], check=False).returncode:
                outcome["local"] = "skipped: could not switch to base branch"
                return
        ref = f"refs/heads/{feature_branch}"
        checked_out = self.checked_out_branches()
        if checked_out is None:
            outcome["local"] = "skipped: could not verify checked-out branches"
        elif ref in checked_out:
            outcome["local"] = (
                "skipped: feature branch is checked out in another worktree"
            )
        elif (
            self.command(
                ["git", "show-ref", "--verify", "--quiet", ref], check=False
            ).returncode
            == 0
        ):
            if self.command(["git", "rev-parse", ref]).stdout.strip() != expected_head:
                outcome["local"] = "skipped: local feature branch moved"
            else:
                self.command(["git", "update-ref", "-d", ref, expected_head])
                outcome["local"] = f"deleted {feature_branch} at expected head"


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", required=True, type=Path, help="Gitea worktree root")
    p.add_argument("--pr", required=True, type=int, help="pull request number")
    p.add_argument(
        "--merge-strategy",
        choices=("auto", "rebase", "squash", "merge"),
        default="auto",
    )
    p.add_argument("--base", default="main", help="target branch")
    p.add_argument(
        "--login",
        help="Gitea account/login profile (gt user or tea login); auto-detected by default",
    )
    p.add_argument(
        "--squash-title", help="release-triggering title overriding automatic selection"
    )
    p.add_argument(
        "--keep-branch",
        dest="cleanup",
        action="store_false",
        help="preserve the feature branch after merge",
    )
    p.add_argument(
        "--skip-ci-check", action="store_true", help="allow merge without successful CI"
    )
    p.add_argument("--dry-run", action="store_true")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    repo = args.repo.expanduser().resolve()
    holder: dict[str, Any] = {}

    def run() -> dict[str, Any]:
        validate_repo_root(repo, MergeError)
        m = Merger(
            repo,
            args.base,
            args.merge_strategy,
            args.dry_run,
            args.skip_ci_check,
            args.login,
        )
        holder["s"] = m.summary
        with m.stage("validate environment"):
            m.resolve_repository()
        with m.stage(f"validate PR #{args.pr}"):
            pr = m.get_pr(args.pr)
            m.validate_pr(pr)
            branch, head = (
                (pr.get("head") or {}).get("ref"),
                (pr.get("head") or {}).get("sha"),
            )
            if not head:
                raise MergeError(f"PR #{args.pr} has no head SHA")
            m.summary["pr"] = {
                "number": args.pr,
                "url": pr.get("html_url"),
                "branch": branch,
                "already_merged": bool(pr.get("merged")),
                "expected_head": head,
            }
            strategy = None if pr.get("merged") else m.select_merge_strategy(args.pr)
            m.summary["merge_strategy"] = strategy
            stitle, smsg = None, None
            if strategy and strategy["selected"] == "squash":
                commits = m.pr_commits(args.pr)
                stitle, src = select_squash_title(
                    commits, pr.get("title"), args.squash_title
                )
                smsg = extract_breaking_change_footers(commits)
                strategy["squash_title"], strategy["squash_title_source"] = stitle, src
            elif args.squash_title is not None and not pr.get("merged"):
                raise MergeError("--squash-title requires the squash merge strategy")
        if args.dry_run:
            m.summary["status"] = "dry-run"
            return m.summary
        del_remote = args.cleanup and not m.is_protected_branch(branch)
        merged = pr if pr.get("merged") else None
        if merged is None:
            with m.stage(f"{strategy['selected']} merge PR #{args.pr}"):
                merged = m.merge_pr(
                    args.pr, strategy["selected"], head, del_remote, stitle, smsg
                )
        m.summary["merge_commit_sha"] = require_merge_commit_sha(merged, args.pr)
        if args.cleanup:
            with m.stage("synchronize and clean branch"):
                m.cleanup(
                    branch,
                    head,
                    remote_cleanup_requested=(
                        del_remote and not bool(pr.get("merged"))
                    ),
                )
        else:
            m.summary["cleanup"] = {"requested": False}
        m.summary["status"] = "success"
        return m.summary

    return run_cli_json(
        run,
        MergeError,
        NetworkAccessRequired,
        DecisionRequired,
        lambda: holder.get("s"),
    )


if __name__ == "__main__":
    raise SystemExit(main())
