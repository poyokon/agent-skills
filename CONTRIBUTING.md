# Contributing

- Keep PRs focused, explain behavior changes, and add tests. No DCO `Signed-off-by` trailers are required.
- Maintain instructions and UI metadata in `skills/<name>/`. Edit Python code in [src/agent_skills](src/agent_skills). The Gitea skill scripts are relative symlinks to these modules. Keep the [English](README.md) and [Chinese](README.zh-CN.md) entry points in sync.
- Install dev tools (`python -m pip install '.[dev]'`) and run `scripts/check.sh` plus `PYTHONPATH=src python -m unittest discover -s tests -v` before opening a PR (`tests/integration/run.sh` for Gitea API changes).
- Automated checks enforce Ruff formatting and security/footgun lints, UTF-8/LF, stdlib-only runtime code, AST footgun bans, zero runtime inline comments, package layout, link integrity, README parity, and workflow security.
- Releases follow [RELEASING.md](RELEASING.md). Contributions are licensed under the [MIT License](LICENSE).
