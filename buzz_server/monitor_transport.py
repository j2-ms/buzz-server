"""Outbound monitor transport. A complete URL is a secret, including its host."""
from contextlib import closing, contextmanager
from http.client import HTTPSConnection, HTTPException
import json
import re
import signal
import ssl
from urllib.parse import parse_qsl, urlencode, urlsplit

from .errors import Error


class Deadline(Exception):
    pass


@contextmanager
def deadline(seconds):
    # The CLI owns the main thread. Limit a trickling response or multiple
    # address attempts. The systemd timeout also covers a stuck OS resolver.
    def expired(*_):
        raise Deadline()

    old = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def endpoint(url, kind):
    try:
        if not isinstance(url, str) or not re.fullmatch(r"[!-~]{1,4096}", url) or any(c in url for c in "\\#"):
            raise ValueError()
        parts = urlsplit(url)
        if (parts.scheme != "https" or not parts.hostname or parts.port == 0
                or parts.username is not None or parts.netloc.endswith(":")
                or "%" in parts.netloc or not parts.path.startswith("/")):
            raise ValueError()
        if kind == "kuma":
            # Accept the URL as copied from Kuma, replacing its example values.
            if not re.search(r"/api/push/[A-Za-z0-9_-]{1,256}$", parts.path):
                raise ValueError()
            if any(k not in {"status", "msg", "ping"} for k, _ in parse_qsl(
                    parts.query, keep_blank_values=True, strict_parsing=True, max_num_fields=3)):
                raise ValueError()
            parts = parts._replace(query="")
        return parts
    except ValueError:
        hint = "Kuma HTTPS Push URL ending in /api/push/TOKEN" if kind == "kuma" else "HTTPS webhook URL with a path"
        raise Error("monitor_endpoint", f"Use a {hint}. Omit user information, spaces and fragments.") from None


def deliver(url, kind, payload):
    """One bounded direct attempt. No proxy, redirect, cookie jar or error text."""
    parts = endpoint(url, kind)
    try:
        with deadline(4):
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_default_certs()
            with closing(HTTPSConnection(parts.hostname, parts.port or 443, timeout=3, context=context)) as connection:
                if kind == "kuma":
                    connection.request("GET", parts.path + "?" + urlencode(payload))
                else:
                    target = parts.path + ("?" + parts.query if parts.query else "")
                    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
                    connection.request("POST", target, body, {"Content-Type": "application/json"})
                with connection.getresponse() as response:
                    if not 200 <= response.status < 300:
                        return False
                    if kind == "webhook":
                        return True
                    raw = response.read(4097)
                    if len(raw) <= 4096:
                        ack = json.loads(raw)
                        return isinstance(ack, dict) and ack.get("ok") is True
    except (Deadline, OSError, HTTPException, ValueError, OverflowError, RecursionError):
        pass
    return False
