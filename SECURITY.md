# Security Policy

## Supported versions

Only the latest published release and the protected `main` branch receive security fixes. Older releases do not receive backports; upgrade to the latest release before reporting an issue.

## Reporting a vulnerability

Do not open a public issue for suspected vulnerabilities, leaked credentials, or privacy-sensitive findings. Use GitHub's private vulnerability reporting:

https://github.com/poyokon/agent-skills/security/advisories/new

Include the affected skill or CLI tool, impact, reproduction steps, and any suggested mitigation. Remove real credentials, private URLs, repository content, and sensitive data before reporting. Please do not disclose publicly until a fix or mitigation is available.

## Security model

- Runtime CLI modules rely exclusively on the Python standard library with zero third-party runtime dependencies.
- Keep Gitea credentials in the `gt` keyring or credential store, or in the local `tea` configuration. Keep secrets out of repositories, logs, and caches.
- Review, merge, and release operations validate immutable head commit SHAs before mutating remote state.
- Integration tests run exclusively against temporary local Gitea fixtures.
