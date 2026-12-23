"""Read the adoption evidence directly from the selected relay on both legs."""
from hashlib import sha256
from http.client import HTTPException
from pathlib import Path
from secrets import token_hex
from subprocess import DEVNULL, PIPE, TimeoutExpired, run
import time
from urllib.parse import urlsplit
from uuid import UUID

from . import move, profile, recovery_reply, worker_payload
from .account_commands import CLEAN_ENV
from .account_deployment import digest
from .config import url, validate_relay_transport
from .errors import Error
from .identity import schnorr_verify, verify_full_grant


# This helper runs under the bound UID, even when the worker is held. It
# signs only a read of the configured relay. A target-supplied event pair
# could hide a second reply, so only the operator performs the HTTP request.
SIGN_QUERY = '''
import re
import time
from urllib.parse import urlsplit

BINDING, payload, relay, owner, agent, rule, nonce, created, grant_sha256 = json.load(sys.stdin)
require(Path(BINDING["home"]).is_dir())
assert_identity()
sys.path.insert(0, str(Path(payload) / "worker.pyz"))
from buzz_server import profile
from buzz_server.config import validate_relay_transport
from buzz_server.identity import public
from buzz_server.storage import Store, read_private

store = Store(Path(BINDING["data"]) / "state", create=False)
doc = store.load(BINDING["id"])
config = doc["config"]
require(doc["identity"] == agent and config["owner"] == owner and config["relay_url"] == relay
        and config["harness"]["kind"] == "pi")
if grant_sha256 is None:
    require("owner_auth" not in doc)
else:
    from buzz_server.identity import verify_full_grant
    require(verify_full_grant(doc["owner_auth"], agent, owner) == grant_sha256)
validate_relay_transport(relay)
require(type(created) is int and abs(int(time.time()) - created) <= 60 and re.fullmatch("[0-9a-f]{32}", nonce))
require(type(rule["limit"]) is int and type(rule["kinds"][0]) is int)
if "#p" in rule:
    require(type(rule["since"]) is int and 0 < rule["since"] <= created
            and rule == {"kinds": [9], "authors": [owner], "#p": [agent], "since": rule["since"], "limit": 32})
elif "#e" in rule:
    parent, = rule["#e"]
    require(re.fullmatch("[0-9a-f]{64}", parent)
            and rule == {"kinds": [9], "authors": [agent], "#e": [parent], "limit": 2})
else:
    require(rule == {"kinds": [0], "authors": [agent], "limit": 32})
tags = profile.post_request(urlsplit(relay), "/query", [rule], nonce)[-1]
key_path = store.directory(BINDING["id"]) / "identity.key"
require(key_path.lstat().st_nlink == 1)
key = read_private(key_path, 64).decode("ascii")
require(public(key) == agent)
sys.stdout.write(profile.signed_event(key, agent, 27235, "", tags, created)["sig"])
'''

# The operator provides the installation path, never the target. The request
# is rebuilt here and post_signed compares its exact tags before sending.
FETCH = '''
import json
import sys
from urllib.parse import urlsplit

installation, relay, rule, proof = json.load(sys.stdin)
sys.path.insert(0, installation)
from buzz_server import profile
from buzz_server.config import validate_relay_transport

validate_relay_transport(relay)
request = profile.post_request(urlsplit(relay), "/query", [rule], dict(proof["tags"])["nonce"])
sys.stdout.buffer.write(profile.post_signed(request, proof, complete=True))
'''

INVALID = (Error, HTTPException, OSError, LookupError, ValueError, TypeError, RuntimeError, TimeoutExpired)
FIELDS = {"id", "pubkey", "kind", "created_at", "content", "tags", "sig"}


def _verified_id(author, created, kind, tags, content, signature):
    raw = sha256(profile.json_bytes([0, author, created, kind, tags, content])).digest()
    if not digest(signature, 128) or not schnorr_verify(bytes.fromhex(author), raw, bytes.fromhex(signature)):
        raise ValueError()
    return raw.hex()


def _fetch(relay, rule, proof):
    """Bound DNS, connection attempts and slow reads while the host lock is held."""
    installation = str(Path(__file__).absolute().parent.parent)
    data = profile.json_bytes([installation, relay, rule, proof])
    result = run(["/usr/bin/python3", "-IB", "-c", FETCH], cwd="/", env=CLEAN_ENV.copy(), umask=0o077,
                 input=data, stdout=PIPE, stderr=DEVNULL, timeout=15)
    if result.returncode or not isinstance(result.stdout, bytes) or len(result.stdout) > profile.RESPONSE_LIMIT:
        raise ValueError()
    return result.stdout


