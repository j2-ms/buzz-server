"""Credential-free Iron CONNECT route shared with the dedicated worker."""
import base64
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import socket
import ssl
import stat
import time
from urllib.parse import urlsplit

from .errors import Error


DENIED = "buzz-server-deny.invalid"
INVALID = "Use an Iron CONNECT listener (http://IP:PORT), an HTTPS destination hostname and a root-owned public CA under /etc. See docs/iron.md."


def valid(route):
    if (not isinstance(route, dict) or set(route) != {"proxy", "destination", "ca", "sha256"}
            or not all(isinstance(v, str) and 0 < len(v) <= 255 for v in route.values())):
        return False
    try:
        url = urlsplit(route["proxy"])
        ip = ipaddress.ip_address(url.hostname or "")
        host = f"[{ip}]" if ip.version == 6 else str(ip)
        if (not url.port or "%" in host or ip.is_multicast or ip.is_unspecified
                or route["proxy"] != f"http://{host}:{url.port}"):
            return False
    except ValueError:
        return False
    ca = route["ca"]
    dest = route["destination"]
    return (dest != DENIED and len(dest) <= 253 and re.search("[a-z]", dest) is not None
            and all(re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in dest.split("."))
            and re.fullmatch(r"/etc/(?:[a-zA-Z0-9_-][a-zA-Z0-9_.-]*/)*[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", ca) is not None
            and re.fullmatch("[0-9a-f]{64}", route["sha256"]) is not None)


def valid_manifest(doc):
    if not isinstance(doc, dict):
        return False
    if "iron_observation" in doc:
        obs = doc["iron_observation"]
        if ("iron" not in doc or not isinstance(obs, dict) or set(obs) != {"observed_at", "invocation", "revision"}
                or type(obs["observed_at"]) is not int or not 0 < obs["observed_at"] <= 9999999999
                or type(obs["revision"]) is not int or obs["revision"] <= 0
                or not isinstance(obs["invocation"], str) or not re.fullmatch("[0-9a-f]{32}", obs["invocation"])
                or obs["invocation"] == "0" * 32):
            return False
    return (("iron_pending" not in doc or doc.get("phase") == "ready" and doc.get("desired") == "stopped")
            and all(doc.get("harness") == "pi" and valid(doc[key])
                    for key in ("iron", "iron_pending") if key in doc))


def encode(route):
    """One deterministic unit argument. No systemd escaping or specifiers."""
    if not valid(route):
        raise Error("iron_invalid", INVALID)
    raw = json.dumps(route, sort_keys=True, separators=(",", ":")).encode()
    return "iron-" + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode(argument):
    try:
        value = argument.removeprefix("iron-")
        route = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
        if encode(route) == argument:
            return route
    except (ValueError, RecursionError):
        pass
    raise Error("iron_invalid", INVALID)


def trust(ca):
    """Pin one public CA. Never import the proxy key or change system trust."""
    try:
        path = Path(ca)
        for parent in reversed(path.parents):
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_mode & 0o022:
                raise ValueError()
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o022
                or not info.st_mode & 0o004 or info.st_size > 16384):
            raise ValueError()
        data = path.read_bytes()
        if not re.fullmatch(rb"-----BEGIN CERTIFICATE-----\s+[a-zA-Z0-9+/=\s]+-----END CERTIFICATE-----\s*", data):
            raise ValueError()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=data.decode("ascii"))
        if context.cert_store_stats()["x509_ca"] != 1:
            raise ValueError()
        return context, hashlib.sha256(data).hexdigest()
    except (ValueError, OSError):
        raise Error("iron_trust", "Check the public Iron CA. Use one root-owned, readable PEM certificate under /etc with no links or writable directories.") from None


def require_runtime():
    from . import pi
    from .runtime import node_version
    # External packages can change without a worker upgrade. Refuse a
    # different HTTP client before accepting or using a protected route.
    for spec in pi.PACKAGES.values():
        pi.package_version(*spec)
    version = node_version()
    if not ((22, 21, 0) <= version < (23, 0, 0) or version >= (24, 5, 0)):
        raise Error("prerequisite_missing", "Use Node 22.21+ in the 22.x line or Node 24.5+ for Iron proxy support.")


def select(proxy, destination, ca):
    route = {"proxy": proxy, "destination": destination, "ca": ca, "sha256": "0" * 64}
    if not valid(route):
        raise Error("iron_invalid", INVALID)
    require_runtime()
    _, route["sha256"] = trust(ca)
    return route


def probe(proxy, host, context):
    """Only CONNECT and TLS. Never send an HTTP request to the provider."""
    address = urlsplit(proxy)
    deadline = time.monotonic() + 3
    with socket.create_connection((address.hostname, address.port), timeout=3) as stream:
        stream.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode("ascii"))
        headers = bytearray()
        while b"\r\n\r\n" not in headers:
            left = deadline - time.monotonic()
            if left <= 0 or len(headers) >= 8192:
                raise OSError()
            stream.settimeout(left)
            chunk = stream.recv(1024)
            if not chunk:
                raise OSError()
            headers.extend(chunk)
        expected = b"403" if context is None else b"200"
        if not re.fullmatch(rb"HTTP/1\.[01] " + expected + rb"( [ -~]*)?", headers.split(b"\r\n", 1)[0]):
            raise OSError()
        if context is not None:
            with context.wrap_socket(stream, server_hostname=host):
                pass


def environment(route, kind):
    if kind != "pi" or not valid(route):
        raise Error("iron_invalid", INVALID)
    require_runtime()
    context, digest = trust(route["ca"])
    if digest != route["sha256"]:
        raise Error("iron_trust", "The Iron CA changed. Check the certificate and reconnect the stopped agent.")
    try:
        probe(route["proxy"], DENIED, None)
        probe(route["proxy"], route["destination"], context)
    except OSError:
        raise Error("iron_unavailable", "Iron did not confirm the denied destination and trusted TLS tunnel. Check the proxy, rules and CA.") from None
    # Buzz uses Rust HTTP clients for relay queries. Their Linux trust
    # source is independent of the Node process that runs Pi.
    return {"HTTPS_PROXY": route["proxy"], "HTTP_PROXY": route["proxy"], "SSL_CERT_FILE": route["ca"],
            "NODE_USE_ENV_PROXY": "1", "NODE_EXTRA_CA_CERTS": route["ca"]}
