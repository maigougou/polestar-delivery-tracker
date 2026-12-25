"""Polestar ID authorization code flow with PKCE. Store tokens only in the private data directory."""

import base64
import gzip
import hashlib
import html
import http.client
import json
import re
import secrets
import ssl
import time
import urllib.request
import zlib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from .errors import BotError
from .storage import atomic_write

CLIENT_ID = "l3oopkc_10"
REDIRECT_URI = "https://www.polestar.com/sign-in-callback"
SCOPE = "openid profile email customer:attributes"


@dataclass(frozen=True)
class Endpoints:
    # Tests supply loopback origins. Config, token files and redirects cannot grant trust.
    identity: str = "https://polestarid.eu.polestar.com"
    login: str = "https://auth.polestar.com"
    site: str = "https://www.polestar.com"
    api: str = "https://pc-api.polestar.com/eu-north-1/order2delivery/"


class _NoRedirect(urllib.request.HTTPErrorProcessor):
    def http_response(self, request, response):
        return response

    https_response = http_response


@dataclass(repr=False)
class Response:
    status: int
    location: str | None
    text: str

    def require_ok(self, stage: str) -> None:
        if self.status != 200:
            raise BotError(
                f"{stage}_http_{self.status}", f"{stage} failed (HTTP {self.status}).",
                transient=self.status in (408, 429) or self.status >= 500,
            )

    def json_object(self, stage: str) -> dict:
        try:
            data = json.loads(self.text)
            if isinstance(data, dict):
                return data
        except (ValueError, RecursionError):
            pass
        raise BotError(f"{stage}_json", f"{stage} returned invalid JSON (HTTP {self.status}).")


class Session:
    """Keep cookies and handle redirects explicitly. Omit URLs, forms and raw responses from errors."""

    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(), _NoRedirect()
        )

    def request(self, url: str, stage: str, *, form=None, body=None, headers=None) -> Response:
        if form is not None:
            body = urlencode(form).encode()
        fields = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept-Language": "en-CA,en;q=0.9",
            "Accept-Encoding": "gzip",
            **(headers or {}),
        }
        try:
            req = urllib.request.Request(url, data=body, headers=fields)
            with self.opener.open(req, timeout=30) as response:
                stream = response
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    stream = gzip.GzipFile(fileobj=response)
                raw = stream.read(16 * 1024 * 1024 + 1)
                if len(raw) > 16 * 1024 * 1024:
                    raise BotError("response_size", f"{stage} returned too much data.")
                return Response(response.status, response.headers.get("Location"),
                                raw.decode("utf-8", errors="replace"))
        except (OSError, http.client.HTTPException, EOFError, zlib.error) as exc:
            cause = getattr(exc, "reason", exc)
            if isinstance(cause, ssl.SSLCertVerificationError):
                raise BotError("tls_cert", f"{stage} failed TLS certificate verification. "
                               "Check the system clock and root certificates.") from None
            raise BotError(f"{stage}_network", f"{stage} failed with a network error ({type(cause).__name__}).",
                           transient=True) from None
        except ValueError:
            raise BotError("request_invalid", f"{stage} failed because the request was malformed.") from None


def _origin_error(stage, reason):
    # Only the stage and a classified reason may reach the Web UI or Telegram.
    # Paths, query parameters and credentials must never be echoed here.
    return BotError("auth_origin", f"{stage} blocked ({reason}). No request was sent to that address.",
                    block_login=True)


def _address(url, stage, *, base=None):
    """Parse a URL before it can become an HTTP request, including relative Location values."""
    if (not isinstance(url, str) or not url or re.search(r"[\x00-\x20\x7f\\]", url)
            or url.startswith("///")):
        raise _origin_error(stage, "malformed URL")
    try:
        if base is not None:
            relative = urlsplit(url)
            if relative.scheme and not relative.netloc:
                raise ValueError
            url = urljoin(base, url)
        parts = urlsplit(url)
        port = parts.port
        if (not parts.hostname or parts.username is not None or parts.netloc.endswith(":")
                or not parts.netloc.isascii() or parts.scheme not in ("https", "http")
                or port == 0):
            raise ValueError
    except ValueError:
        raise _origin_error(stage, "invalid URL or port") from None
    # urlsplit lowercases scheme and hostname. Make :443 and an implicit
    # HTTPS port identical for comparison and for the HTTP cookie jar.
    host = parts.hostname
    default = 443 if parts.scheme == "https" else 80
    authority = host if port in (None, default) else f"{host}:{port}"
    return parts._replace(netloc=authority)


