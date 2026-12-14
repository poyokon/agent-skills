---
name: public-text
description: Check outgoing public Git commit messages, PR titles and descriptions, GitHub pull_request events, and formal PR review text before publishing. Blocks internal review or AI attribution wording, local paths, private network addresses, and optional local private terms without echoing rejected content.
---

# Public Text Check

Use [scripts/public_text.py](scripts/public_text.py) to validate outgoing public text before committing, opening or updating a pull request, or posting a formal review. The standalone script depends only on the Python 3.9+ standard library and works independently after copying the skill directory (installing the full `agent-skills` Python package requires Python 3.11+).

## Scope and boundaries

- Reads only the explicitly selected commit message, draft file, review file, comments JSON, or GitHub event payload.
- Never walks the repository, reads diffs, or scans source files, skill instructions, rule definitions, or test fixtures.
- Never echoes matched sensitive text or untrusted CLI argument values in error messages; reports only trusted field or flag names, line numbers, and rule categories.
- Allows normal technical descriptions, public URLs, relative repository paths, and human full names while rejecting internal review roles, AI authorship trailers, local filesystem paths, and RFC 1918 private IPv4 addresses.
- Performs checks only. Does not edit files, create commits, push branches, submit reviews, or open PRs.

## Check outgoing text

Run the script directly from the installed skill directory (`<skill-dir>`):

```bash
<skill-dir>/scripts/public_text.py --commit HEAD
<skill-dir>/scripts/public_text.py --commit-file commit-message.txt
<skill-dir>/scripts/public_text.py --commit-hook .git/COMMIT_EDITMSG
<skill-dir>/scripts/public_text.py --title 'fix(ui): align rows' --body-file draft.md
<skill-dir>/scripts/public_text.py --title 'fix(ui): align rows' --body-file draft.md --base <base-sha> --head <head-sha>
<skill-dir>/scripts/public_text.py --review-file review.md --comments-file comments.json
<skill-dir>/scripts/public_text.py --event event.json
```

- Use `--commit` with `HEAD` or a full 40-character SHA to check one recorded commit message in Git history.
- Use `--commit-file` to check a raw UTF-8 commit message file verbatim without stripping comments or scissors sections.
- Use `--commit-hook` inside Git `commit-msg` hooks. It reads repository `commit.cleanup`, `commit.verbose`, and effective `core.commentString`/`core.commentChar` precedence, and uses `GIT_EDITOR=:` so non-editor commits keep comment-prefixed lines and scissors text under `default` and `scissors`. Scissors truncation runs only during edited commits when `commit.cleanup=scissors` or `commit.verbose` is enabled (with a verbose diff section), keeping pasted patches checked conservatively when `commit.verbose` is off. Under `core.commentChar=auto`, both the raw text and candidate comment-stripped views are checked without trusting handwritten scissors lines. Git does not pass one-off commit verbose or cleanup flags to `commit-msg` hooks; configure `commit.verbose` or `commit.cleanup` in Git config, or run `--commit HEAD` after committing.
- Add `--quiet` to suppress the success message on stdout (useful inside Git hooks).
- Supply `--title` and `--body-file` together for PR drafts. The title must follow Conventional Commits with visible description text.
- Supply `--base` and `--head` together as full 40-character SHAs with a PR draft to check every commit in `base..head` on a non-shallow checkout.
- Use `--review-file` and/or `--comments-file` for formal reviews. `--comments-file` expects a JSON array of objects with a string `body` field and checks only each `body`.
- Use `--event` in CI with a GitHub `pull_request` event JSON file. `--event` runs generic public rules only and ignores local user terms.
- Each value-taking flag may only be supplied once.

## Optional local private terms

Local modes (`--commit`, `--commit-file`, `--commit-hook`, `--title`/`--body-file`, `--review-file`, `--comments-file`) optionally load per-user literal terms from `~/.config/git/public-text/terms.txt` (UTF-8, one term per line; blank lines and `#` comments are ignored).

- Keep personal hostnames, workspace aliases, internal handles, and private project terms in that local file only.
- Never commit `terms.txt` to a repository or print its contents in chat, logs, or error output.

## Git commit-msg hook

To enforce public-text checks automatically on every local commit:

- On Git 2.54+, configure the hook in your global Git configuration (`~/.gitconfig`), escaping inner quotes so install paths with spaces remain intact when parsed by Git and passed to the shell:

  ```ini
  [hook "public-text"]
    event = commit-msg
    command = "\"<skill-dir>/scripts/public_text.py\" --quiet --commit-hook"
  ```

  If the Python CLI package is installed on `PATH`, you can also use:

  ```ini
  [hook "public-text"]
    event = commit-msg
    command = public-text --quiet --commit-hook
  ```

- On earlier Git versions, place an executable `commit-msg` script in `.git/hooks/commit-msg` (or your `core.hooksPath` directory):

  ```sh
  #!/usr/bin/env sh
  exec "<skill-dir>/scripts/public_text.py" --quiet --commit-hook "$1"
  ```

If a hook fails, fix the commit message rather than bypassing the check.
