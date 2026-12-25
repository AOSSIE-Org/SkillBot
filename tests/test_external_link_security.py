import asyncio
import http.server
import sys
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

# Allow running offline security unit tests even if discord.py is not installed in the test environment.
try:
    import discord  # noqa: F401
except ImportError:
    sys.modules["discord"] = types.SimpleNamespace(Thread=object)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import repo_router as rr


class _LoopbackTestServers:
    """Starts two real loopback HTTP servers to test real httpx redirect behavior:
    - allowed_srv (addressed via 'localhost', placed in ALLOWED_EXTERNAL_DOMAINS)
    - internal_srv (addressed via '127.0.0.1', NOT in ALLOWED_EXTERNAL_DOMAINS)
    """

    def __init__(self):
        self.internal_hits: list[str] = []
        self.allowed_hits: list[str] = []
        self.allowed_port = 0
        self.internal_port = 0
        outer = self

        class InternalHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.internal_hits.append(self.path)
                if self.path == "/bounce":
                    self.send_response(302)
                    self.send_header("Location", f"http://localhost:{outer.allowed_port}/final")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"INTERNAL_SECRET")

            def log_message(self, *args):
                pass

        class AllowedHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.allowed_hits.append(self.path)
                if self.path == "/redirect-internal":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{outer.internal_port}/secret")
                    self.end_headers()
                elif self.path == "/redirect-bounce":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{outer.internal_port}/bounce")
                    self.end_headers()
                elif self.path == "/redirect-protocol-relative":
                    self.send_response(302)
                    self.send_header("Location", f"//127.0.0.1:{outer.internal_port}/secret")
                    self.end_headers()
                elif self.path == "/redirect-file":
                    self.send_response(302)
                    self.send_header("Location", "file:///etc/passwd")
                    self.end_headers()
                elif self.path == "/redirect-missing-location":
                    self.send_response(302)
                    self.end_headers()
                elif self.path == "/redirect-ok-1":
                    self.send_response(301)
                    self.send_header("Location", "/final")
                    self.end_headers()
                elif self.path == "/redirect-loop":
                    self.send_response(302)
                    self.send_header("Location", "/redirect-loop")
                    self.end_headers()
                elif self.path == "/binary":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/pdf")
                    self.end_headers()
                    self.wfile.write(b"%PDF-1.7 binary content")
                elif self.path == "/huge":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    # Emit > MAX_GENERIC_RESPONSE_BYTES with a trailing marker past the cap.
                    prefix = b"<html><body><p>START_MARKER</p>"
                    filler = b"A" * (rr.MAX_GENERIC_RESPONSE_BYTES + 100_000)
                    suffix = b"<p>PAST_CAP_MARKER</p></body></html>"
                    self.wfile.write(prefix + filler + suffix)
                elif self.path == "/bad-charset":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=nonexistent-encoding-xyz")
                    self.end_headers()
                    self.wfile.write(b"<html><body><p>Charset fallback works</p></body></html>")
                elif self.path == "/redirect-to-so":
                    self.send_response(302)
                    self.send_header("Location", "https://stackoverflow.com/questions/231767")
                    self.end_headers()
                elif self.path.startswith("/chain/ok/"):
                    remaining = int(self.path.rsplit("/", 1)[1])
                    next_target = "/final" if remaining <= 1 else f"/chain/ok/{remaining - 1}"
                    self.send_response(302)
                    self.send_header("Location", next_target)
                    self.end_headers()
                elif self.path.startswith("/chain/so/"):
                    remaining = int(self.path.rsplit("/", 1)[1])
                    next_target = (
                        "https://stackoverflow.com/questions/231767"
                        if remaining <= 1
                        else f"/chain/so/{remaining - 1}"
                    )
                    self.send_response(302)
                    self.send_header("Location", next_target)
                    self.end_headers()
                elif self.path == "/final":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(
                        b"<html><body><nav>Nav noise</nav><p>Safe final page</p></body></html>"
                    )
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *args):
                pass

        self.internal_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), InternalHandler)
        self.allowed_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), AllowedHandler)
        self.internal_port = self.internal_srv.server_address[1]
        self.allowed_port = self.allowed_srv.server_address[1]
        self._threads = [
            threading.Thread(target=self.internal_srv.serve_forever, daemon=True),
            threading.Thread(target=self.allowed_srv.serve_forever, daemon=True),
        ]

    def __enter__(self):
        for t in self._threads:
            t.start()
        return self

    def __exit__(self, *args):
        self.internal_srv.shutdown()
        self.allowed_srv.shutdown()
        self.internal_srv.server_close()
        self.allowed_srv.server_close()


