"""Interactive initialization for the container's private configuration volume."""
import getpass
import ipaddress
import os
import re
import ssl
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import DEFAULT_DIR, DEFAULT_FILE, load
from .errors import BotError
from .storage import atomic_write

NETWORKS = tuple(ipaddress.ip_network(net) for net in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.1/32"))


def private_ip(value):
    try:
        address = ipaddress.IPv4Address(value)
        if any(address in net for net in NETWORKS):
            return str(address)
    except ipaddress.AddressValueError:
        pass
    raise BotError("bind", "Use 127.0.0.1 or the server's private LAN IPv4 address.")


def new_config():
    print("Use the UUID and number of your own order. See docs/chrome.md for help.")
    try:
        order = str(UUID(input("Order UUID: ").strip()))
    except ValueError:
        raise BotError("order", "Invalid order UUID. Check the order page and retry.") from None
    number = input("Numeric order number: ").strip()
    if not re.fullmatch("[0-9]+", number):
        raise BotError("number", "Enter digits only for the order number.")
    zone = input("Time zone [America/Toronto]: ").strip() or "America/Toronto"
    try:
        if not re.fullmatch(r"[a-zA-Z0-9_+/-]+", zone):
            raise ValueError
        ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError):
        raise BotError("zone", "Enter an IANA time zone such as America/Toronto.") from None
    print("Create a separate dashboard password of at least 12 characters. Keep it in a password manager.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = getpass.getpass("New dashboard password (not your Polestar password): ")
        if not 12 <= len(password) <= 256 or not password.isascii() or not password.isprintable():
            raise BotError("password", "Use 12 to 256 printable ASCII characters.")
        if password != getpass.getpass("Confirm dashboard password: "):
            raise BotError("password", "The passwords do not match.")
    # load() removes exactly one pair of outer quotes, preserving internal
    # punctuation and spaces. This file is never evaluated as shell code.
    return (f"ORDER_ID={order}\nORDER_NUMBER={number}\nTZ={zone}\n"
            f'WEB_PASSWORD="{password}"\nDAILY_REPORT_TIME=08:00\n')


def certificate(folder, address):
    crt, key = folder / "web.crt", folder / "web.key"
    for item in (crt, key):
        if item.is_symlink() or (item.exists() and (not item.is_file() or
                item.stat().st_nlink != 1 or item.stat().st_mode & 0o077)):
            raise BotError("tls", "Certificate files must be private regular files.")
    if not crt.exists() and not key.exists():
        san = "DNS:localhost,IP:127.0.0.1"
        if address != "127.0.0.1":
            san += ",IP:" + address
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            tmp = Path(temp)
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-sha256",
                            "-days", "365", "-nodes", "-subj", "/CN=" + address, "-addext",
                            "subjectAltName=" + san, "-addext", "basicConstraints=critical,CA:FALSE",
                            "-addext", "extendedKeyUsage=serverAuth", "-keyout", str(tmp / key.name),
                            "-out", str(tmp / crt.name)], capture_output=True, check=True)
            for item in (key, crt):
                (tmp / item.name).chmod(0o600)
                (tmp / item.name).replace(item)
    if not key.is_file() or not crt.is_file():
        raise BotError("tls", "Incomplete certificate pair. See docs/deployment.md.")
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(crt, key, password="")
    subprocess.run(["openssl", "verify", "-partial_chain", "-trusted", str(crt),
                    "-purpose", "sslserver", "-verify_ip", address, str(crt)], check=True, capture_output=True)
    result = subprocess.run(["openssl", "x509", "-in", str(crt), "-noout", "-sha256",
                             "-fingerprint"], check=True, text=True, capture_output=True)
    print("Compare this certificate fingerprint in the browser before signing in.")
    print(result.stdout.strip())


def configure(path, address):
    address = private_ip(address)
    if path.parent.is_symlink() or path.parent.stat().st_mode & 0o077:
        raise BotError("dir", "The configuration volume must be private (0700).")
    if path.is_symlink():
        raise BotError("config", "The configuration file must not be a symlink.")
    if not path.exists():
        atomic_write(path, new_config())
    else:
        print("Keeping the existing configuration.")
    cfg = load(path, DEFAULT_DIR)
    if not cfg.web_password:
        raise BotError("config", "Set WEB_PASSWORD in the existing configuration.")
    certificate(path.parent, address)
    print("Dashboard username: polestar")


def main():
    os.umask(0o077)
    try:
        configure(DEFAULT_FILE, os.environ.get("BIND_IP", "127.0.0.1"))
    except BotError as error:
        print(error.message, file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        print("Setup cancelled. Use an interactive terminal.", file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError, ValueError):
        print("Check the private volume and TLS certificate. See docs/deployment.md.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
