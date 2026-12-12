# Support

## Usage questions

Open a Question issue and include:

- the skill or command (`organize-workspace`, `gitea-review`, `gitea-merge`, or `gitea-release`), operating system, and installation method
- the agent and version for skill issues, plus Python, Gitea, and `gt` or `tea` versions for Gitea issues
- a minimal example, sanitized output, and expected behavior

If a standalone Gitea skill cannot import `agent_skills`, check that its `scripts/agent_skills/` contains both `__init__.py` and `_gitea.py`. Follow the [installation instructions](README.md#install-one-skill) to copy the complete skill with links resolved.

Remove tokens, passwords, cookies, private repository content, internal domains, and personal information before posting.

## Bugs and feature requests

Use the Bug Report or Feature Request form and reproduce Gitea issues against a temporary Gitea instance rather than a production repository.

## Security issues

Do not request security help through a public issue. Follow [SECURITY.md](SECURITY.md) and use GitHub's private vulnerability reporting instead.

Direct questions about Gitea, `gt`, or `tea` itself to the relevant upstream project.