class ExternalLinkSecurityTests(unittest.TestCase):
    def test_is_allowed_domain_enforces_scheme_userinfo_and_host_normalization(self):
        assert rr._is_allowed_domain("https://stackoverflow.com/questions/1")
        assert rr._is_allowed_domain("http://www.stackoverflow.com/questions/1")
        assert rr._is_allowed_domain("https://STACKOVERFLOW.COM/questions/1")
        assert rr._is_allowed_domain("https://stackoverflow.com./questions/1")

        # Non-HTTP schemes must be rejected even when host matches allowlist.
        assert not rr._is_allowed_domain("file://stackoverflow.com/etc/passwd")
        assert not rr._is_allowed_domain("ftp://stackoverflow.com/file")
        assert not rr._is_allowed_domain("gopher://stackoverflow.com/1")
        assert not rr._is_allowed_domain("javascript://stackoverflow.com/%0aalert(1)")

        # Userinfo / authority confusion and malformed hosts/ports/control chars must be rejected.
        assert not rr._is_allowed_domain("https://user@stackoverflow.com/questions/1")
        assert not rr._is_allowed_domain("https://user:pass@stackoverflow.com/questions/1")
        assert not rr._is_allowed_domain("https://stackoverflow.com@evil.com/")
        assert not rr._is_allowed_domain("https://.stackoverflow.com/")
        assert not rr._is_allowed_domain("https://a..stackoverflow.com/")
        assert not rr._is_allowed_domain("https://stackoverflow.com../")
        assert not rr._is_allowed_domain("https://*.stackoverflow.com/questions/231767")
        assert not rr._is_allowed_domain("https://bad_host.stackoverflow.com/questions/231767")
        assert not rr._is_allowed_domain("https://stackoverflow.com:notaport/")
        assert not rr._is_allowed_domain("https://stackoverflow.com/questions/1\r\nX-Injected: 1")

    def test_direct_and_bounce_redirect_ssrf_never_contact_disallowed_host(self):
        with _LoopbackTestServers() as srv:
            with patch.object(rr, "ALLOWED_EXTERNAL_DOMAINS", {"localhost"}):
                for path in (
                    "/redirect-internal",
                    "/redirect-bounce",
                    "/redirect-protocol-relative",
                    "/redirect-file",
                    "/redirect-missing-location",
                ):
                    res = asyncio.run(
                        rr.fetch_generic_link_info(f"http://localhost:{srv.allowed_port}{path}")
                    )
                    assert res is None, f"Expected None for {path}, got {res!r}"

                # Critical invariant: the disallowed 127.0.0.1 server must NEVER receive a request.
                assert srv.internal_hits == []

    def test_allowed_relative_redirect_and_redirect_loop_cap(self):
        with _LoopbackTestServers() as srv:
            with patch.object(rr, "ALLOWED_EXTERNAL_DOMAINS", {"localhost"}):
                ok = asyncio.run(
                    rr.fetch_generic_link_info(f"http://localhost:{srv.allowed_port}/redirect-ok-1")
                )
                assert ok is not None
                assert "Safe final page" in ok
                assert "Nav noise" not in ok

                srv.allowed_hits.clear()
                loop_res = asyncio.run(
                    rr.fetch_generic_link_info(f"http://localhost:{srv.allowed_port}/redirect-loop")
                )
                assert loop_res is None
                # Initial request + MAX_GENERIC_REDIRECTS hops, then aborted.
                assert len(srv.allowed_hits) == rr.MAX_GENERIC_REDIRECTS + 1

    def test_generic_fetch_content_type_body_cap_and_bad_charset(self):
        with _LoopbackTestServers() as srv:
            with patch.object(rr, "ALLOWED_EXTERNAL_DOMAINS", {"localhost"}):
                # Non-HTML/text Content-Type is rejected without parsing binary bytes.
                binary_res = asyncio.run(
                    rr.fetch_generic_link_info(f"http://localhost:{srv.allowed_port}/binary")
                )
                assert binary_res is None

                # Oversized HTML is capped at MAX_GENERIC_RESPONSE_BYTES before parsing.
                # Use max_chars above the full fixture size and inspect the parser input length so
                # this test fails if the response-byte cap is ever removed.
                seen_html_lengths: list[int] = []
                real_bs4 = rr.BeautifulSoup

                def spy_bs4(markup, *args, **kwargs):
                    seen_html_lengths.append(len(markup))
                    return real_bs4(markup, *args, **kwargs)

                with patch("repo_router.BeautifulSoup", side_effect=spy_bs4):
                    huge_res = asyncio.run(
                        rr.fetch_generic_link_info(
                            f"http://localhost:{srv.allowed_port}/huge",
                            max_chars=rr.MAX_GENERIC_RESPONSE_BYTES + 200_000,
                        )
                    )
                assert huge_res is not None
                assert "START_MARKER" in huge_res
                assert "PAST_CAP_MARKER" not in huge_res
                assert seen_html_lengths == [rr.MAX_GENERIC_RESPONSE_BYTES]

                # Unknown charset header falls back cleanly to UTF-8 instead of raising LookupError.
                charset_res = asyncio.run(
                    rr.fetch_generic_link_info(f"http://localhost:{srv.allowed_port}/bad-charset")
                )
                assert charset_res is not None
                assert "Charset fallback works" in charset_res

    def test_stackoverflow_uppercase_host_and_spoof_rejection(self):
        assert rr._extract_stackoverflow_question_id("https://STACKOVERFLOW.COM/questions/231767") == "231767"
        assert rr._extract_stackoverflow_question_id("https://es.stackoverflow.com/QUESTIONS/42/slug") == "42"
        assert rr._extract_stackoverflow_question_id("https://evil.com/stackoverflow.com/questions/231767") is None
        assert rr._extract_stackoverflow_question_id("https://notstackoverflow.com/questions/231767") is None
        assert rr._extract_stackoverflow_question_id("ftp://stackoverflow.com/questions/231767") is None

        # A domain that merely contains 'stackoverflow.com' as a substring must not route to Stack Exchange API.
        with patch.object(rr, "ALLOWED_EXTERNAL_DOMAINS", {"notstackoverflow.com"}), \
             patch("repo_router.fetch_stackoverflow_info", AsyncMock(return_value="SO_CALLED")) as mock_so, \
             patch("repo_router.httpx.AsyncClient", side_effect=RuntimeError("stop-before-network")):
            res = asyncio.run(rr.fetch_generic_link_info("https://notstackoverflow.com/questions/231767"))
            assert res is None
            assert not mock_so.called

    def test_github_url_parsing_blocks_spoofing_traversal_and_budget_exhaustion(self):
        assert rr._parse_github_item_url("https://github.com/AOSSIE-Org/SkillBot/pull/75") == (
            "AOSSIE-Org", "SkillBot", "pulls", "75"
        )
        assert rr._parse_github_item_url("https://GitHub.com/AOSSIE-Org/SkillBot/Pull/75/files") == (
            "AOSSIE-Org", "SkillBot", "pulls", "75"
        )
        assert rr._parse_github_item_url("https://www.github.com/AOSSIE-Org/SkillBot/issues/76") == (
            "AOSSIE-Org", "SkillBot", "issues", "76"
        )

        # Spoofed hosts, embedded URLs, path traversal, and non-ASCII digits must all be rejected.
        bad_urls = [
            "https://evil.com/redirect?u=https://github.com/AOSSIE-Org/SkillBot/issues/1",
            "https://evil-github.com/AOSSIE-Org/SkillBot/issues/1",
            "https://github.com.evil.com/AOSSIE-Org/SkillBot/issues/1",
            "https://github.com/../../issues/1",
            "https://github.com/owner/..%2f..%2fusers/issues/1",
            "https://github.com/AOSSIE-Org/SkillBot/issues/²",
            "https://user@github.com/AOSSIE-Org/SkillBot/issues/1",
            "ftp://github.com/AOSSIE-Org/SkillBot/issues/1",
        ]
        for bad in bad_urls:
            assert rr._parse_github_item_url(bad) is None, f"Should reject {bad}"

        # fetch_github_issue_comments must also reject traversal segments without touching the network.
        with patch("repo_router.httpx.AsyncClient") as mock_client:
            assert asyncio.run(rr.fetch_github_issue_comments("..", "..", "1")) == ""
            assert asyncio.run(rr.fetch_github_issue_comments("owner", "repo/../../x", "1")) == ""
            assert asyncio.run(rr.fetch_github_issue_comments("owner", "repo", "1/../../x")) == ""
            assert not mock_client.called

        # Spoofed github-like URLs must NOT consume MAX_LINKS budget slots or block real links.
        github_calls: list[str] = []
        generic_calls: list[str] = []

        async def fake_gh(u):
            github_calls.append(u)
            return f"GH:{u}"

        async def fake_gen(u):
            generic_calls.append(u)
            return f"GEN:{u}"

        msg = " ".join(
            [f"https://evil-github.com/a/b/issues/{i}" for i in range(6)]
            + [f"https://*.stackoverflow.com/questions/{i}" for i in range(6)]
            + [
                "(https://github.com/AOSSIE-Org/SkillBot/pull/75),",
                "https://github.com/AOSSIE-Org/SkillBot/pull/75.",
                "https://stackoverflow.com/questions/231767.",
            ]
        )
        with patch("repo_router.fetch_github_link_info", fake_gh), \
             patch("repo_router.fetch_generic_link_info", fake_gen):
            out = asyncio.run(rr.extract_and_fetch_external_links(msg))

        assert github_calls == ["https://github.com/AOSSIE-Org/SkillBot/pull/75"]
        assert generic_calls == ["https://stackoverflow.com/questions/231767"]
        assert "GH:https://github.com/AOSSIE-Org/SkillBot/pull/75" in out
        assert "GEN:https://stackoverflow.com/questions/231767" in out

    def test_clean_extracted_url_preserves_balanced_parentheses(self):
        assert (
            rr._clean_extracted_url("https://en.wikipedia.org/wiki/Python_(programming_language).")
            == "https://en.wikipedia.org/wiki/Python_(programming_language)"
        )
        assert (
            rr._clean_extracted_url("https://github.com/AOSSIE-Org/SkillBot/pull/75).")
            == "https://github.com/AOSSIE-Org/SkillBot/pull/75"
        )

    def test_redirect_to_stackoverflow_delegates_to_api_fetcher(self):
        with _LoopbackTestServers() as srv:
            with patch.object(rr, "ALLOWED_EXTERNAL_DOMAINS", {"localhost", "stackoverflow.com"}), \
                 patch("repo_router.fetch_stackoverflow_info", AsyncMock(return_value="--- Fetched Stack Overflow Q231767 ---\nok")) as mock_so:
                res = asyncio.run(
                    rr.fetch_generic_link_info(f"http://localhost:{srv.allowed_port}/redirect-to-so")
                )
                assert res == "--- Fetched Stack Overflow Q231767 ---\nok"
                mock_so.assert_awaited_once_with("https://stackoverflow.com/questions/231767", 800)

    def test_redirect_limit_enforced_at_exact_boundary_including_stackoverflow_delegation(self):
        with _LoopbackTestServers() as srv:
            with patch.object(rr, "ALLOWED_EXTERNAL_DOMAINS", {"localhost", "stackoverflow.com"}):
                # Exactly MAX_GENERIC_REDIRECTS (5) redirects followed by HTTP 200 succeeds.
                ok_5 = asyncio.run(
                    rr.fetch_generic_link_info(
                        f"http://localhost:{srv.allowed_port}/chain/ok/{rr.MAX_GENERIC_REDIRECTS}"
                    )
                )
                assert ok_5 is not None
                assert "Safe final page" in ok_5

                # Reaching Stack Overflow on the 5th redirect delegates cleanly.
                with patch(
                    "repo_router.fetch_stackoverflow_info",
                    AsyncMock(return_value="--- Fetched Stack Overflow Q231767 ---\nok"),
                ) as mock_so_ok:
                    so_5 = asyncio.run(
                        rr.fetch_generic_link_info(
                            f"http://localhost:{srv.allowed_port}/chain/so/{rr.MAX_GENERIC_REDIRECTS}"
                        )
                    )
                    assert so_5 == "--- Fetched Stack Overflow Q231767 ---\nok"
                    mock_so_ok.assert_awaited_once_with("https://stackoverflow.com/questions/231767", 800)

                # A 6th redirect pointing to Stack Overflow must be rejected without delegating.
                with patch(
                    "repo_router.fetch_stackoverflow_info",
                    AsyncMock(return_value="SHOULD_NOT_BE_CALLED"),
                ) as mock_so_blocked:
                    so_6 = asyncio.run(
                        rr.fetch_generic_link_info(
                            f"http://localhost:{srv.allowed_port}/chain/so/{rr.MAX_GENERIC_REDIRECTS + 1}"
                        )
                    )
                    assert so_6 is None
                    assert not mock_so_blocked.called

    def test_links_inside_discord_markdown_are_still_fetched(self):
        github = "https://github.com/AOSSIE-Org/SkillBot/pull/75"
        stackoverflow = "https://stackoverflow.com/questions/231767"
        wrappers = (
            "{0}", "**{0}**", "_{0}_", "~~{0}~~", "`{0}`", "||{0}||", "<{0}>",
            "[label]({0})", "[{0}]({0})", "| {0}|cell |", "({0}).",
        )
        for wrapper in wrappers:
            with self.subTest(wrapper=wrapper), \
                 patch("repo_router.fetch_github_link_info", AsyncMock(return_value="GH")) as mock_gh, \
                 patch("repo_router.fetch_generic_link_info", AsyncMock(return_value="SO")) as mock_so:
                text = f"{wrapper.format(github)} {wrapper.format(stackoverflow)}"
                asyncio.run(rr.extract_and_fetch_external_links(text))
                mock_gh.assert_awaited_once_with(github)
                mock_so.assert_awaited_once_with(stackoverflow)


if __name__ == "__main__":
    unittest.main()