def _read(manager, config, identity, rule, grant_sha256):
    relay, owner = config["relay_url"], config["owner"]
    payload = manager.supervisor.payload
    if (payload is None or not url(relay, ("ws", "wss")) or not digest(owner, 64)
            or not digest(identity, 64) or identity == owner):
        raise ValueError()
    validate_relay_transport(relay)
    manager.deployment.guard(None)
    manager.deployment.validate(manager.supervisor)

    nonce, created = token_hex(16), int(time.time())
    tags = profile.post_request(urlsplit(relay), "/query", [rule], nonce)[-1]
    request = [manager.binding.document(), str(payload), relay, owner, identity, rule, nonce, created, grant_sha256]
    raw = manager.commands.target(worker_payload.source("account_target") + SIGN_QUERY,
                                  input=profile.json_bytes(request))
    if not isinstance(raw, bytes) or len(raw) != 128:
        raise ValueError()
    signature = raw.decode("ascii")
    event_id = _verified_id(identity, created, 27235, tags, "", signature)
    proof = {"id": event_id, "pubkey": identity, "kind": 27235, "created_at": created,
             "content": "", "tags": tags, "sig": signature}
    raw = _fetch(relay, rule, proof)
    events = move.load(raw.decode("utf-8"))
    # A full page cannot establish uniqueness. In particular, never select
    # one matching reply from a thread containing errors or other replies.
    if (not isinstance(events, list) or not 0 < len(events) < rule["limit"]
            or not all(isinstance(event, dict) and set(event) == FIELDS for event in events)):
        raise ValueError()
    return events


def _check_grant(tags, identity, owner, grant_sha256):
    """Verify relay evidence independently of the target account's signing helper."""
    if grant_sha256 is None:
        if tags != []:
            raise ValueError()
        return
    tag, = tags
    if verify_full_grant(tag, identity, owner) != grant_sha256:
        raise ValueError()


def check_profile(manager, config, identity, grant_sha256=None):
    """Require one unambiguous, signed latest profile with the approved authority."""
    try:
        events = _read(manager, config, identity, {"kinds": [0], "authors": [identity], "limit": 32}, grant_sha256)
        now = int(time.time())
        for event in events:
            created, content, tags = event["created_at"], event["content"], event["tags"]
            if (type(created) is not int or not 0 < created <= now or event["pubkey"] != identity
                    or type(event["kind"]) is not int or event["kind"] != 0 or not isinstance(content, str)
                    or not isinstance(tags, list)
                    or event["id"] != _verified_id(identity, created, 0, tags, content, event["sig"])):
                raise ValueError()
        latest = max(event["created_at"] for event in events)
        current, = [event for event in events if event["created_at"] == latest]
        _check_grant(current["tags"], identity, config["owner"], grant_sha256)
        # Older profiles can predate enrollment, but conflicting grants are ambiguous.
        if any(event["tags"] not in ([], current["tags"]) for event in events):
            raise ValueError()
        actual = move.load(current["content"])
        expected = config["profile"]
        if (not isinstance(actual, dict) or not isinstance(actual.pop("nip05", ""), str)
                or actual.get("is_agent") is not True or actual != {
                    "display_name": expected["name"], "picture": expected["avatar"],
                    "about": expected["about"], "is_agent": True}):
            raise ValueError()
        return current["id"]
    except INVALID:
        hint = ("Expect only the original full owner grant." if grant_sha256 is not None
                else "Expect a profile without tags.")
        raise Error("adoption_profile", "Could not verify one current signed profile on the expected relay. "
                    "Check relay access, the agent key and profile fields. " + hint) from None


def mention(challenge):
    return "Reply in this thread with only this code " + challenge


def verify(manager, config, identity, channel, challenge, since, grant_sha256=None):
    """Retain only the unique signed reply ID for this trial or return."""
    try:
        if (not isinstance(channel, str) or str(UUID(channel)) != channel or not UUID(channel).int
                or not digest(challenge, 24)
                or type(since) is not int or not 0 < since <= int(time.time())):
            raise ValueError()
        owner = config["owner"]
        requests = _read(manager, config, identity, {"kinds": [9], "authors": [owner], "#p": [identity],
                                                     "since": since, "limit": 32}, grant_sha256)
        request, = [event for event in requests if challenge in event["content"]]
        if (request["content"] != mention(challenge)
                or recovery_reply.signed_mention(request, owner, identity, since, int(time.time())) != channel
                or any(t[0] in {"e", "auth", "delegation"} for t in request["tags"])):
            raise ValueError()
        reply, = _read(manager, config, identity, {"kinds": [9], "authors": [identity],
                                                 "#e": [request["id"]], "limit": 2}, grant_sha256)
        recovery_reply.signed_reply(reply, identity, request, channel, int(time.time()))
        _check_grant([t for t in reply["tags"] if t[0] in {"auth", "delegation"}], identity, owner, grant_sha256)
        if (reply["content"] != challenge
                or [t for t in reply["tags"] if t[0] == "p"] not in ([], [["p", owner]])):
            raise ValueError()
        return reply["id"]
    except INVALID:
        hint = " Check that the reply carries the original full owner grant." if grant_sha256 is not None else ""
        raise Error("adoption_reply", "No unique signed reply verified. Check relay access and the expected channel. "
                    "Use the owner's exact request once in a new thread and wait for just the code. "
                    "Keep the other worker excluded. Investigate duplicates before retrying." + hint) from None
