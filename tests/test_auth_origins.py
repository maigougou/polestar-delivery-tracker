"""Simulate the three origins involved in Polestar sign-in entirely in memory."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from polestar_bot.auth import Auth, Endpoints, REDIRECT_URI, Response
from polestar_bot.errors import BotError

RESUME_QUERY = "session=private-query%2B%3D&tab=1&tab=2&empty="
HTTP_IDENTITY = "http://polestarid.eu.polestar.com"
HTTP_CALLBACK = "http://www.polestar.com/sign-in-callback"


class AuthOriginTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.auth = Auth("customer@example.invalid", "private-password", Path(tmp.name), Endpoints())
        self.identity = self.auth.endpoints.identity
        self.login = self.auth.endpoints.login
        self.callback = REDIRECT_URI

    def sign_in(self, *, authorization=None, token=None, login=None, action=None,
                status=302, callback=None, state_query="&state={state}", escaped=False,
                resume=None):
        self.paths = []

        def request(url, stage, *, form=None):
            parsed = urlsplit(url)
            path = parsed.path
            self.paths.append(path)
            self.assertEqual(parsed.scheme, "https")
            self.assertIn(parsed.port, (None, 443))
            self.assertIsNone(parsed.username)
            expected = self.login if path in ("/login", "/submit") else self.identity
            self.assertEqual(parsed.hostname, urlsplit(expected).hostname)
            if path not in ("/submit", "/token"):
                self.assertIsNone(form)
            if path == "/.well-known/openid-configuration":
                return Response(200, None, json.dumps({
                    "authorization_endpoint": authorization or self.identity + "/authorize",
                    "token_endpoint": token or self.identity + "/token",
                }))
            if path == "/authorize":
                params = parse_qs(parsed.query)
                self.state = params["state"][0]
                self.assertEqual(params["redirect_uri"], [REDIRECT_URI])
                return Response(302, login or self.login + "/login", "")
            if path == "/login":
                target = action or self.login + "/submit?session=private-session&amp;tab=1"
                page = json.dumps({"pageId": "login", "loginAction": target})
                if escaped:
                    # \u0026amp; becomes & after decoding JSON and then HTML.
                    page = page.replace("/", r"\/").replace("&", r"\u0026")
                return Response(200, None, page)
            if path == "/submit":
                self.assertEqual(parsed.query, "session=private-session&tab=1")
                self.assertEqual(form["username"], self.auth.email)
                self.assertEqual(form["password"], self.auth.password)
                return Response(status, self.identity + "/sp/cb.openid", "")
            if path == "/sp/cb.openid" and resume:
                return Response(302, resume + "?" + RESUME_QUERY, "")
            if path == "/as/resume":
                self.assertEqual(parsed.query, RESUME_QUERY)
            if path in ("/sp/cb.openid", "/as/resume"):
                location = (callback or self.callback) + "?code=private-code"
                return Response(302, location + state_query.format(state=self.state), "")
            if path == "/token":
                self.assertEqual(form["code"], "private-code")
                self.assertEqual(form["redirect_uri"], REDIRECT_URI)
                return Response(200, None, '{"access_token":"test-token"}')
            self.fail("The client must never request the callback or an unknown URL.")

        with patch("polestar_bot.auth.Session") as session:
            session.return_value.request.side_effect = request
            return self.auth.access_token(force_login=True)

    def assert_rejected(self, last_path, code="auth_origin", **options):
        with self.assertRaises(BotError) as caught:
            self.sign_in(**options)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.paths[-1], last_path)
        self.assertNotIn("/token", self.paths)
        self.assertFalse(self.auth.cache.exists())
        for sensitive in (self.auth.email, self.auth.password, "://", "?code=", "state=",
                          "private-code", "private-session", "private-user", "private-query"):
            self.assertNotIn(sensitive, str(caught.exception))
        if "/authorize" in self.paths:
            self.assertNotIn(self.state, str(caught.exception))

    def test_mixed_case_and_default_https_ports(self):
        self.identity = "https://PolestarID.EU.Polestar.com:443"
        self.login = "https://AUTH.Polestar.com:443"
        self.callback = "https://WWW.Polestar.com:443/sign-in-callback"
        self.assertEqual(self.sign_in(), "test-token")
        self.assertEqual(self.paths, ["/.well-known/openid-configuration", "/authorize",
                                      "/login", "/submit", "/sp/cb.openid", "/token"])

    def test_json_escapes_before_html_entities(self):
        self.assertEqual(self.sign_in(escaped=True), "test-token")

    def test_origins_are_restricted_separately_at_each_step(self):
        discovery = "/.well-known/openid-configuration"
        for field, target, last_path in (
            ("token", self.login + "/token", discovery),
            ("token", HTTP_IDENTITY + "/token", discovery),
            ("authorization", HTTP_IDENTITY + "/authorize", discovery),
            ("authorization", "https://other.invalid/authorize", discovery),
            ("login", "https://auth.polestar.com.other.invalid/login", "/authorize"),
            ("login", "http://auth.polestar.com/login", "/authorize"),
            ("login", HTTP_IDENTITY + "/as/resume", "/authorize"),
            ("login", HTTP_CALLBACK, "/authorize"),
            ("action", self.identity + "/submit", "/login"),
            ("action", "https://private-user@auth.polestar.com/submit", "/login"),
            ("action", "https://auth.polestar.com:8443/submit", "/login"),
            ("action", "https://auth.polestar.com:bad/submit", "/login"),
            ("action", "http://auth.polestar.com/submit", "/login"),
            ("action", r"https://auth.polestar.com/submit\extra", "/login"),
        ):
            with self.subTest(field=field, target=target):
                self.assert_rejected(last_path, **{field: target + "?session=private-query"})

    def test_post_login_resume_only_uses_https_get(self):
        for port in ("", ":80", ":443"):
            with self.subTest(port=port):
                resume = HTTP_IDENTITY + port + "/as/resume"
                self.assertEqual(self.sign_in(resume=resume), "test-token")
                self.assertEqual(self.paths, ["/.well-known/openid-configuration", "/authorize",
                                              "/login", "/submit", "/sp/cb.openid",
                                              "/as/resume", "/token"])

    def test_post_login_http_callback_is_checked_without_fetching_it(self):
        self.assertEqual(self.sign_in(callback=HTTP_CALLBACK), "test-token")
        self.assertEqual(self.paths[-3:], ["/submit", "/sp/cb.openid", "/token"])

    def test_post_login_http_redirects_remain_restricted(self):
        for target in ("http://polestarid.eu.polestar.com.other.invalid/as/resume",
                       HTTP_IDENTITY + ":8080/as/resume",
                       "http://private-user@polestarid.eu.polestar.com/as/resume"):
            with self.subTest(resume=target):
                self.assert_rejected("/sp/cb.openid", resume=target)

    def test_callback_requires_exact_origin_path_and_single_matching_state(self):
        for target in (self.callback + "/extra", self.callback + "-other",
                       "https://other.invalid/sign-in-callback",
                       "https://www.polestar.com:8443/sign-in-callback",
                       HTTP_CALLBACK + "/extra", "http://other.invalid/sign-in-callback",
                       "http://private-user@www.polestar.com/sign-in-callback",
                       "http://www.polestar.com:8080/sign-in-callback"):
            with self.subTest(callback=target):
                self.assert_rejected("/sp/cb.openid", callback=target)
        for callback in (self.callback, HTTP_CALLBACK):
            for query in ("", "&state=wrong", "&state={state}&state={state}"):
                with self.subTest(callback=callback, state_query=query):
                    self.assert_rejected("/sp/cb.openid", "oauth_state", callback=callback,
                                         state_query=query)

    def test_post_is_never_replayed_on_redirect(self):
        for status in (307, 308):
            with self.subTest(status=status):
                self.assert_rejected("/submit", "form_redirect", status=status)
                self.assertEqual(self.paths.count("/submit"), 1)
