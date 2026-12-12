"""Property-based tests for every historically fixed bug and implicit invariants."""

from __future__ import annotations

import http.server
import itertools
import os
import random
import socketserver
import string
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from agent_skills import _gitea, merge, release, review

SEED = 20261206


def git_c_quote(path: str) -> str:
    """Reference Git C-style path quoting encoder (inverse of unescape_git_path)."""
    out = ['"']
    for b in path.encode("utf-8"):
        if b == 0x22:
            out.append('\\"')
        elif b == 0x5C:
            out.append("\\\\")
        elif b == 0x0A:
            out.append("\\n")
        elif b == 0x09:
            out.append("\\t")
        elif b < 0x20 or b >= 0x7F:
            out.append(f"\\{b:03o}")
        else:
            out.append(chr(b))
    out.append('"')
    return "".join(out)


class FixedBugPropertyTests(unittest.TestCase):
    """Generative property tests locking down every bug fixed across repo history."""

    def test_prop01_decisive_review_state_invariance_and_tiebreak(self) -> None:
        rng = random.Random(SEED + 1)
        noise_states = ["COMMENT", "PENDING", "REQUEST_REVIEW", ""]
        for _ in range(250):
            reviews = []
            expected: dict[int, tuple[int, str]] = {}
            for _seq in range(rng.randint(1, 25)):
                uid = rng.randint(1, 5)
                rid = rng.randint(0, 10)
                dismissed = rng.random() < 0.25
                state = rng.choice(["APPROVED", "REQUEST_CHANGES", *noise_states])
                reviews.append(
                    {
                        "id": rid,
                        "dismissed": dismissed,
                        "state": state,
                        "user": {"id": uid},
                    }
                )
                if (
                    not dismissed
                    and state in _gitea.DECISIVE_REVIEW_STATES
                    and (uid not in expected or rid >= expected[uid][0])
                ):
                    expected[uid] = (rid, state)

            base_result = _gitea.latest_decisive_review_states(reviews)
            self.assertEqual(base_result, {k: v[1] for k, v in expected.items()})

            noisy = list(reviews) + [
                {
                    "id": 9999 + i,
                    "dismissed": (i % 2 == 0),
                    "state": rng.choice(["REQUEST_CHANGES", *noise_states])
                    if i % 2 == 0
                    else rng.choice(noise_states),
                    "user": {"id": rng.randint(1, 5)},
                }
                for i in range(6)
            ]
            self.assertEqual(_gitea.latest_decisive_review_states(noisy), base_result)

    def test_prop02_squash_title_breaking_preservation_and_release_trigger(
        self,
    ) -> None:
        rng = random.Random(SEED + 2)
        types = ["feat", "fix", "perf", "refactor", "chore", "docs", "ci"]
        scopes = ["", "(api)", "(auth)", "(cli)"]
        temp_prefixes = ["fixup! ", "squash! ", "WIP: ", "debug ", "临时 "]
        for _ in range(300):
            commits = []
            has_breaking = False
            for _ in range(rng.randint(1, 6)):
                t = rng.choice(types)
                sc = rng.choice(scopes)
                is_temp = rng.random() < 0.2
                is_bang = rng.random() < 0.15
                has_footer = rng.random() < 0.15
                head = f"{rng.choice(temp_prefixes) if is_temp else ''}{t}{sc}{'!' if is_bang else ''}: change {rng.randint(1, 99)}"
                msg = head + ("\n\nBREAKING CHANGE: drop old API" if has_footer else "")
                commits.append({"commit": {"message": msg}})
                if (not is_temp and is_bang) or has_footer:
                    has_breaking = True

            pr_title = rng.choice(
                [
                    None,
                    "feat: clean PR title",
                    "fix(core): patch issue",
                    "WIP: temporary PR title",
                    "chore: housekeeping",
                ]
            )
            try:
                selected, _src = merge.select_squash_title(commits, pr_title=pr_title)
            except merge.MergeError:
                continue
            self.assertEqual(merge.validate_squash_title(selected), selected)
            self.assertIsNone(merge.TEMPORARY_TITLE.search(selected))
            if has_breaking:
                m = merge.CONVENTIONAL_TITLE.fullmatch(selected)
                self.assertIsNotNone(m)
                self.assertEqual(m.group("breaking"), "!", f"downgraded: {selected}")

    def test_prop03_require_merge_commit_sha_never_returns_empty(self) -> None:
        for bad in (None, "", 0, False):
            with self.assertRaises(merge.MergeError):
                merge.require_merge_commit_sha({"merge_commit_sha": bad}, 7)
            with self.assertRaises(release.ReleaseError):
                release.require_merge_commit_sha({"merge_commit_sha": bad}, 7)

    def test_prop04_pagination_completeness_and_exact_request_count(self) -> None:
        rng = random.Random(SEED + 4)
        for _ in range(100):
            page_size = rng.randint(1, 15)
            total = rng.randint(0, page_size * 5)
            data = [{"i": i} for i in range(total)]
            calls: list[int] = []

            def fetch(endpoint: str, _calls=calls, _data=data) -> list[dict[str, int]]:
                qs = dict(
                    part.split("=") for part in endpoint.split("?", 1)[1].split("&")
                )
                page = int(qs["page"])
                limit = int(qs["limit"])
                _calls.append(page)
                start = (page - 1) * limit
                return _data[start : start + limit]

            got = _gitea.paginate_list(
                fetch, "/items", RuntimeError, page_size=page_size, max_pages=10
            )
            self.assertEqual(got, data)
            self.assertEqual(len(calls), (total // page_size) + 1)

    def test_prop05_url_host_port_normalization_and_login_matching(self) -> None:
        rng = random.Random(SEED + 5)
        for _ in range(200):
            scheme = rng.choice(["http", "https"])
            default_port = 443 if scheme == "https" else 80
            use_default = rng.random() < 0.5
            port = default_port if use_default else rng.choice([3000, 8080, 8443])
            host = rng.choice(["Gitea.Example", "git.ACME.test", "127.0.0.1"])
            subpath = rng.choice(["", "/gitea", "/sub/path"])
            tab = rng.choice(["", "/files", "/commits"])
            num = rng.randint(1, 9999)
            netloc = host if (use_default and rng.random() < 0.5) else f"{host}:{port}"
            url = f"{scheme}://{netloc}{subpath}/MyOrg/MyRepo/pulls/{num}{tab}"

            ref = review.parse_pull_url(url)
            self.assertEqual(ref.host, host.lower())
            self.assertEqual(ref.port, port)
            self.assertEqual(ref.slug, "MyOrg/MyRepo")
            self.assertEqual(ref.index, num)

            prof_same = {"url": f"{scheme}://{host.upper()}:{port}{subpath}"}
            prof_other_port = {"url": f"{scheme}://{host}:{port + 1}{subpath}"}
            self.assertTrue(
                _gitea.login_matches_host(prof_same, ref.host, ref.instance_url)
            )
            self.assertFalse(
                _gitea.login_matches_host(prof_other_port, ref.host, ref.instance_url)
            )
            origin = f"{scheme}://{netloc}{subpath}/MyOrg/MyRepo.git"
            self.assertEqual(
                _gitea.parse_origin(origin, RuntimeError),
                (ref.host, ref.instance_url, ref.owner, ref.repo),
            )
            self.assertEqual(review.parse_pull_url(ref.url), ref)

    def test_prop06_http_header_status_body_and_annotated_tag_message(self) -> None:
        rng = random.Random(SEED + 6)
        for _ in range(150):
            status = rng.choice([200, 201, 404, 405, 422, 500])
            msg = rng.choice(
                [
                    "Not all required status checks successful",
                    "Not all required status checks successful: missing ci",
                    "Pull request is locked",
                    "Release notes body",
                ]
            )
            payload = f'{{"name":"v1.0.0","message":"{msg}"}}'
            prefix = "HTTP/1.1 100 Continue\r\n\r\n" if rng.random() < 0.5 else ""
            raw = f"{prefix}HTTP/1.1 {status} Status\r\nContent-Type: application/json\r\n\r\n{payload}"
            res = subprocess.CompletedProcess(["tea"], 0, stdout=raw, stderr="")

            self.assertEqual(_gitea.api_response_status(res), status)
            self.assertEqual(_gitea.api_response_body(res), payload)
            self.assertEqual(_gitea.api_response_message(res), msg)
            expected_gate = status == 405 and msg.startswith(
                "Not all required status checks successful"
            )
            self.assertEqual(release.is_force_merge_gate_failure(res), expected_gate)

    def test_prop07_glob_semantics_and_union_equivalence(self) -> None:
        rng = random.Random(SEED + 7)
        for _ in range(200):
            seg1 = "".join(rng.choices(string.ascii_lowercase, k=rng.randint(1, 5)))
            seg2 = "".join(rng.choices(string.ascii_lowercase, k=rng.randint(1, 5)))
            self.assertFalse(release.glob_matches_path(f"{seg1}/{seg2}.py", "*.py"))
            self.assertTrue(release.glob_matches_path(f"{seg1}.py", "*.py"))
            self.assertTrue(release.glob_matches_path(f"{seg1}/{seg2}.py", "**/*.py"))
            self.assertTrue(release.glob_matches_path(f"{seg1}.py", "**/*.py"))

        for depth1, depth2 in itertools.product(range(4), range(4)):
            mid1 = "/".join(f"d{i}" for i in range(depth1))
            mid2 = "/".join(f"e{i}" for i in range(depth2))
            p = "/".join(x for x in ("a", mid1, "b", mid2, "c.py") if x)
            self.assertTrue(release.glob_matches_path(p, "a/**/b/**/c.py"), p)

        for bad in ("{a,b}.py", "src/{foo}/bar.py", "a}b"):
            with self.assertRaises(release.ReleaseError):
                release.glob_matches_path("a.py", bad)

        paths = [
            "a.py",
            "src/a.py",
            "src/sub/b.py",
            "docs/readme.md",
            "readme.md",
            ".github/workflows/ci.yml",
        ]
        pat_pool = ["*.py", "**/*.py", "src/**/*.py", "*.md", "**/*.md", ".github/**"]
        for _ in range(100):
            prot_list = rng.sample(pat_pool, k=rng.randint(0, 4))
            unprot_list = rng.sample(pat_pool, k=rng.randint(0, 3))
            got = release.matches_protected_file_patterns(
                paths, ";".join(prot_list), ";".join(unprot_list)
            )
            oracle = [
                p
                for p in paths
                if any(release.glob_matches_path(p, g) for g in prot_list)
                and not any(release.glob_matches_path(p, g) for g in unprot_list)
            ]
            self.assertEqual(got, oracle)

    def test_prop08_git_diff_path_roundtrip_and_malformed_escape_safety(self) -> None:
        rng = random.Random(SEED + 8)
        alphabet = "abcXYZ012 _-./中文测试'\"()"
        for _ in range(250):
            segs = [
                "".join(rng.choices(alphabet, k=rng.randint(1, 8))).strip(" /") or "f"
                for _ in range(rng.randint(1, 3))
            ]
            path = "/".join(segs)
            self.assertEqual(review.unescape_git_path(git_c_quote(path)), path)

        for prefix in ("a/", "b/"):
            for name in ("config.py", "dir/sub.py", "中文 文件.py"):
                target = f"{prefix}{name}"
                quoted = (
                    git_c_quote(target)
                    if (" " in target or not target.isascii())
                    else target
                )
                diff = f"diff --git a/old.py b/{target}\nrename from old.py\nrename to {quoted}\n"
                self.assertEqual(list(review.split_diff(diff).keys()), [target])

        for _ in range(200):
            body = "".join(rng.choices('\\0123456789abfnrtv"xyz', k=rng.randint(1, 20)))
            res = review.unescape_git_path(f'"{body}"')
            self.assertIsInstance(res, str)

    def test_prop09_issue_ref_noise_suppression_and_positivity(self) -> None:
        rng = random.Random(SEED + 9)
        pull = review.PullRef(
            "gitea.example", "org", "repo", 1, "https://gitea.example/org/repo/pulls/1"
        )
        for _ in range(200):
            real_local = rng.randint(1, 500)
            real_cross = rng.randint(501, 999)
            noise_code = rng.randint(1000, 1999)
            noise_url = rng.randint(2000, 2999)
            body = (
                f"Fixes #{real_local} and other/pkg#{real_cross}. "
                f"Ignore #0 #0000 `#{noise_code}` https://ex.com/p#{noise_url}\n"
                f"```python\n# #{noise_code + 1}\n```\n"
            )
            refs = review.extract_issue_refs(body, pull)
            self.assertEqual(
                refs,
                sorted([("org", "repo", real_local), ("other", "pkg", real_cross)]),
            )
            self.assertTrue(all(num > 0 for _, _, num in refs))

    def test_prop10_review_profile_monotonicity_theorem(self) -> None:
        """Bounded proof + randomized check: capability tier is monotone in (files, lines, high_risk)."""
        tier_rank = {"standard": 0, "advanced": 1, "highest": 2}
        rng = random.Random(SEED + 10)
        f_vals = (0, 1, 20, 21, 50, 51, 100)
        l_vals = (0, 1, 800, 801, 3000, 3001, 5000)
        h_vals = (0, 1, 2, 3, 10, 11, 20)
        for f1, l1, h1 in itertools.product(f_vals, l_vals, h_vals):
            r1 = tier_rank[
                review.choose_review_profile(
                    {"files": f1, "changed_lines": l1, "high_risk_files": h1},
                    None,
                    "sha",
                )["worker"]["capability_tier"]
            ]
            for df, dl, dh in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
                r2 = tier_rank[
                    review.choose_review_profile(
                        {
                            "files": f1 + df,
                            "changed_lines": l1 + dl,
                            "high_risk_files": h1 + dh,
                        },
                        None,
                        "sha",
                    )["worker"]["capability_tier"]
                ]
                self.assertGreaterEqual(r2, r1)
        for _ in range(300):
            s1 = {
                "files": rng.randint(0, 80),
                "changed_lines": rng.randint(0, 5000),
                "high_risk_files": rng.randint(0, 15),
            }
            s2 = {
                "files": s1["files"] + rng.randint(0, 30),
                "changed_lines": s1["changed_lines"] + rng.randint(0, 1000),
                "high_risk_files": s1["high_risk_files"] + rng.randint(0, 5),
            }
            t1 = tier_rank[
                review.choose_review_profile(s1, None, "h")["worker"]["capability_tier"]
            ]
            t2 = tier_rank[
                review.choose_review_profile(s2, None, "h")["worker"]["capability_tier"]
            ]
            self.assertGreaterEqual(t2, t1)

    def test_prop11_path_containment_for_cache_and_markdown(self) -> None:
        pull = review.PullRef(
            "gitea.example", "org", "repo", 9, "https://gitea.example/org/repo/pulls/9"
        )
        root = review.cache_root().resolve()
        adversarial = [
            "../../etc/passwd",
            "../escape",
            "..",
            ".",
            "/abs/path",
            "a/b/../../c",
            "sha\x00evil",
            "a\\..\\b",
        ]
        for head in adversarial:
            resolved = review.cache_dir_for(pull, head).resolve()
            self.assertTrue(
                resolved.is_relative_to(root),
                f"cache escaped root for {head!r}: {resolved}",
            )

        bad_md = [
            "",
            ".",
            "..",
            "../AGENTS.md",
            "docs/../secret.md",
            "/etc/AGENTS.md",
            "https://evil/a.md",
            "a\\b.md",
            "a\x00b.md",
            "docs/%2e%2e/secret.md",
            "docs/file.txt",
            "docs/file.md?ref=1",
            "docs/file.md#top",
        ]
        for p in bad_md:
            self.assertFalse(
                review.is_safe_repo_markdown_path(p), f"accepted bad md: {p!r}"
            )
        for good in ("AGENTS.md", "docs/guide.md", "sub/dir/README.md"):
            self.assertTrue(review.is_safe_repo_markdown_path(good))

    def test_prop12_patch_packing_budget_and_non_empty_invariant(self) -> None:
        rng = random.Random(SEED + 12)
        for _ in range(250):
            n_files = rng.randint(1, 8)
            patches = {
                f"f{i}.py": f"diff --git a/f{i}.py b/f{i}.py\n"
                + ("+x\n" * rng.randint(1, 80))
                for i in range(n_files)
            }
            paths = list(patches.keys())
            budget = rng.randint(1, 600)
            frags, inc, omit, _trunc = review._pack_patches(
                patches, paths, budget, "\n=== {path} truncated ===\n"
            )
            emitted = "".join(frags)
            self.assertLessEqual(len(emitted), budget)
            self.assertTrue(len(emitted) > 0)
            self.assertEqual(set(inc) & set(omit), set())
            self.assertEqual(set(inc) | set(omit), set(paths))

    def test_prop13_submit_verification_biconditional(self) -> None:
        """Exhaustive 16-state truth-table proof for verify_submitted_review."""
        for r_ok, s_ok, h_ok, m_ok in itertools.product((False, True), repeat=4):
            latest = {
                "reviewer": "alice" if r_ok else "bob",
                "state": "APPROVED" if s_ok else "COMMENT",
                "commit_id": "sha1" if h_ok else "sha2",
                "body": "l1\nl2" if m_ok else "single",
            }
            ver = review.verify_submitted_review(latest, "alice", "APPROVED", "sha1")
            self.assertEqual(ver["reviewer_matches"], r_ok)
            self.assertEqual(ver["state_matches"], s_ok)
            self.assertEqual(ver["head_matches"], h_ok)
            self.assertEqual(ver["multiline_body"], m_ok)
            self.assertEqual(ver["ok"], r_ok and s_ok and h_ok and m_ok)

    def test_prop14_keepalive_http_reuses_single_socket_and_never_retries_post(
        self,
    ) -> None:
        conn_count = 0
        post_count = 0

        class TrackedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True

            def get_request(self):
                nonlocal conn_count
                conn_count += 1
                return super().get_request()

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                nonlocal post_count
                post_count += 1
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    self.rfile.read(n)
                body = b'{"error":"fail"}'
                self.send_response(500)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        srv = TrackedServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cfg = Path(td) / "tea/config.yml"
                cfg.parent.mkdir(parents=True)
                cfg.write_text(
                    f"logins:\n  - name: ka\n    url: http://127.0.0.1:{port}\n    token: tok\n",
                    encoding="utf-8",
                )
                old = os.environ.get("XDG_CONFIG_HOME")
                os.environ["XDG_CONFIG_HOME"] = td
                try:
                    prof = _gitea.load_tea_logins()["ka"]
                    for _ in range(10):
                        st, raw = _gitea.KeepAliveGiteaHTTP.request(prof, "/user")
                        self.assertEqual(st, 200)
                        self.assertIn("ok", raw)
                    self.assertEqual(conn_count, 1)
                    st, _ = _gitea.KeepAliveGiteaHTTP.request(
                        prof,
                        "/repos/o/r/pulls/1/reviews",
                        method="POST",
                        fields={"body": "a\nb"},
                        retries=3,
                    )
                    self.assertEqual(st, 500)
                    self.assertEqual(post_count, 1)
                finally:
                    _gitea.KeepAliveGiteaHTTP.close_all()
                    if old is None:
                        os.environ.pop("XDG_CONFIG_HOME", None)
                    else:
                        os.environ["XDG_CONFIG_HOME"] = old
        finally:
            srv.shutdown()
            srv.server_close()

    def test_prop15_gt_hosts_parsing_and_api_command_flag_invariants(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            hosts_file = Path(td) / "hosts.yml"
            hosts_file.write_text(
                'version: "1"\n'
                "hosts:\n"
                "    https://gitea.example:3000:\n"
                "        user: alice\n"
                "        ssh_host: ssh.gitea.example\n"
                "        insecure: true\n"
                "        headers:\n"
                "            X-Proxy: enabled\n"
                "        users:\n"
                "            alice:\n"
                "                auth_method: token\n"
                "                credential_store: keyring\n",
                encoding="utf-8",
            )
            old = os.environ.get("GITEA_CLI_CONFIG_DIR")
            os.environ["GITEA_CLI_CONFIG_DIR"] = td
            try:
                meta = _gitea.load_gt_hosts()
            finally:
                if old is None:
                    os.environ.pop("GITEA_CLI_CONFIG_DIR", None)
                else:
                    os.environ["GITEA_CLI_CONFIG_DIR"] = old
        self.assertEqual(
            meta["https://gitea.example:3000"]["ssh_host"], "ssh.gitea.example"
        )
        self.assertTrue(meta["https://gitea.example:3000"]["insecure"])
        self.assertTrue(meta["https://gitea.example:3000"]["has_custom_transport"])
        profiles = _gitea.gt_auth_profiles(
            [
                {
                    "host": "https://gitea.example:3000",
                    "user": "alice",
                    "active": True,
                    "credential_store": "keyring",
                    "credential_available": True,
                }
            ],
            meta,
        )
        self.assertTrue(
            _gitea.login_matches_host(profiles[0], "ssh.gitea.example", None)
        )
        gt_cmd = _gitea.build_api_command(
            profiles[0],
            "/repos/o/r/pulls/1/merge",
            method="POST",
            raw_fields=[("do", "squash")],
            typed_fields=[("delete_branch_after_merge", "true")],
            include=True,
        )
        self.assertEqual(
            gt_cmd,
            [
                "gt",
                "api",
                "--no-input",
                "--host",
                "https://gitea.example:3000",
                "--user",
                "alice",
                "--include",
                "-X",
                "POST",
                "-f",
                "do=squash",
                "-F",
                "delete_branch_after_merge=true",
                "/repos/o/r/pulls/1/merge",
            ],
        )
        tea_cmd = _gitea.build_api_command(
            {"cli": "tea", "name": "legacy"},
            "/repos/o/r/pulls/1/merge",
            method="POST",
            raw_fields=[("do", "squash")],
            typed_fields=[("delete_branch_after_merge", "true")],
            include=True,
        )
        self.assertEqual(
            tea_cmd,
            [
                "tea",
                "api",
                "--login",
                "legacy",
                "--include",
                "--method",
                "POST",
                "--field",
                "do=squash",
                "--Field",
                "delete_branch_after_merge=true",
                "/repos/o/r/pulls/1/merge",
            ],
        )


if __name__ == "__main__":
    unittest.main()
