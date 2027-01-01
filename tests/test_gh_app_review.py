"""Offline stdlib tests. Only the crypto tests launch real OpenSSL."""

from __future__ import annotations

import base64
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_skills import gh_app_review as review
from agent_skills import public_text

PEM_LABEL = "PRIVATE KEY"
PEM = (
    f"-----BEGIN {PEM_LABEL}-----\n"
    f"{base64.b64encode(b'SYNTHETIC').decode('ascii')}\n"
    f"-----END {PEM_LABEL}-----\n"
).encode("ascii")
ENCODED = base64.b64encode(PEM)
JWT = "fake.header.signature"
TOKEN = "ghs_" + "syntheticInstallationToken"
SECRET_TEXT = " / ".join((PEM.decode(), ENCODED.decode(), JWT, TOKEN))
HEAD = "1234567" + "a" * 33
REF = "example/widget#42"
PULL = "/repos/example/widget/pulls/42"
INSTALL = "/repos/example/widget/installation"
MINT = "/app/installations/3/access_tokens"
REVIEWS = PULL + "/reviews"
REVIEWS_PAGE = REVIEWS + "?per_page=100&page=1"
COMMITS_PAGE = PULL + "/commits?per_page=100&page=1"
APP = {
    "slug": "test-app",
    "name": "Test App",
    "html_url": "https://github.com/apps/test-app",
}
CHECKS = f"/repos/example/widget/commits/{HEAD}/check-runs?filter=latest"


def token_response(permissions):
    return {
        "token": TOKEN,
        "repositories": [{"full_name": "example/widget"}],
        "repository_selection": "selected",
        "permissions": {"metadata": "read", **permissions},
    }


def cli(argv):
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = review.main(argv)
    output, error = stdout.getvalue(), stderr.getvalue()
    return code, json.loads(output or error), output, error


def openssl(*args, data=None):
    return subprocess.run(
        ["openssl", *args], input=data, capture_output=True, check=True, timeout=30
    ).stdout


