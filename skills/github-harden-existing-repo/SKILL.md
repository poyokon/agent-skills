---
name: github-harden-existing-repo
description: Harden an existing GitHub repository through backend-only branch rules, real CI gates, Actions permissions, and security settings without changing code or Git history. Use after an exact owner, repository, and existing target branch with commits are supplied, especially after the initial branch upload. Apply a solo-maintainer baseline with zero required human approvals unless team review is explicitly requested. Do not use for an empty repository; use github-create-empty-repo instead.
---

# Harden an Existing GitHub Repository

Apply repository settings to an existing branch while proving that Git content did not change.

## Resolve the exact target

Require the user to provide:

- exact owner or organization login
- exact repository name
- exact existing target branch

Never infer the repository or branch from the working directory, a remote, another task, or conventional names such as `main`. Ask one concise question for missing values and make no mutation until all three are explicit.

If the repository does not exist, or has zero branches or commits, stop and route to `$github-create-empty-repo`.

## Keep code out of scope

- Do not create, edit, delete, or commit repository files.
- Do not create or delete branches, tags, PRs, Issues, Releases, deployments, or Pages sites.
- Do not merge or close existing PRs or Issues.
- Do not create workflow, CODEOWNERS, Dependabot, policy, or configuration files.
- Do not clone the repository unless the user separately authorizes local code work; prefer APIs for this Skill.
- Do not change the default branch, repository identity, visibility, ownership, or history unless separately authorized.

Repository settings are in scope only when explicitly requested. Code and collaboration activity are not.

## Audit before mutation

1. Verify GitHub authentication; retry outside a restricted network sandbox before declaring credentials invalid.
2. Verify the exact repository and target branch exist and the account has administration permission. Never print tokens.
3. Record the target branch HEAD commit SHA and branch count.
4. Inspect repository and organization rulesets, classic branch protection, merge settings, DCO, Actions permissions, security configuration, and existing bypass actors.
5. Inspect workflow definitions read-only and list successful check contexts seen on the target branch. Distinguish merge checks from scheduled, release, Dependabot, and optional jobs.
6. Check whether a valid CODEOWNERS file exists without creating one.
7. Capture a minimal before-state settings snapshot in a private temporary path, excluding secrets. Keep it only until verification or rollback finishes.

Preserve stricter existing settings except when they conflict with the explicitly selected solo-maintainer baseline. Lowering a repository-level human approval count to zero is intentional in solo mode; report it clearly. Never weaken an organization-enforced rule. Do not delete or broadly replace rulesets to make configuration simpler.

## Apply the standard existing-repository baseline

Apply this baseline only when the user requests standard or recommended hardening and does not override it.

Configure repository behavior:

- Allow squash merge only; disable merge commits, rebase merge, and auto-merge.
- Allow branch updates and delete merged branches automatically.
- Preserve organization-enforced DCO; never disable it.

Protect the exact target branch with no bypass actor:

- block deletion and non-fast-forward updates
- require linear history
- require changes through a pull request
- require zero human approvals by default
- do not require approval from someone other than the last pusher
- do not require code-owner review
- require all review conversations to be resolved
- allow squash as the merge method
- require signed commits only when the user explicitly requests them

Prefer repository rulesets when supported. Merge requirements into the applicable repository-level ruleset without weakening organization rules or duplicating equivalent classic protection.

### Upgrade to team review explicitly

Enable human review requirements only when the user explicitly requests team mode and at least one eligible human reviewer exists besides a typical PR author. In team mode:

- require at least one approval, preserving a higher existing count
- dismiss stale approvals after new pushes
- require approval from someone other than the last pusher
- require code-owner review only when a valid CODEOWNERS file exists

Do not count an AI reviewer, bot, or GitHub Copilot review as the required human approval. AI review may provide feedback or a real required status check, but it must not make solo mode depend on an unavailable human approval.

## Bind only real CI checks

Require only stable merge-gate contexts that have successfully run for the exact target branch or its PRs. Resolve exact context names and owning apps from GitHub, not from filenames or guesses.

- Do not require scheduled, release-only, Dependabot, optional, skipped, or unstable matrix checks.
- Do not invent names such as `ci`, `test`, or `policy`.
- Preserve already-required valid checks.
- Ask the user when several successful checks have ambiguous merge-gate intent.
- If no qualifying check exists, apply the review rules without a status-check requirement and report CI gating as deferred.
- Enable strict up-to-date branch checking only after real required contexts are selected.

## Harden Actions and security compatibly

- Set default workflow token permissions to read-only and prevent workflows from approving PRs.
- Require immutable Action commit SHA pinning when supported.
- Inspect existing `uses:` entries before restricting allowed Actions. Do not block a required third-party Action without explicit approval; allow only the smallest compatible patterns.
- Enable dependency graph, Dependabot alerts and security updates, secret scanning, push protection, and private vulnerability reporting when supported.
- Respect organization-controlled security configurations rather than overriding them.
- If an advanced CodeQL workflow already exists, verify its latest result without editing it.
- Otherwise, enable CodeQL default setup only when the user requested standard security, GitHub detects a supported language, and organization policy permits backend default setup.
- If organization policy requires an advanced workflow, report CodeQL as deferred instead of committing one.
- Report zero code-scanning findings only after an analysis has completed successfully.

## Apply and recover safely

Use scoped GitHub settings APIs. Repository settings are not transactional, so verify each changed area before continuing. If a mutation fails, stop, inspect partial state, and restore only the settings changed in this run from the before-state snapshot when safe. Never delete or recreate the repository as recovery.

## Verify and report

Perform a read-only final audit:

- target branch HEAD SHA and branch count equal their recorded values
- no Git ref, file, commit, PR, Issue, tag, or Release was created or changed by this run
- branch rules contain zero required human approvals in solo mode, or the explicitly requested team review count
- branch rules contain only real required checks and no bypass actor
- existing stricter organization or repository protections remain intact
- Actions restrictions remain compatible with existing workflows
- security products show their actual enabled, inherited, deferred, or unavailable state
- no local code or other repository changed

Remove the temporary snapshot after successful verification. Lead with the hardened repository and branch, list exact protections and required check names, identify deferred items, and explicitly confirm the unchanged HEAD SHA.
