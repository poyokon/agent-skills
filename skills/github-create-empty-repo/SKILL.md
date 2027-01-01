---
name: github-create-empty-repo
description: Create a brand-new empty GitHub repository and apply only backend settings safe before any branch exists, while generating no Git content or local changes. Use when an exact GitHub owner, repository name, and visibility are supplied and the repository must remain at zero branches and commits. Do not use for a repository that already has a branch or commit; use github-harden-existing-repo instead.
---

# Create an Empty GitHub Repository

Create only the repository object and pre-branch GitHub settings. Preserve the zero-content invariant.

## Resolve the exact target

Require the user to provide:

- exact owner or organization login
- exact repository name
- visibility: `public`, `private`, or `internal`

Never infer any value from the working directory, a Git remote, another repository, prior conversation, or naming convention. Ask one concise question for missing required values and make no mutation until all three are explicit.

Treat description, homepage, topics, feature toggles, intended branch name, and protection policy as optional. Leave unspecified metadata empty instead of inventing copy. Apply the standard baseline only when the user explicitly requests standard or recommended settings.

## Keep this phase empty

- Do not create README, license, `.gitignore`, workflow, template, or any file.
- Do not create a branch, commit, tag, PR, Issue, Release, deployment, or Pages site.
- Do not clone, initialize a local Git directory, or modify local files, code, Git configuration, or remotes.
- Do not use `--add-readme`, `--clone`, `--source`, templates, or initialization options.
- Do not claim that CI or code scanning ran when no code exists.

Repository settings and repository content are separate scopes.

## Preflight read-only

1. Verify GitHub authentication; retry outside a restricted network sandbox before declaring credentials invalid.
2. Verify the exact owner exists and the authenticated account may create repositories there. Never print tokens.
3. Query the exact `owner/repository` target.
4. If the repository exists, stop without changing it. If it has a branch or commit, route the request to `$github-harden-existing-repo`.
5. Never delete or recreate an existing repository inside this Skill. Require separate, explicit destructive authorization and resume only after the exact target is absent.

## Create without Git content

Prefer a connected GitHub repository tool when it supports uninitialized repositories. Otherwise use `gh repo create` with only the exact target, visibility, and explicitly supplied metadata. Do not pass source, template, initialization, or clone options.

Query the new repository before applying settings. If later configuration fails, preserve the empty repository, inspect the partial state, and report it. Do not delete and retry automatically.

## Apply the empty-repository baseline

When standard settings are requested and not overridden, configure through GitHub APIs only:

- Enable Issues; disable Projects and Wiki.
- Allow squash merge only; disable merge commits, rebase merge, and auto-merge.
- Allow branch updates and delete merged branches automatically.
- Inherit and verify organization-enforced DCO and security settings instead of overriding them.
- Enable Actions with a read-only default token and prevent workflows from approving PRs.
- Allow GitHub-owned Actions, deny third-party Actions unless explicitly approved, and require immutable SHA pinning when supported.
- Enable dependency graph, Dependabot alerts and security updates, secret scanning, and push protection when supported.

Do not create CodeQL, CI, CODEOWNERS, Dependabot, or policy files. Do not configure a required check that has never run.

If the user explicitly supplies the intended future branch name, apply only these pre-branch rules:

- block deletion
- block non-fast-forward updates
- require linear history
- configure no bypass actor

Do not assume `main` or `master`. Do not require PRs, approvals, code owners, signed commits, or status checks before the first branch exists. Never add an administrator bypass to solve bootstrap restrictions.

## Verify and report

Confirm through read-only APIs:

- URL, visibility, and requested metadata are correct
- repository size, branches, commits, PRs, Issues, tags, and Releases are zero
- commit API reports that the Git repository is empty
- settings match the requested baseline
- any future-branch ruleset targets the explicit branch and has no bypass actor
- no local path or other repository changed

Treat any branch or commit as failure. Do not repair destructively. Lead with the repository link and explicitly confirm that no Git content or local change was created. When the initial branch later exists, route hardening to `$github-harden-existing-repo`.
