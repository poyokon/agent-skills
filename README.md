# poyokon · Agent Skills

[![Test](https://github.com/poyokon/agent-skills/actions/workflows/test.yml/badge.svg)](https://github.com/poyokon/agent-skills/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

The poyokon plugin bundles 15 engineering skills for Codex, Claude Code, and Antigravity. Six skills share their scripts with the Python CLI. The installer and scripts use only the Python standard library.

[简体中文](README.zh-CN.md)

## Skills

| Skill | Purpose | Script in the skill | Python CLI source |
| --- | --- | --- | --- |
| [design-principles](skills/design-principles/SKILL.md) | Decide module ownership, dependencies, retry safety, and compatibility tradeoffs | Instructions and template | — |
| [project-goals](skills/project-goals/SKILL.md) | Prioritize user outcomes and define subsystem success and stopping conditions | Instructions and template | — |
| [empirical-research](skills/empirical-research/SKILL.md) | Use controls and contrary evidence to evaluate proposals and measurements | Instructions and reference | — |
| [organize-workspace](skills/organize-workspace/SKILL.md) | Organize development and operations projects, place task records and guides, and verify moves | Instructions only | — |
| [credentials](skills/credentials/SKILL.md) | Discover authorized collections by project or purpose, search public labels, and import approved logins with duplicate checks and readback through the credentials MCP | Instructions only | — |
| [development-workflow](skills/development-workflow/SKILL.md) | Scope changes, trace state transitions, and verify regressions | Instructions | — |
| [code-review](skills/code-review/SKILL.md) | Review changes and recheck findings against evidence | Instructions | — |
| [github-app-review](skills/github-app-review/SKILL.md) | Inspect GitHub PRs and submit verified reviews with a personal GitHub App | [scripts/gh_app_review.py](skills/github-app-review/scripts/gh_app_review.py) | [gh_app_review.py](src/agent_skills/gh_app_review.py) |
| [github-create-empty-repo](skills/github-create-empty-repo/SKILL.md) | Create an empty GitHub repository without branches or commits | Instructions | — |
| [github-harden-existing-repo](skills/github-harden-existing-repo/SKILL.md) | Configure rules, CI gates, and permissions for an existing GitHub branch | Instructions | — |
| [gitea-review](skills/gitea-review/SKILL.md) | Review or re-review a PR. Submit and verify by default unless the user requests a read-only or internal review. | [scripts/review.py](skills/gitea-review/scripts/review.py) | [review.py](src/agent_skills/review.py) |
| [gitea-merge](skills/gitea-merge/SKILL.md) | Check gates and merge an ordinary PR | [scripts/merge.py](skills/gitea-merge/scripts/merge.py) | [merge.py](src/agent_skills/merge.py) |
| [gitea-release](skills/gitea-release/SKILL.md) | Merge a Release Please PR and verify the release | [scripts/release.py](skills/gitea-release/scripts/release.py) | [release.py](src/agent_skills/release.py) |
| [public-text](skills/public-text/SKILL.md) | Check outgoing commit messages, PR drafts, events, and reviews for internal attribution, local paths, private IPs, and optional local terms | [scripts/public_text.py](skills/public-text/scripts/public_text.py) | [public_text.py](src/agent_skills/public_text.py) |
| [frontend-design](skills/frontend-design/SKILL.md) | Initialize, compile, and validate cross-model `.design/` contracts, anti-rework gates (Gate 1/2/3), and seed anti-patterns across Web, mobile, desktop, and host plugins | [scripts/frontend_design.py](skills/frontend-design/scripts/frontend_design.py) | [frontend_design.py](src/agent_skills/frontend_design.py) |

Use the engineering skills independently. Choose `project-goals` for unclear outcomes, `design-principles` for design tradeoffs, or `empirical-research` when an assumption needs testing. Routine edits can follow the existing project workflow.

## Install, sync, and uninstall

Use Python 3.11+ with a complete checkout and symlinks enabled, or use `poyokon-install` from the Python package below. Try a disposable home first.

| Target | Destination under `--home` | Example |
| --- | --- | --- |
| [Codex](.codex-plugin/plugin.json) · `codex` | `.codex/plugins/poyokon/` | `poyokon:code-review` |
| [Claude Code](.claude-plugin/plugin.json) · `claude` | `.claude/plugins/poyokon/` | `poyokon:code-review` |
| `antigravity` | `.gemini/config/skills/poyokon-<name>/` | `poyokon-code-review` |

```bash
demo_home="$(mktemp -d)"
python3 src/agent_skills/install.py --home "$demo_home" --target all --dry-run
python3 src/agent_skills/install.py --home "$demo_home" --target all
python3 "$demo_home/.codex/plugins/poyokon/skills/github-app-review/scripts/gh_app_review.py" --help
python3 src/agent_skills/install.py --home "$demo_home" --target all --clean-legacy --dry-run
python3 src/agent_skills/install.py --home "$demo_home" --target all --uninstall
```

Omitting `--home` uses your home directory. The default `--target` is `all`. Run the installer again to sync selected copies, replacing local edits inside them. `--uninstall` removes only copies with a matching ownership marker. Unmanaged destinations and redirected paths block the operation. Preview changes with `--dry-run`.

The installer resolves script links so each copy works independently of the checkout. Codex and Claude Code each get one plugin with original skill names. Load the generated directory through the client's local plugin flow. The installer leaves registration and enablement settings alone. Antigravity gets mapped names, invocation prompts, and cross-references. In skill instructions, `<skill-dir>` means the installed directory of one skill.

For migration, switch all clients first. Inspect `--clean-legacy --dry-run` before removing `--dry-run`. Cleanup checks the shared `.agents/skills/` for the 15 bare names and the aliases `github-create-empty-repository` and `github-harden-existing-repository`. It preserves unrecognized or locally edited files, extra private files, and linked directories. Cleanup is independent of target selection. Uninstall cannot restore removed legacy copies.

## Install the Python CLI

The package contains the plugin resources and the seven commands listed below. Run `poyokon-install` after package installation to create your selected copies.

```bash
uv tool install .
# or: pipx install .
# or: python -m pip install .
```

Or run any module directly without installing:

```bash
src/agent_skills/install.py --help
src/agent_skills/gh_app_review.py --help
src/agent_skills/review.py --help
src/agent_skills/merge.py --repo /path/to/checkout --pr 123 --dry-run
src/agent_skills/release.py --repo /path/to/checkout --release-pr 124 --dry-run
src/agent_skills/public_text.py --help
src/agent_skills/frontend_design.py --help
```

## CLI tools

- `poyokon-install` ([install.py](src/agent_skills/install.py)) previews, syncs, or removes the selected client copies.
- `github-app-review` ([gh_app_review.py](src/agent_skills/gh_app_review.py)) inspects PRs, lists reviews, and submits and verifies GitHub App reviews. Authentication requires macOS Keychain and OpenSSL. Offline signing tests require OpenSSL.
- `gitea-review` (`src/agent_skills/review.py`) classifies PRs via the API, caches bounded diffs, checks outgoing review text for private details before authentication, verifies the head, and reads back each submitted review. Reviews require multiple lines and at most 4,000 characters.
- `gitea-merge` (`src/agent_skills/merge.py`) checks the merge gates, chooses a strategy and validates squash titles. It cleans up the merged feature branch by default. Use `--keep-branch` to preserve it.
- `gitea-release` (`src/agent_skills/release.py`): Release Please PR validation, merge, and workflow/tag/Gitea Release verification.
- `public-text` (`src/agent_skills/public_text.py`) checks outgoing commit messages, commit-msg hook files, PR drafts, GitHub `pull_request` events, and formal review text without echoing rejected content.
- `frontend-design` (`src/agent_skills/frontend_design.py`) initializes `.design/{design.lock.json,tokens.json,DESIGN_CONTRACT.md}` baselines, deterministically compiles compact contracts (≤ 120 lines) with component-sliced Top-5 anti-patterns, and validates contract integrity.

## Requirements for Gitea skills and commands

- Use Git and Python 3.11+ with [Gitea CLI (`gt` 2.0+)](https://gitea.com/gitea/cli). The scripts fall back to [Tea](https://gitea.com/gitea/tea) when `gt` is unavailable or has no matching login for the instance. Once a login matches, a network or permission failure stops the operation without switching tools.
- Credentials stay in `gt`'s OS keyring / local store (or Tea's local store); never commit tokens, passwords, or private keys.

## Check outgoing text

[The text checker](src/agent_skills/public_text.py) (also exposed via the `public-text` skill, CLI command, and compatibility wrapper [scripts/check_pr_text.py](scripts/check_pr_text.py)) reads only the messages selected for publication. It never walks the repository or scans diffs, skill instructions, rule definitions or test fixtures. A file explicitly supplied as a draft is checked in full, regardless of its path. For inline comments, only the `body` of each JSON array entry is checked.

```bash
src/agent_skills/public_text.py --commit HEAD
src/agent_skills/public_text.py --commit-file commit-message.txt
src/agent_skills/public_text.py --commit-hook .git/COMMIT_EDITMSG
src/agent_skills/public_text.py --title 'fix: align rows' --body-file draft.md
src/agent_skills/public_text.py --review-file review.md --comments-file comments.json
```

To include all new commit messages in a PR draft check, supply both `--base` and `--head` as full commit IDs. A GitHub `pull_request` event supplied with `--event` selects the current title, description and that same commit range. Repository hygiene and secret scans run separately.

## Development

Make sure `shellcheck` is on your `PATH` before running the checks.

```bash
python -m pip install '.[dev]'
go install mvdan.cc/sh/v3/cmd/shfmt@v3.13.1
scripts/check.sh
PYTHONPATH=src python -m unittest discover -s tests -v
```

Run the isolated Docker Gitea integration test (temporary local instance only):

```bash
tests/integration/run.sh
```

## Contributing and support

See [CONTRIBUTING.md](CONTRIBUTING.md), [RELEASING.md](RELEASING.md), [SUPPORT.md](SUPPORT.md), and [SECURITY.md](SECURITY.md). Licensed under the [MIT License](LICENSE).
