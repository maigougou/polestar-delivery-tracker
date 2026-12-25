"""Private dashboard and HTTPS management for self-hosted order monitoring."""
import base64
import hmac
import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .account import Account, session_config
from .config import DEFAULT_FILE
from .demo import preview
from .errors import BotError
from .monitor import verify_owner
from .responses import response_data
from .settings import Settings, SettingsError, effective
from .report import change_value, deadlines, delivery_dates, label, slot_text, suggestions, todos
from .storage import Store, from_stamp

ASSETS = Path(__file__).parent / "static"
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8"),
          "/car.png": ("car.png", "image/png")}


def public_change(when, change):
    path = change["path"]
    # Keep the automatic dashboard refresh separate from the private detail view.
    visible = re.fullmatch(
        r"state\.\w+|delivery\.(?:customerEarliestPossibleHandoverDate|estimatedDeliveryDate|"
        r"estimatedHandoverDate|latestDateToLockOrder|insuranceDeadline|registrationDeadline|"
        r"currentCommunicatedDeliveryTime|vehicleDepartedToFinalDeliveryPoint)|"
        r"(?:delivery\.)?handoverInformation\.(?:handoverDate|initialDateText)|"
        r"manufacturing\.(?:vehicleIdentificationNumber|vin)|"
        r"paymentDueDate|salesContractDeadline|acceptedHandover\.(?:startTime|endTime|timeZone)|"
        r"handoverBooking\.suggestedHandoverTimes\[\d+\]\.(?:start|end|timezone)", path)
    before = "Not provided" if change["kind"] == "added" else change_value(path, change["before"])
    after = "Removed" if change["kind"] == "removed" else change_value(path, change["after"])
    return {"time": when.isoformat(), "name": label(path), "path": path,
            "important": change["important"], "before": before if visible else None,
            "after": after if visible else None}


def dashboard(cfg, store, now, *, setup=False):
    demo = cfg is None
    connected = monitoring = False
    if demo:
        order, history = preview(now)
        last = now - timedelta(minutes=16)
        state = {"next_check": int(now.timestamp()) + 44 * 60}
    else:
        state = store.load()
        if setup:
            cfg = session_config(cfg, state)
            account = state.get("web_account", {})
            connected = bool(account.get("connected"))
            monitoring = connected and bool(account.get("monitoring")) and not state.get("blocked")
        verify_owner(cfg, state)
        cfg = effective(cfg, state)
        latest = store.latest(state) if not setup or connected else None
        order = latest["data"]["order"] if latest else {}
        last = from_stamp(state["latest"]).astimezone(cfg.zone) if latest else None
        history = store.history(now, 90 * 24) if not setup or connected else []
    flags = order.get("state") or {}
    estimate, earliest = delivery_dates(order)
    car = order.get("manufacturing") or {}
    dealer = order.get("dealerInformation") or {}
    accepted = order.get("acceptedHandover")
    events = [public_change(t, c) for t, changes in reversed(history) for c in changes]
    return {
        "setup": setup and not connected,
        "account": {"connected": connected, "monitoring": monitoring} if setup else None,
        "responses_available": bool(setup and connected and cfg.web_password),
        "demo": demo, "number": order["orderNumber"] if demo else cfg.number,
        "last": last.isoformat() if last else None,
        "stale": last is not None and now.timestamp() - last.timestamp() > 75 * 60,
        "zone": str(now.tzinfo), "daily": "08:00" if demo else cfg.daily,
        "daily_enabled": demo or cfg.daily_enabled, "telegram_ready": demo or cfg.telegram_ready,
        "next": state.get("next_check") if not setup or monitoring else None, "paused": bool(state.get("paused")),
        "blocked": bool(state.get("blocked")), "errors": list(state.get("problems", {}).values()),
        "pending": len(state.get("outbox", [])),
        "confirmed": bool(order.get("orderConfirmedAt") or flags.get("orderPlacedInVista")),
        "vin": car.get("vehicleIdentificationNumber") or car.get("vin") or order.get("vin"),
        "dealer": dealer.get("name"),
        "estimate": estimate or ("Temporarily unavailable" if "handover" in state.get("problems", {}) else None),
        "earliest": earliest,
        "accepted": slot_text(accepted) if isinstance(accepted, dict) and accepted.get("startTime") else None,
        "slots": [slot_text(item) for item in suggestions(order)],
        "limits": deadlines(order), "todos": todos(order, now),
        "flags": [{"key": k, "name": label("state." + k), "value": v if type(v) is bool else None}
                  for k, v in flags.items()],
        "changes": events,
    }


