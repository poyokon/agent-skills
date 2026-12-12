# Releasing Agent Skills

Releases publish exclusively from protected `main` via `.github/workflows/release-please.yml` (`prepare` -> `publish` -> `release-pr`). Never bump versions manually, overwrite a published release, or move a published tag. Use Conventional Commits (`fix:`, `feat:`, or `!` / `BREAKING CHANGE`).

## Optional Release GitHub App

To trigger `pull_request` checks automatically on Release Please PRs without a personal PAT:

1. Create and install a GitHub App with `Contents: Read and write`, `Pull requests: Read and write`, and `Metadata: Read-only`.
2. Set Actions variable `RELEASE_APP_CLIENT_ID` and secret `RELEASE_APP_PRIVATE_KEY` (delete any local `.pem`).
3. Disable "Allow GitHub Actions to create and approve pull requests" once active.