class InputTests(unittest.TestCase):
    def test_ref_forms(self):
        for ref in (
            REF,
            "https://github.com/example/widget/pull/42",
            "https://github.com/example/widget/pull/42/files?diff=split#diff-123",
            "https://github.com/example/widget/pull/42/commits/",
            "https://github.com/example/widget/pull/42/checks?check=1",
            "https://github.com/example/widget/pull/42#discussion",
        ):
            with self.subTest(ref=ref):
                self.assertEqual(
                    review.parse_pr_ref(ref), review.PullRef("example", "widget", 42)
                )

    def test_invalid_refs(self):
        for ref in (
            "owner/repo",
            "example/widget#0",
            "example/..#42",
            "example/widget#-1",
            "./widget#42",
            "https://github.com/../widget/pull/42",
            "https://example.com/example/widget/pull/42",
            "http://github.com/example/widget/pull/42",
            "https://github.com@other.example/example/widget/pull/42",
            "https://github.com/example/widget/pull/42/files/extra",
            "https://github.com/example/%2F/pull/42",
            "example/widget#42\n",
        ):
            with self.subTest(ref=ref), self.assertRaises(review.UsageError):
                review.parse_pr_ref(ref)

    def test_owner_with_underscore(self):
        for ref in (
            "example_team/widget#42",
            "https://github.com/example_team/widget/pull/42",
        ):
            with self.subTest(ref=ref):
                self.assertEqual(
                    review.parse_pr_ref(ref),
                    review.PullRef("example_team", "widget", 42),
                )

    def test_profile(self):
        self.assertEqual(review.service_for("default"), "github-app-review")
        self.assertEqual(
            review.service_for("review-1.xyz_test"),
            "github-app-review:review-1.xyz_test",
        )
        for profile in ("", "invalid profile", "../other", "one\ntwo", "x:default"):
            with self.subTest(profile=profile), self.assertRaises(review.UsageError):
                review.service_for(profile)

    def test_keychain_decoding(self):
        for value in (
            ENCODED,
            b"0x" + ENCODED.hex().encode(),
            PEM.hex().encode(),
            b"0x" + PEM.hex().encode().upper() + b' "printable preview"',
        ):
            self.assertEqual(review.decode_keychain_pem(value + b"\n"), PEM)
        for invalid in (
            b"junk",
            b"0xFF",
            base64.b64encode(b"not a key"),
            base64.b64encode(PEM.replace(b"END", b"BAD")),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(review.ReviewError):
                review.decode_keychain_pem(invalid)

    def test_client_id_is_bounded_and_cannot_start_with_dash(self):
        for valid in ("1", "Iv1.synthetic", "A" + "0" * 63):
            with self.subTest(valid=valid):
                self.assertIsNotNone(review.CLIENT_ID.fullmatch(valid))
        for invalid in ("-a", ".app", "_app", "A" * 65, "é", "A\nB"):
            with (
                self.subTest(invalid=invalid),
                patch.object(review, "keychain_write") as write,
            ):
                code, data, _, _ = cli(
                    ["setup", f"--client-id={invalid}", "--pem-file", "unused"]
                )
                self.assertEqual(code, 2)
                self.assertIn("Client ID", data["error"])
                write.assert_not_called()
                with (
                    patch.object(
                        review, "keychain_read", return_value=invalid.encode()
                    ),
                    self.assertRaisesRegex(review.ReviewError, "client-id"),
                ):
                    review.credentials("github-app-review", review.Secrets())

    def test_pem_trailing_blank_lines_and_short_base64_line_are_handled(self):
        pem = PEM.replace(b"-----END", b"abcd\n-----END")
        padded = pem + b"\r\n\n"
        self.assertEqual(review.validate_pem(padded), pem)
        self.assertEqual(review.decode_keychain_pem(base64.b64encode(padded)), pem)
        secrets = review.Secrets()
        secrets.add_pem(padded)
        self.assertEqual(secrets.redact(padded.decode()), "[redacted]")
        self.assertEqual(secrets.redact("U1lOVEhFVElD"), "[redacted]")
        self.assertEqual(secrets.redact("abcd1234"), "abcd1234")
        self.assertEqual(
            secrets.redact("-----END PRIVATE KEY-----"), "-----END PRIVATE KEY-----"
        )

    def test_invalid_argument_error_does_not_echo_secret(self):
        code, data, stdout, stderr = cli(["submit", REF, "--token", TOKEN])
        self.assertEqual(code, 2)
        self.assertFalse(data["ok"])
        self.assertEqual(stdout, "")
        self.assertNotIn(TOKEN, stderr)

    def test_keychain_write_uses_only_stdin(self):
        with patch.object(
            review.subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], 0, stdout=b"", stderr=PEM),
        ) as run:
            review.keychain_write(
                "github-app-review:example", "private-key-b64", ENCODED.decode()
            )
        args, options = run.call_args
        self.assertEqual(args, (["/usr/bin/security", "-i"],))
        self.assertTrue(options["capture_output"])
        self.assertEqual(
            options["input"],
            b"add-generic-password -U -s github-app-review:example -a private-key-b64 -w "
            + ENCODED
            + b"\n",
        )

    def test_comment_schema(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "comments.json"
            valid = {"path": "src/项目/main file.py", "line": 9, "body": "Finding"}
            multiline = dict(valid, side="RIGHT", start_line=4, start_side="RIGHT")
            path.write_text(json.dumps([valid, multiline, dict(valid, side="LEFT")]))
            self.assertEqual(review.load_comments(path)[:2], [valid, multiline])
            for invalid in (
                {},
                [None],
                [{}],
                [dict(valid, path=" ")],
                [dict(valid, line=True)],
                [dict(valid, line=0)],
                [dict(valid, body=" ")],
                [dict(valid, side="both")],
                [dict(valid, start_line=12)],
                [dict(valid, start_line=9)],
                [dict(valid, start_side="RIGHT")],
                [dict(valid, start_side="bad", start_line=3)],
                [dict(valid, extra=1)],
            ):
                with (
                    self.subTest(invalid=invalid),
                    self.assertRaises(review.UsageError),
                ):
                    path.write_text(json.dumps(invalid))
                    review.load_comments(path)

    def test_comment_path_is_a_clean_repository_relative_path(self):
        with tempfile.TemporaryDirectory() as d:
            comments = Path(d) / "comments.json"
            for path in (
                "main.py ",
                " main.py",
                "/main.py",
                "src\\file.py",
                "src//file.py",
                "src/",
                "./main.py",
                "src/../file.py",
                "src/./file.py",
                "src/f\x00ile.py",
                "src/f\nile.py",
                "src/f\x7file.py",
                "src/f\x85ile.py",
            ):
                with self.subTest(path=path), self.assertRaises(review.UsageError):
                    comments.write_text(
                        json.dumps([{"path": path, "line": 1, "body": "Finding"}])
                    )
                    review.load_comments(comments)


class CryptoTests(unittest.TestCase):
    def test_jwt_openssl_verification_and_zero_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            pem = openssl("genrsa", "2048")
            public_path = root / "public.pem"
            public_path.write_bytes(openssl("pkey", "-pubout", data=pem))
            file_paths = []
            original_run = review.run_tool
            original_wipe = review.wipe_file

            def run_tool(args, data, operation):
                key = Path(args[args.index("-sign") + 1])
                self.assertEqual(stat.S_IMODE(key.parent.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
                self.assertEqual(key.read_bytes(), pem)
                file_paths.append(key)
                return original_run(args, data, operation)

            def wipe(handle):
                original_wipe(handle)
                self.assertEqual(file_paths[-1].read_bytes(), bytes(len(pem)))

            with (
                patch.object(review, "run_tool", side_effect=run_tool),
                patch.object(review, "wipe_file", side_effect=wipe) as wiped,
            ):
                token = review.make_jwt("Iv1.synthetic", pem, now=1234567890)
            wiped.assert_called_once()
            self.assertFalse(file_paths[0].parent.exists())

            def decode(part):
                return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))

            header, payload, signature = token.split(".")
            self.assertNotIn("=", token)
            self.assertEqual(json.loads(decode(header)), {"alg": "RS256", "typ": "JWT"})
            self.assertEqual(
                json.loads(decode(payload)),
                {"iat": 1234567830, "exp": 1234568430, "iss": "Iv1.synthetic"},
            )
            sig_path = root / "signature"
            sig_path.write_bytes(decode(signature))
            result = openssl(
                "dgst",
                "-sha256",
                "-verify",
                str(public_path),
                "-signature",
                str(sig_path),
                data=f"{header}.{payload}".encode(),
            )
            self.assertIn(b"Verified OK", result)

    def test_non_rsa_is_rejected_and_key_is_cleaned_on_failure(self):
        pem = openssl(
            "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256"
        )
        paths = []
        original = review.run_tool

        def record(args, data, operation):
            paths.append(Path(args[args.index("-sign") + 1]))
            return original(args, data, operation)

        with (
            patch.object(review, "run_tool", side_effect=record),
            self.assertRaises(review.ReviewError),
        ):
            review.sign_rs256(pem, b"test")
        self.assertFalse(paths[0].parent.exists())


class HTTPTests(unittest.TestCase):
    def test_pages_stop_at_configured_limit(self):
        client = review.GitHubAPI(review.DEFAULT_API)
        with patch.object(
            client, "request", return_value=[{"id": 1}] * review.PAGE_SIZE
        ) as request:
            result = client.pages(REVIEWS, TOKEN, max_pages=2)
        self.assertTrue(result.truncated)
        self.assertEqual(len(result.entries), 2 * review.PAGE_SIZE)
        self.assertEqual(request.call_count, 2)

    def test_transport_sends_expected_auth_and_does_not_follow_redirect(self):
        client = review.GitHubAPI("https://enterprise.example/api/v3")
        self.assertTrue(
            any(isinstance(h, review.NoRedirect) for h in client.opener.handlers)
        )
        with patch.object(
            client.opener, "open", return_value=io.BytesIO(b'{"valid":true}')
        ) as op:
            self.assertEqual(
                client.request("POST", MINT, JWT, {"repositories": ["widget"]}),
                {"valid": True},
            )
        request = op.call_args.args[0]
        self.assertEqual(request.full_url, "https://enterprise.example/api/v3" + MINT)
        self.assertEqual(request.get_header("Authorization"), "Bearer " + JWT)
        self.assertEqual(json.loads(request.data), {"repositories": ["widget"]})
        for url in (
            "http://enterprise.example",
            "https://user@enterprise.example",
            "https://x/api/v3?x=1",
        ):
            with self.subTest(url=url), self.assertRaises(review.UsageError):
                review.GitHubAPI(url)

    def test_http_error_does_not_return_body_headers_or_reason(self):
        client = review.GitHubAPI(review.DEFAULT_API)
        raw = io.BytesIO(SECRET_TEXT.encode())
        error = HTTPError(
            review.DEFAULT_API, 403, SECRET_TEXT, {"Authorization": SECRET_TEXT}, raw
        )
        with (
            patch.object(client.opener, "open", side_effect=error),
            self.assertRaises(review.APIError) as exc,
        ):
            client.request("GET", "/app", JWT)
        self.assertTrue(raw.closed)
        self.assertEqual(str(exc.exception), "GitHub API returned HTTP 403.")


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.granted = {"pull_requests": "write", "checks": "write", "contents": "read"}
        self.pr = {
            "number": 42,
            "title": "Test PR",
            "state": "open",
            "draft": False,
            "commits": 1,
            "user": {"login": "contributor"},
            "base": {"ref": "main"},
            "head": {"ref": "feature", "sha": HEAD},
            "html_url": "https://github.com/example/widget/pull/42",
        }
        self.saved = {
            "id": 7,
            "state": "APPROVED",
            "user": {"login": "test-app[bot]"},
            "commit_id": HEAD,
            "html_url": self.pr["html_url"] + "#pullrequestreview-7",
            "body": "Verified.",
            "submitted_at": "2026-01-01T00:00:00Z",
        }
        self.calls = []
        self.responses = {
            ("GET", INSTALL): {"id": 3, "permissions": self.granted},
            ("POST", MINT): lambda payload: token_response(payload["permissions"]),
            ("GET", "/app"): APP,
            ("GET", PULL): self.pr,
            ("GET", COMMITS_PAGE): [{"sha": HEAD}],
            ("GET", REVIEWS_PAGE): [self.saved, {"state": "PENDING"}],
            ("POST", REVIEWS): {"id": 7},
            ("GET", REVIEWS + "/7"): self.saved,
        }
        self.addCleanup(patch.stopall)
        patch.object(public_text, "_local_terms", return_value=()).start()
        patch.object(review, "keychain_read", side_effect=self.keychain_read).start()
        patch.object(review, "make_jwt", return_value=JWT).start()
        patch.object(
            review.GitHubAPI, "request", autospec=True, side_effect=self.request
        ).start()

    def keychain_read(self, service, account):
        return b"Iv1.synthetic\n" if account == "client-id" else ENCODED + b"\n"

    def request(self, api, method, path, token, payload=None):
        self.calls.append((method, path, token, payload))
        data = self.responses[(method, path)]
        if isinstance(data, BaseException):
            raise data
        return data(payload) if callable(data) else data

    def submit(self, sha=HEAD, *extra, event="APPROVE", body="Looks good"):
        args = ["submit", REF, "--event", event, "--head-sha", sha]
        if body is not None:
            args.extend(["--body", body])
        return cli([*args, *extra])

    def test_status_and_checks(self):
        self.responses[("GET", CHECKS + "&per_page=100&page=1")] = {
            "total_count": 2,
            "check_runs": [
                {"status": "completed", "conclusion": "success"},
                {"status": "queued"},
            ],
        }
        code, data, _, _ = cli(["status", REF])
        self.assertEqual(code, 0)
        self.assertEqual(data["app"], {"slug": APP["slug"], "name": APP["name"]})
        self.assertEqual(data["installation_id"], 3)
        self.assertEqual(data["installation_permissions"], self.granted)
        self.assertEqual(data["pr"]["head_sha"], HEAD)
        self.assertEqual(data["pr"]["author"], "contributor")
        self.assertEqual(data["existing_reviews_count"], 1)
        self.assertEqual(
            data["checks_summary"],
            {
                "total_count": 2,
                "reported_total_count": 2,
                "truncated": False,
                "statuses": {"completed": 1, "queued": 1},
                "conclusions": {"success": 1},
            },
        )
        self.assertEqual(
            self.calls[:2],
            [
                ("GET", INSTALL, JWT, None),
                (
                    "POST",
                    MINT,
                    JWT,
                    {
                        "repositories": ["widget"],
                        "permissions": {
                            "pull_requests": "read",
                            "checks": "read",
                        },
                    },
                ),
            ],
        )

    def test_status_accepts_null_pr_author(self):
        self.granted.pop("checks")
        self.pr["user"] = None
        code, data, _, _ = cli(["status", REF])
        self.assertEqual(code, 0)
        self.assertIsNone(data["pr"]["author"])

    def test_checks_summary_flags_larger_reported_total(self):
        self.responses[("GET", CHECKS + "&per_page=100&page=1")] = {
            "total_count": 10,
            "check_runs": [{"status": "queued"}],
        }
        code, data, _, _ = cli(["status", REF])
        self.assertEqual(code, 0)
        self.assertEqual(
            data["checks_summary"],
            {
                "total_count": 1,
                "reported_total_count": 10,
                "truncated": True,
                "statuses": {"queued": 1},
                "conclusions": {},
            },
        )

    def test_checks_summary_flags_pagination_limit(self):
        for page in range(1, review.MAX_PAGES + 1):
            self.responses[("GET", CHECKS + f"&per_page=100&page={page}")] = {
                "check_runs": [{"status": "queued"}] * review.PAGE_SIZE,
            }
        code, data, _, _ = cli(["status", REF])
        self.assertEqual(code, 0)
        self.assertTrue(data["checks_summary"]["truncated"])
        self.assertEqual(
            data["checks_summary"]["total_count"], review.MAX_PAGES * review.PAGE_SIZE
        )
        self.assertIsNone(data["checks_summary"]["reported_total_count"])
        self.assertEqual(
            sum(path.startswith(CHECKS) for _, path, _, _ in self.calls),
            review.MAX_PAGES,
        )

    def test_enterprise_requires_shorthand_before_reading_credentials(self):
        base = ["--api-base", "https://enterprise.example/api/v3"]
        with patch.object(review, "credentials") as credentials:
            code, data, _, _ = cli(
                ["list", "https://github.com/example/widget/pull/42", *base]
            )
        self.assertEqual(code, 2)
        self.assertIn("owner/repo#123", data["error"])
        credentials.assert_not_called()
        self.assertEqual(self.calls, [])
        code, _, _, _ = cli(["list", REF, *base])
        self.assertEqual(code, 0)
        self.assertEqual(self.calls[0][:2], ("GET", INSTALL))

    def test_list_paginated_without_checks_permission(self):
        self.granted.pop("checks")
        self.responses[("GET", REVIEWS_PAGE)] = [
            dict(self.saved, id=i) for i in range(1, 101)
        ]
        second_page = REVIEWS + "?per_page=100&page=2"
        self.responses[("GET", second_page)] = [
            dict(self.saved, id=101, body=SECRET_TEXT)
        ]
        code, data, stdout, stderr = cli(["list", REF])
        self.assertEqual(code, 0)
        self.assertEqual(data["reviews"][-1]["id"], 101)
        self.assertEqual(len(data["reviews"]), 101)
        self.assertEqual(
            self.calls[1][-1],
            {
                "repositories": ["widget"],
                "permissions": {"pull_requests": "read"},
            },
        )
        self.assertEqual(self.calls[-1][:2], ("GET", second_page))
        for secret in (JWT, TOKEN, ENCODED.decode(), "U1lOVEhFVElD"):
            self.assertNotIn(secret, stdout + stderr)

    def test_missing_installation(self):
        self.responses[("GET", INSTALL)] = review.APIError(404)
        code, data, _, _ = cli(["list", REF])
        self.assertEqual(code, 1)
        self.assertIn("Install this GitHub App on example/widget", data["error"])
        self.assertEqual(len(self.calls), 1)

    def test_token_with_broader_returned_scope_is_not_used(self):
        for fields in (
            {"repositories": [{"full_name": "example/other"}]},
            {
                "repositories": [
                    {"full_name": "example/widget"},
                    {"full_name": "example/other"},
                ]
            },
            {"permissions": {"pull_requests": "write"}},
            {"permissions": {"pull_requests": "read", "contents": "read"}},
            {"repository_selection": "all"},
        ):
            with self.subTest(fields=fields):
                self.calls.clear()
                self.responses[("POST", MINT)] = {
                    **token_response({"pull_requests": "read"}),
                    **fields,
                }
                code, data, _, stderr = cli(["list", REF])
                self.assertEqual(code, 1)
                self.assertIn("scope", data["error"])
                self.assertNotIn(TOKEN, stderr)
                self.assertEqual(len(self.calls), 2)

    def test_token_repository_name_matches_regardless_of_case(self):
        for full_name in ("Example/widget", "Example/Widget"):
            with self.subTest(full_name=full_name):
                result = token_response({"pull_requests": "read"})
                result["repositories"] = [{"full_name": full_name}]
                self.responses[("POST", MINT)] = result
                code, data, _, _ = cli(["list", REF])
                self.assertEqual(code, 0)
                self.assertEqual(data["reviews"][0]["id"], self.saved["id"])
                self.assertEqual(self.calls[-1][:3], ("GET", REVIEWS_PAGE, TOKEN))

    def test_token_repository_full_name_must_be_a_string(self):
        for full_name in (None, 42, ["example/widget"], {"name": "example/widget"}):
            with self.subTest(full_name=full_name):
                self.calls.clear()
                result = token_response({"pull_requests": "read"})
                result["repositories"] = [{"full_name": full_name}]
                self.responses[("POST", MINT)] = result
                code, data, _, stderr = cli(["list", REF])
                self.assertEqual(code, 1)
                self.assertIn("repository scope", data["error"])
                self.assertNotIn(TOKEN, stderr)
                self.assertEqual(
                    [call[:2] for call in self.calls],
                    [("GET", INSTALL), ("POST", MINT)],
                )

    def test_token_scope_fields_are_required(self):
        for missing in ("repositories", "permissions"):
            for omit in (True, False):
                with self.subTest(missing=missing, omit=omit):
                    self.calls.clear()
                    result = token_response({"pull_requests": "read"})
                    if omit:
                        result.pop(missing)
                    else:
                        result[missing] = None
                    self.responses[("POST", MINT)] = result
                    code, data, _, stderr = cli(["list", REF])
                    self.assertEqual(code, 1)
                    self.assertIn("scope", data["error"])
                    self.assertNotIn(TOKEN, stderr)
                    self.assertEqual(len(self.calls), 2)

    def test_missing_write_permission(self):
        self.granted["pull_requests"] = "read"
        for extra in ((), ("--dry-run",)):
            with self.subTest(extra=extra):
                self.calls.clear()
                code, data, _, _ = self.submit(HEAD, *extra)
                self.assertEqual(code, 1)
                self.assertIn("pull_requests: write", data["error"])
                self.assertEqual([call[:2] for call in self.calls], [("GET", INSTALL)])

    def test_head_mismatch_and_closed_fail_before_review_post(self):
        code, data, _, _ = self.submit("f" * 40)
        self.assertEqual(code, 1)
        self.assertIn("does not match", data["error"])
        self.pr["state"] = "closed"
        code, data, _, _ = self.submit()
        self.assertEqual(code, 1)
        self.assertIn("not open", data["error"])
        self.assertTrue(all(path != REVIEWS for _, path, _, _ in self.calls))

    def test_prefix_must_be_unique_and_commit_list_complete(self):
        other_commit = HEAD[:7] + "b" * 33
        self.responses[("GET", COMMITS_PAGE)].append({"sha": other_commit})
        for count in (2, 3, 251):
            with self.subTest(count=count):
                self.pr["commits"] = count
                code, data, _, _ = self.submit(HEAD[:7])
                self.assertEqual(code, 1)
                self.assertIn("uniqueness", data["error"])
        self.assertTrue(all(path != REVIEWS for _, path, _, _ in self.calls))

    def test_prefix_dry_run(self):
        code, data, stdout, _ = self.submit(HEAD[:7].upper(), "--dry-run")
        self.assertEqual(code, 0)
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["request"]["commit_id"], HEAD)
        self.assertNotIn("Looks good", stdout)
        self.assertNotIn(TOKEN, stdout)
        self.assertEqual(
            self.calls[1],
            (
                "POST",
                MINT,
                JWT,
                {
                    "repositories": ["widget"],
                    "permissions": {"pull_requests": "read"},
                },
            ),
        )
        self.assertEqual(self.calls[-2][:2], ("GET", COMMITS_PAGE))
        self.assertEqual(self.calls[-1][:2], ("GET", PULL))
        self.assertTrue(all(path != REVIEWS for _, path, _, _ in self.calls))

    def test_submit_inline_only_and_read_back(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "comments.json"
            comment = {"path": "main.py", "line": 9, "body": "Finding", "side": "RIGHT"}
            path.write_text(json.dumps([comment]))
            for event, state in (
                ("REQUEST_CHANGES", "CHANGES_REQUESTED"),
                ("COMMENT", "COMMENTED"),
            ):
                with self.subTest(event=event):
                    self.calls.clear()
                    self.saved["state"] = state
                    code, data, _, _ = self.submit(
                        HEAD, "--comments-file", str(path), event=event, body=None
                    )
                    self.assertEqual(code, 0)
                    self.assertTrue(data["verified"])
                    self.assertEqual(data["review"]["id"], 7)
                    self.assertEqual(
                        self.calls[1][-1],
                        {
                            "repositories": ["widget"],
                            "permissions": {"pull_requests": "write"},
                        },
                    )
                    self.assertEqual(
                        self.calls[-2],
                        (
                            "POST",
                            REVIEWS,
                            TOKEN,
                            {
                                "event": event,
                                "commit_id": HEAD,
                                "comments": [comment],
                                "body": "See the inline review comments.",
                            },
                        ),
                    )
                    self.assertEqual(
                        self.calls[-1], ("GET", REVIEWS + "/7", TOKEN, None)
                    )

    def test_submit_approve_without_body_accepts_uppercase_read_back_sha(self):
        self.saved["commit_id"] = HEAD.upper()
        code, data, _, _ = self.submit(body=None)
        self.assertEqual(code, 0)
        self.assertTrue(data["verified"])
        self.assertEqual(
            self.calls[-2],
            (
                "POST",
                REVIEWS,
                TOKEN,
                {
                    "event": "APPROVE",
                    "commit_id": HEAD,
                },
            ),
        )

    def test_flagged_content_never_reaches_credentials_or_network(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(review, "credentials") as auth,
        ):
            raw = "验证\n已由双模型复审并确认侧边栏间距效果。"
            path = Path(tmp) / "review.md"
            path.write_text(raw, encoding="utf-8")
            comments = Path(tmp) / "comments.json"
            comments.write_text(
                json.dumps(
                    [
                        {"path": "a.py", "line": 1, "body": "OK"},
                        {"path": "a.py", "line": 2, "body": "由主代理核验"},
                    ]
                ),
                encoding="utf-8",
            )
            for body, flags, expected in [
                (raw, [], "Review body, line 2"),
                (None, ["--body-file", str(path), "--dry-run"], "Review body, line 2"),
                ("OK", ["--comments-file", str(comments)], "Inline comment 2"),
                (None, ["--comments-file", str(comments)], "Inline comment 2"),
            ]:
                with self.subTest(field=expected):
                    code, data, out, err = self.submit(
                        HEAD, *flags, body=body, event="COMMENT"
                    )
                    self.assertEqual(code, 2)
                    self.assertIn(expected, data["error"])
                    self.assertNotIn("双模型复审", out + err)
                    self.assertNotIn("主代理", out + err)
            auth.assert_not_called()
            self.assertEqual(self.calls, [])

    def test_local_private_terms_rejected_without_echoing_term(self):
        private_term = "synthetic-private-term"
        with (
            patch.object(public_text, "_local_terms", return_value=(private_term,)),
            patch.object(review, "credentials") as auth,
        ):
            code, data, out, err = self.submit(
                HEAD,
                body=f"Checked {private_term} in staging.",
                event="COMMENT",
            )
            self.assertEqual(code, 2)
            self.assertIn("remove a private term", data["error"])
            self.assertNotIn(private_term, out + err)
            auth.assert_not_called()
            self.assertEqual(self.calls, [])

    def test_override_does_not_disable_head_check(self):
        code, data, _, _ = self.submit(
            "f" * 40, "--allow-flagged-text", body="Keychain"
        )
        self.assertEqual(code, 1)
        self.assertIn("head", data["error"])
        self.assertFalse(any(path == REVIEWS for _, path, _, _ in self.calls))

    def test_invalid_or_empty_review_content_is_rejected_locally(self):
        for event in ("COMMENT", "REQUEST_CHANGES"):
            for body in (None, " \n"):
                with self.subTest(event=event, body=body):
                    code, data, _, _ = self.submit(event=event, body=body)
                    self.assertEqual(code, 2)
                    self.assertIn("require a body or inline comments", data["error"])
        self.assertEqual(self.calls, [])

    def test_read_back_mismatch_and_errors_are_sanitized(self):
        self.saved["commit_id"] = "b" * 40
        code, data, _, _ = self.submit()
        self.assertEqual(code, 1)
        self.assertIn("read-back", data["error"])
        self.responses[("POST", REVIEWS)] = RuntimeError(SECRET_TEXT)
        code, data, stdout, stderr = self.submit()
        self.assertEqual(code, 1)
        self.assertFalse(data["ok"])
        for secret in (JWT, TOKEN, "PRIVATE KEY", ENCODED.decode()):
            self.assertNotIn(secret, stdout + stderr)

    def test_setup_verifies_before_deleting_pem(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(review, "keychain_write") as write,
            patch.object(review, "sign_rs256") as sign,
            patch.object(review, "wipe_file", wraps=review.wipe_file) as wipe,
        ):
            key = Path(d) / "key.pem"
            key.write_bytes(PEM)
            args = [
                "setup",
                "--client-id",
                "Iv1.synthetic",
                "--pem-file",
                str(key),
                "--delete-pem",
            ]
            self.responses[("GET", "/app")] = review.APIError(401)
            code, _, _, _ = cli(args)
            self.assertEqual(code, 1)
            self.assertEqual(key.read_bytes(), PEM)
            wipe.assert_not_called()
            code, data, _, _ = cli([*args, "--skip-verify"])
            self.assertEqual(code, 0)
            self.assertFalse(data["verified"])
            self.assertFalse(data["pem_deleted"])
            self.assertTrue(key.exists())
            self.responses[("GET", "/app")] = APP
            code, data, _, _ = cli(args)
            self.assertEqual(code, 0)
            self.assertEqual(data["app"], APP)
            self.assertTrue(data["pem_deleted"])
            self.assertFalse(key.exists())
            wipe.assert_called_once()
            self.assertEqual(sign.call_count, 3)
            self.assertIn(
                unittest.mock.call(
                    "github-app-review", "private-key-b64", ENCODED.decode()
                ),
                write.call_args_list,
            )

    def test_delete_pem_rejects_symlink_and_hard_link(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(review, "keychain_write") as write,
            patch.object(review, "sign_rs256") as sign,
            patch.object(review, "wipe_file") as wipe,
        ):
            root = Path(d)
            source = root / "original.pem"
            source.write_bytes(PEM)
            symlink = root / "symlink.pem"
            symlink.symlink_to(source)
            hard_link = root / "hard-link.pem"
            os.link(source, hard_link)
            for path, message in ((symlink, "Could not open"), (hard_link, "one link")):
                with self.subTest(path=path.name):
                    code, data, _, _ = cli(
                        [
                            "setup",
                            "--client-id",
                            "Iv1.synthetic",
                            "--pem-file",
                            str(path),
                            "--delete-pem",
                        ]
                    )
                    self.assertEqual(code, 1)
                    self.assertIn(message, data["error"])
                    self.assertEqual(path.read_bytes(), PEM)
            self.assertTrue(symlink.is_symlink())
            self.assertTrue(hard_link.samefile(source))
            write.assert_not_called()
            sign.assert_not_called()
            wipe.assert_not_called()

    def test_delete_pem_preserves_both_files_if_source_is_replaced_during_verification(
        self,
    ):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(review, "keychain_write"),
            patch.object(review, "sign_rs256"),
            patch.object(review, "wipe_file") as wipe,
        ):
            key = Path(d) / "key.pem"
            moved_key = key.with_suffix(".saved")
            key.write_bytes(PEM)
            replacement = b"replacement file"

            def verify(api, jwt, *, include_url):
                key.rename(moved_key)
                key.write_bytes(replacement)
                return APP

            with patch.object(review, "app_info", side_effect=verify):
                code, data, _, _ = cli(
                    [
                        "setup",
                        "--client-id",
                        "Iv1.synthetic",
                        "--pem-file",
                        str(key),
                        "--delete-pem",
                    ]
                )
            self.assertEqual(code, 1)
            self.assertIn("source PEM changed", data["error"])
            self.assertEqual(moved_key.read_bytes(), PEM)
            self.assertEqual(key.read_bytes(), replacement)
            wipe.assert_not_called()


if __name__ == "__main__":
    unittest.main()