def valid_host(value):
    if not re.fullmatch(r"[a-zA-Z0-9.-]+(?::\d{1,5})?", value):
        return False
    host = value.split(":")[0].lower()
    if host == "localhost" or host.endswith(".local") or "." not in host:
        return True
    try:
        return ipaddress.IPv4Address(host).is_private
    except ValueError:
        return False


class Server(ThreadingHTTPServer):
    account = None
    tls = None

    def service_actions(self):
        if self.account and self.account.worker and not self.account.worker.is_alive():
            raise BotError("worker", "The order monitor stopped. Restart the container.")

    def finish_request(self, request, client_address):
        if self.tls:
            request.settimeout(10)
            with self.tls.wrap_socket(request, server_side=True) as secure:
                super().finish_request(secure, client_address)
                # The wrapper owns the descriptor. Mirror TCPServer.shutdown_request
                # here, including when rejecting a POST before reading its body.
                secure.shutdown(socket.SHUT_WR)
        else:
            super().finish_request(request, client_address)

    def handle_error(self, request, client_address):
        logging.warning("Dashboard connection closed unexpectedly.")


def make_server(cfg, store, address, *, managed=False, setup=False):
    settings = Settings(cfg, store, managed, setup) if cfg else None
    demo_time = datetime.now(ZoneInfo("America/Toronto")) if not cfg else None

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *args):
            pass

        def send_body(self, code, mime, body):
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store" if code != 200 or mime.startswith("application")
                             else "private, max-age=3600" if mime == "image/png" else "no-cache")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                                                       "base-uri 'none'; form-action 'none'; object-src 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Referrer-Policy", "same-origin")
            if code == 401:
                self.send_header("WWW-Authenticate", 'Basic realm="Polestar", charset="UTF-8"')
            self.end_headers()
            self.wfile.write(body)

        def json_response(self, status, data):
            self.send_body(status, "application/json; charset=utf-8",
                           json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"))

        def authorized(self):
            navigation = (self.command == "GET" and self.path == "/" and
                          self.headers.get("Sec-Fetch-Mode") == "navigate")
            if (not ipaddress.ip_address(self.client_address[0]).is_private
                    or not valid_host(self.headers.get("Host", ""))
                    or (self.headers.get("Sec-Fetch-Site") == "cross-site" and not navigation)):
                return self.json_response(403, {
                    "error": "Only same-origin requests from this host or its private network are allowed."
                })
            if cfg and cfg.web_password:
                expected = b"Basic " + base64.b64encode(("polestar:" + cfg.web_password).encode())
                if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), expected):
                    return self.json_response(401, {"error": "Sign in to the dashboard first."})
            return True

        def do_POST(self):
            if not self.authorized():
                return
            account_action = self.path.startswith("/api/account/") and self.server.account
            if not self.path.startswith("/api/settings") and not account_action:
                return self.json_response(405, {"error": "The order API is read-only."})
            if not settings or not cfg.web_password:
                return self.json_response(403, {"error": "Set WEB_PASSWORD before editing settings."})
            # Basic authentication may be attached by the browser implicitly.
            # Require JSON, a custom header and the exact browser origin as well.
            host = self.headers.get("Host")
            scheme = "https" if isinstance(self.connection, ssl.SSLSocket) else "http"
            if (self.headers.get("Origin") != f"{scheme}://{host}"
                    or self.headers.get("X-Polestar-Settings") != "1"
                    or self.headers.get_content_type() != "application/json"
                    or self.headers.get("Transfer-Encoding")):
                return self.json_response(403, {"error": "Submit settings from this dashboard."})
            if (account_action and scheme != "https" and not (
                    ipaddress.ip_address(self.client_address[0]).is_loopback and
                    host.split(":")[0] in ("localhost", "127.0.0.1"))):
                return self.json_response(403, {"error": "Use HTTPS to manage your Polestar account."})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096:
                    raise SettingsError("Invalid settings request size.", 413)
                body = json.loads(self.rfile.read(size).decode("utf-8"))
                state = store.load()
                verify_owner(session_config(cfg, state) if setup else cfg, state)
                if account_action:
                    result = self.server.account.post(self.path[len("/api/account/"):], body)
                else:
                    result = settings.post(self.path[len("/api/settings"):], body)
            except SettingsError as exc:
                return self.json_response(exc.status, {"error": exc.message})
            except BotError as exc:
                if account_action and exc.code == "auth_origin":
                    # A failed first login has no saved account or monitoring state.
                    # Keep only the safe validation stage, never request data or URLs.
                    logging.warning("Polestar URL validation failed for %s", exc.message.split(" (", 1)[0])
                return self.json_response(502, {"error": exc.message})
            except (ValueError, RecursionError):
                return self.json_response(400, {"error": "Invalid settings format."})
            except Exception as exc:
                logging.error("Dashboard action failed (%s).", type(exc).__name__)
                return self.json_response(500, {
                    "error": "Could not apply settings. Check the data directory permissions."
                })
            self.json_response(200, result)

        def do_GET(self):
            if not self.authorized():
                return
            path = urlsplit(self.path).path
            if path in STATIC:
                name, mime = STATIC[path]
                return self.send_body(200, mime, (ASSETS / name).read_bytes())
            if path == "/api/responses":
                local = (ipaddress.ip_address(self.client_address[0]).is_loopback and
                         self.headers.get("Host", "").split(":")[0] in ("localhost", "127.0.0.1"))
                if (not setup or not cfg or not cfg.web_password or
                        not (isinstance(self.connection, ssl.SSLSocket) or local) or
                        self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none")):
                    return self.json_response(403, {"error": "Sign in to the local dashboard over HTTPS."})
                try:
                    with store.lock("state"):
                        state = store.load()
                        if not state.get("web_account", {}).get("connected"):
                            return self.json_response(403, {"error": "Sign in to your Polestar account first."})
                        verify_owner(session_config(cfg, state), state)
                        result = response_data(store, state, datetime.now(cfg.zone))
                    return self.json_response(200, result)
                except (BotError, OSError, ValueError, TypeError, KeyError, RecursionError):
                    return self.json_response(503, {"error": "Could not read API data. Check your order again."})
            if path == "/api/settings" and settings:
                try:
                    state = store.load()
                    verify_owner(session_config(cfg, state) if setup else cfg, state)
                    return self.json_response(200, settings.get())
                except (BotError, OSError):
                    return self.json_response(503, {
                        "error": "Could not load notification settings. Check the configuration."
                    })
            if path != "/api/order":
                return self.send_body(404, "text/plain", b"Not found")
            try:
                data = dashboard(cfg, store, demo_time or datetime.now(cfg.zone), setup=setup)
                body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
            except Exception as exc:
                logging.error("Could not read delivery data (%s).", type(exc).__name__)
                return self.send_body(503, "application/json", b"{}")
            return self.send_body(200, "application/json; charset=utf-8", body)

    server = Server(address, Handler)
    if setup:
        try:
            server.account = Account(cfg, store, settings)
        except Exception:
            server.server_close()
            raise
    return server


def tls_context(directory):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.load_cert_chain(directory / "web.crt", directory / "web.key", password="")
    except OSError:
        raise BotError("tls", "Could not load the certificate or private key. Check that they match.") from None
    return context


def redirect_server(address, port):
    class Redirect(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *args):
            pass

        def do_GET(self):
            host = self.headers.get("Host", "")
            if not valid_host(host) or not ipaddress.ip_address(self.client_address[0]).is_private:
                return self.send_error(403)
            self.send_response(302)
            self.send_header("Location", f"https://{host.split(':')[0]}:{port}/")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_HEAD = do_GET

    return Server(address, Redirect)


def serve(cfg, lan=False, store=None, managed=False, setup=False, tls_dir=DEFAULT_FILE.parent):
    if cfg is not None and not cfg.web_password:
        raise BotError("config", "Set WEB_PASSWORD before starting the dashboard.")
    if cfg and store is None:
        store = Store(cfg.data_dir)
    address = ("0.0.0.0" if lan else "127.0.0.1", cfg.port if cfg and not lan else 8787)
    if setup:
        tls = tls_context(tls_dir)
        port = int(os.environ.get("POLESTAR_HTTPS_PORT", "8789"))
        with redirect_server(address, port) as redirect, \
                make_server(cfg, store, (address[0], 8789), managed=True, setup=True) as server:
            server.tls = tls
            threading.Thread(target=redirect.serve_forever, daemon=True).start()
            logging.info("HTTPS dashboard listening on port %d.", port)
            try:
                server.serve_forever()
            finally:
                redirect.shutdown()
        return
    with make_server(cfg, store, address, managed=managed, setup=setup) as server:
        logging.info("%s listening on port %d.", "Order dashboard" if cfg else "Demo dashboard", address[1])
        server.serve_forever()
