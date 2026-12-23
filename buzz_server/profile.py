"""Publish self-signed agent metadata through the Buzz relay HTTP bridge."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection, HTTPSConnection
import json
from pathlib import Path
import re
from secrets import token_hex
import ssl
import time
from urllib.parse import quote, urlsplit

from .config import validate_relay_transport
from .errors import Error
from .identity import schnorr_sign, schnorr_verify


RESPONSE_LIMIT = 128 * 1024


def owner_digest(agent, conditions):
    return sha256(f"nostr:agent-auth:{agent}:{conditions}".encode()).digest()


def verified_owner_cutoff(tag, agent, principal):
    """Return the exclusive cutoff or None for a verified permanent profile grant."""
    if (isinstance(tag, list) and len(tag) == 4 and all(isinstance(item, str) for item in tag)
            and tag[0] == "auth" and tag[1] == principal != agent
            and re.fullmatch("[0-9a-f]{64}", principal) and re.fullmatch("[0-9a-f]{64}", agent)
            and re.fullmatch("[0-9a-f]{128}", tag[3])):
        limit = re.fullmatch(r"kind=0&created_at<([1-9][0-9]{0,9})", tag[2])
        if (tag[2] in ("", "kind=0") or (limit and int(limit[1]) <= 4294967295)) and schnorr_verify(
                bytes.fromhex(principal), owner_digest(agent, tag[2]), bytes.fromhex(tag[3])):
            return int(limit[1]) if limit else None
    raise Error("invalid_attestation", "Invalid owner signature, keys or grant scope. Request a new signature or clear enrollment while stopped.")


def verify_owner_tag(tag, agent, principal, created_at):
    """Enrollment and sender authorization always require a current grant."""
    cutoff = verified_owner_cutoff(tag, agent, principal)
    if cutoff is not None and created_at >= cutoff:
        raise Error("invalid_attestation", "The owner grant expired. Request a new signature.")
    return cutoff


def full_auth_env(doc):
    """Only a verified, unrestricted grant can accompany relay login and messages."""
    if "owner_auth" in doc:
        tag = doc["owner_auth"]
        verified_owner_cutoff(tag, doc["identity"], doc["config"]["owner"])
        if tag[2] == "":
            return {"BUZZ_AUTH_TAG": json.dumps(tag, separators=(",", ":"))}
    return {}


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def signed_event(key, pubkey, kind, content, tags, created_at):
    digest = sha256(json_bytes([0, pubkey, created_at, kind, tags, content])).digest()
    return {"id": digest.hex(), "pubkey": pubkey, "created_at": created_at, "kind": kind,
            "tags": tags, "content": content, "sig": schnorr_sign(key, digest).hex()}


def relay_tls_context():
    # Use OpenSSL's system roots without consulting SSL_CERT_* or SSLKEYLOGFILE.
    roots = ssl.get_default_verify_paths()
    cafile = roots.openssl_cafile if Path(roots.openssl_cafile).is_file() else None
    capath = roots.openssl_capath if Path(roots.openssl_capath).is_dir() else None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=cafile, capath=capath)
    return context


def post_request(relay, endpoint, value, nonce):
    """Bind a NIP-98 proof to the exact target, method, nonce and body."""
    secure = relay.scheme == "wss"
    scheme = "https" if secure else "http"
    default_port = 443 if secure else 80
    # An explicit port prevents http.client from splitting a bare IPv6 host.
    port = relay.port if relay.port is not None else default_port
    host = relay.hostname.encode("idna").decode("ascii")
    authority = f"[{host}]" if ":" in host else host
    if port != default_port:
        authority += f":{port}"
    path = quote(relay.path.rstrip("/") + endpoint, safe="/%:@!$&'()*+,;=")
    body = json_bytes(value)
    tags = [["u", f"{scheme}://{authority}{path}"], ["method", "POST"],
            ["nonce", nonce], ["payload", sha256(body).hexdigest()]]
    return secure, host, port, path, body, tags


def _complete_body(response):
    """Accept only a complete, unambiguous relay result for adoption."""
    headers = response.headers
    lengths = headers.get_all("Content-Length", [])
    transfers = headers.get_all("Transfer-Encoding", [])
    if response.status != 200 or headers.defects or "Content-Range" in headers:
        raise ValueError()
    if transfers:
        if lengths or len(transfers) != 1 or transfers[0].lower() != "chunked" or not response.chunked:
            raise ValueError()
        # http.client checks for a final zero chunk. A fixed output buffer
        # bounds decoding independently of the supplied chunk sizes.
        data = bytearray(RESPONSE_LIMIT + 1)
        size = response.readinto(data)
        if size > RESPONSE_LIMIT or not response.isclosed():
            raise ValueError()
        return bytes(data[:size])
    if len(lengths) != 1 or not re.fullmatch("[0-9]+", lengths[0]):
        raise ValueError()
    size = int(lengths[0])
    if size > RESPONSE_LIMIT or response.length != size:
        raise ValueError()
    data = response.read(size)
    if len(data) != size:
        raise ValueError()
    return data


def post_signed(request, proof, *, complete=False):
    """Send one signed request. Leave strict response decoding to the caller."""
    secure, host, port, path, body, tags = request
    if proof["tags"] != tags:
        raise ValueError()
    headers = {"Authorization": "Nostr " + b64encode(json_bytes(proof)).decode("ascii"),
               "Content-Type": "application/json"}
    connection = (HTTPSConnection(host, port, timeout=10, context=relay_tls_context())
                  if secure else HTTPConnection(host, port, timeout=10))
    # Direct requests never follow redirects or consult proxy settings.
    with closing(connection):
        connection.request("POST", path, body, headers)
        with connection.getresponse() as response:
            if complete:
                return _complete_body(response)
            if not 200 <= response.status < 300:
                raise ValueError("Profile request failed")
            payload = response.read(RESPONSE_LIMIT + 1)
    if len(payload) > RESPONSE_LIMIT:
        raise ValueError("Profile response exceeds limit")
    return payload


def post(relay, endpoint, value, key, pubkey):
    request = post_request(relay, endpoint, value, token_hex(16))
    proof = signed_event(key, pubkey, 27235, "", request[-1], int(time.time()))
    return json.loads(post_signed(request, proof))


def publish_profile(relay_url, profile, key, pubkey, *, owner_tag=None, principal=None):
    validate_relay_transport(relay_url)
    relay = urlsplit(relay_url)
    events = post(relay, "/query", [{"kinds": [0], "authors": [pubkey], "limit": 1}], key, pubkey)
    if not isinstance(events, list) or len(events) > 1:
        raise ValueError("Invalid profile query response")
    content = {"display_name": profile["name"], "about": profile["about"],
               "picture": profile["avatar"], "is_agent": True}
    created_at = int(time.time())
    if events:
        current = events[0]
        if (not isinstance(current, dict) or current.get("kind") != 0 or current.get("pubkey") != pubkey
                or type(current.get("created_at")) is not int or current["created_at"] > created_at):
            raise ValueError("Invalid current profile")
        try:
            current_content = json.loads(current["content"])
        except (KeyError, TypeError, ValueError):
            current_content = None
        # Preserve the optional field the previous Buzz CLI profile writer kept.
        if isinstance(current_content, dict) and isinstance(current_content.get("nip05"), str):
            content["nip05"] = current_content["nip05"]
        if current["created_at"] == created_at:
            # Kind 0 is replaceable. An edit must outrank the previous event.
            time.sleep(max(0, created_at + 1 - time.time()))
            created_at = int(time.time())
            if created_at <= current["created_at"]:
                raise ValueError("Profile clock did not advance")
    tags = []
    if owner_tag is not None:
        # Expiry alone omits the grant. Malformed or mismatched proof still
        # fails closed, even if it claims to have expired.
        cutoff = verified_owner_cutoff(owner_tag, pubkey, principal)
        if cutoff is None or created_at < cutoff:
            tags.append(owner_tag)
    event = signed_event(key, pubkey, 0, json_bytes(content).decode("utf-8"), tags, created_at)
    result = post(relay, "/events", event, key, pubkey)
    if isinstance(result, dict) and "event_id" in result and result["event_id"] != event["id"]:
        raise ValueError("Profile response refers to a different event")
    return result