def _trusted(url: str, *origins: str, stage="Sign-in redirect", base=None) -> str:
    parts = _address(url, stage, base=base)
    for origin in origins:
        expected = _address(origin, stage)
        if (parts.scheme, parts.netloc) == (expected.scheme, expected.netloc):
            return parts.geturl()
    if parts.scheme != "https":
        reason = "HTTPS required"
    elif parts.port is not None:
        reason = "unexpected port"
    elif parts.hostname == urlsplit(REDIRECT_URI).hostname:
        reason = "unexpected callback path"
    elif re.fullmatch(r"(?:[a-z][a-z0-9-]{0,23}\.){0,3}polestar\.com", parts.hostname):
        # Display the hostname only. No suffix match ever grants trust.
        reason = "unapproved Polestar host " + parts.hostname
    else:
        reason = "unrecognized sign-in host"
    raise _origin_error(stage, reason)


def _manual_step() -> BotError:
    return BotError(
        "manual_login",
        "Sign in to Polestar ID in your browser to complete verification or review the terms.",
        block_login=True,
    )


class Auth:
    def __init__(self, email: str, password: str, data_dir: Path | None, endpoints: Endpoints):
        self.email = email
        self.password = password
        self.cache = data_dir / "tokens.json" if data_dir is not None else None
        self.endpoints = endpoints

    def _follow(self, session: Session, url: str, form=None) -> tuple[str, str | None]:
        """Return (callback URL, None) for the callback or (current URL, HTML) for a page."""
        submitted = form is not None
        callback = _address(REDIRECT_URI, "Polestar callback")
        for hop in range(16):
            phase = "after" if submitted else "before"
            stage = f"Sign-in step {hop + 1} {phase} form submission"
            target = _address(url, stage)
            if form is None and (target.scheme, target.netloc, target.path) == (
                    callback.scheme, callback.netloc, callback.path):
                return target.geturl(), None
            # The password can only go to the login server, never the issuer.
            if form is not None:
                url = _trusted(url, self.endpoints.login, stage="Polestar sign-in form")
            else:
                url = _trusted(url, self.endpoints.identity, self.endpoints.login, stage=stage)
            reply = session.request(url, "Polestar sign-in", form=form)
            if reply.status in (301, 302, 303, 307, 308) and reply.location:
                if form and reply.status in (307, 308):
                    raise BotError("form_redirect", "Redirect blocked to avoid resending credentials.")
                location = _address(reply.location, stage + " redirect", base=url)
                # A post-login Location can specify HTTP even though it arrived
                # over TLS. Never send an HTTP request or carry the form forward.
                # Only consider the HTTPS equivalent. The next iteration checks
                # the exact allowed origin or consumes the exact callback locally.
                if submitted and target.scheme == "https" and location.scheme == "http":
                    if location.port not in (None, 443):  # _address already normalized :80.
                        raise _origin_error(stage + " redirect", "unexpected port")
                    location = location._replace(scheme="https", netloc=location.hostname)
                url = location.geturl()
                form = None
                continue
            if submitted and re.search(r"Invalid (?:username|email) or password", reply.text, re.I):
                raise BotError("credentials", "Incorrect Polestar ID email or password. Check both and retry.",
                               block_login=True)
            pid = re.search(r'"pageId"\s*:\s*"([^"]+)"', reply.text)
            if (pid and pid[1] not in ("login", "login.ftl")) or (submitted and reply.status == 401):
                raise _manual_step()
            reply.require_ok("Polestar sign-in")
            return url, reply.text
        raise BotError("redirect_limit", "Too many redirects during Polestar sign-in.")

    def _authorize(self, session: Session, endpoint: str) -> dict:
        verifier = secrets.token_urlsafe(32)
        digest = hashlib.sha256(verifier.encode()).digest()
        state = secrets.token_urlsafe(24)
        params = {
            "client_id": CLIENT_ID, "redirect_uri": REDIRECT_URI, "scope": SCOPE,
            "response_type": "code", "response_mode": "query", "state": state,
            "code_challenge_method": "S256",
            "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
        }
        url, page = self._follow(session, endpoint + "?" + urlencode(params))
        if page is not None:
            match = re.search(r'"loginAction"\s*:\s*("(?:[^"\\]|\\.)*")', page)
            if not match:
                raise BotError("login_form", "Polestar sign-in form not found. The page may have changed.")
            try:
                raw = html.unescape(json.loads(match[1]))
            except ValueError:
                raise BotError("login_form", "Could not parse the Polestar sign-in form URL.") from None
            action = _trusted(raw, self.endpoints.login, base=url, stage="Polestar sign-in form")
            url, page = self._follow(session, action, {
                "username": self.email, "password": self.password, "credentialId": "",
            })
            if page is not None:
                # A changed page could indicate a bad password or an extra verification step.
                raise _manual_step()

        callback = parse_qs(urlsplit(url).query, keep_blank_values=True)
        if callback.get("state") != [state]:
            raise BotError("oauth_state", "Sign-in stopped. The callback state was missing or did not match.")
        codes = callback.get("code", [])
        if callback.get("error") or len(codes) != 1 or not codes[0]:
            raise _manual_step()
        return {"grant_type": "authorization_code", "client_id": CLIENT_ID,
                "code": codes[0], "redirect_uri": REDIRECT_URI, "code_verifier": verifier}

    def _save(self, reply: Response, old_refresh: str | None = None) -> str:
        reply.require_ok("Token request")
        data = reply.json_object("Token request")
        access = data.get("access_token")
        refresh = data.get("refresh_token") or old_refresh
        try:
            expires = time.time() + int(data.get("expires_in", 3600))
        except (TypeError, ValueError, OverflowError):
            raise BotError("token_expiry", "The token expiry is invalid.") from None
        if not isinstance(access, str) or not access or not isinstance(refresh, (str, type(None))):
            raise BotError("token_format", "Polestar returned an invalid token response.")
        if self.cache is not None:
            atomic_write(self.cache, json.dumps({
                "access_token": access, "refresh_token": refresh, "expires_at": expires,
            }))
        return access

    def access_token(self, *, force_login: bool = False, session_only: bool = False) -> str:
        tokens = {}
        if self.cache is not None and (not force_login or not self.password) and self.cache.exists():
            try:
                saved = json.loads(self.cache.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    tokens = saved
                access = tokens.get("access_token")
                if (not force_login and isinstance(access, str) and access
                        and float(tokens["expires_at"]) > time.time() + 120):
                    return access
            except (KeyError, ValueError, TypeError, OverflowError):
                pass  # A fresh sign-in can restore the damaged cache.

        refresh = tokens.get("refresh_token")
        expired = BotError("session_expired", "Your Polestar session expired. Sign in again under Account.",
                           block_login=True)
        if (session_only or not self.password) and not refresh:
            raise expired
        session = Session()
        origin = self.endpoints.identity
        response = session.request(origin + "/.well-known/openid-configuration", "Sign-in configuration request")
        response.require_ok("Sign-in configuration request")
        metadata = response.json_object("Sign-in configuration request")
        token_url = _trusted(metadata.get("token_endpoint"), origin, stage="Polestar token endpoint")
        if isinstance(refresh, str) and refresh:
            reply = session.request(token_url, "Token refresh", form={
                "grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": refresh,
            })
            # Sign in again only if the refresh token was rejected. The scheduler retries network errors.
            if reply.status not in (400, 401, 403):
                return self._save(reply, refresh)
        if session_only or not self.password:
            raise expired
        auth_url = _trusted(metadata.get("authorization_endpoint"), origin, stage="Polestar authorization endpoint")
        form = self._authorize(session, auth_url)
        return self._save(session.request(token_url, "Token request", form=form))
