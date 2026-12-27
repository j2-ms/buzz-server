"""Single worker-only MCP tool for signed thread replies."""
from hashlib import sha256
import json
import os
import re
from subprocess import DEVNULL, run
import sys
import time
from urllib.parse import urlsplit
from uuid import UUID

from . import config, identity, profile
from .storage import read_private


TOOL = {
    "name": "reply",
    "description": "Post a signed Buzz reply in the incoming message's channel. Use its event ID.",
    "inputSchema": {"type": "object", "required": ["parent", "content"], "additionalProperties": False,
                    "properties": {"parent": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                                   "content": {"type": "string", "minLength": 1, "maxLength": 16384}}},
    "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
}


def check(value):
    if not value:
        raise ValueError()


def signed(events, kind):
    event, = events
    check(event["kind"] == kind and type(event["kind"]) is int and type(event["created_at"]) is int
          and isinstance(event["content"], str) and isinstance(event["tags"], list)
          and re.fullmatch("[a-f0-9]{64}", event["pubkey"]))
    data = [0, event["pubkey"], event["created_at"], kind, event["tags"], event["content"]]
    digest = sha256(profile.json_bytes(data)).digest()
    check(event["id"] == digest.hex() and identity.schnorr_verify(
        bytes.fromhex(event["pubkey"]), digest, bytes.fromhex(event["sig"])))
    return event


def shared_channel(query, channel):
    # Follow the pinned ACP gate. Unknown channels receive DM restrictions.
    events = query({"kinds": [39000], "#d": [channel]})
    if not events:
        return False
    tags = signed(events, 39000)["tags"]
    check([t[1] for t in tags if t and t[0] == "d"] == [channel])
    check(["archived", "true"] not in tags)
    # The first type is authoritative. Later t tags are only labels.
    declared = next((t[1] for t in tags if t and t[0] == "t"), None)
    if declared is None:
        return not any(t and t[0] == "hidden" for t in tags)
    return declared in ("stream", "private", "public")


def channel_for(parent, doc, key):
    c = doc["config"]
    relay = urlsplit(c["relay_url"])

    def query(rule):
        return profile.post(relay, "/query", [{**rule, "limit": 1}], key, doc["identity"])

    event = signed(query({"ids": [parent], "kinds": [9]}), 9)
    author = event["pubkey"]
    check(event["id"] == parent and author != doc["identity"])
    channel, = [t[1] for t in event["tags"] if t and t[0] == "h"]
    check(str(UUID(channel)) == channel)
    if author == c["owner"]:
        return channel
    policy = config.sender_policy(c)
    if policy["mode"] == "selected":
        # An unlisted sibling cannot become a reply target via owner proof.
        check(author in policy["allowlist"])
    if policy["mode"] == "anyone" or author in policy["allowlist"]:
        if shared_channel(query, channel):
            return channel
    metadata = signed(query({"authors": [author], "kinds": [0]}), 0)
    check(metadata["pubkey"] == author and json.loads(metadata["content"]).get("is_agent") is True)
    tag, = [t for t in metadata["tags"] if t and t[0] == "auth"]
    profile.verify_owner_tag(tag, author, c["owner"], max(metadata["created_at"], int(time.time())))
    return channel


def send(store, ident, binary, args):
    check(isinstance(args, dict) and set(args) == {"parent", "content"})
    parent, content = args["parent"], args["content"]
    check(re.fullmatch("[a-f0-9]{64}", parent) and config.text(content, 16384) and content.strip())
    doc = store.load(ident)
    c = doc["config"]
    check(doc["desired"] == "running" and c["harness"]["kind"] in ("codex", "claude-code"))
    config.require_current(c)
    config.validate_relay_transport(c["relay_url"])
    directory = store.directory(ident)
    key = read_private(directory / "identity.key", 64).decode("ascii")
    check(identity.public(key) == doc["identity"])
    channel = channel_for(parent, doc, key)
    check(store.load(ident) == doc)
    # The key stays out of arguments. Reply text travels on stdin.
    run([str(binary), "--relay", c["relay_url"], "messages", "send",
        "--channel", channel, "--reply-to", parent, "--content", "-"],
        input=content.encode(), env={"HOME": str(directory / "home"), "PATH": "/usr/bin:/bin",
                                     "LANG": "C.UTF-8", "BUZZ_PRIVATE_KEY": key, **profile.full_auth_env(doc)},
        timeout=20, check=True,
        stdout=DEVNULL, stderr=DEVNULL)


def serve(store, ident, binary):
    if os.getuid() == 0 or not binary.is_absolute():
        return 1
    while line := sys.stdin.buffer.readline(131073):
        if len(line) > 131072 or not line.endswith(b"\n"):
            return 1
        try:
            request = json.loads(line)
            check(isinstance(request, dict) and request.get("jsonrpc") == "2.0")
            if "id" not in request:
                continue
            check(type(request["id"]) in (int, str))
            method = request["method"]
            params = request.get("params", {})
            reply = {"jsonrpc": "2.0", "id": request["id"]}
            if method == "initialize":
                versions = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
                version = params.get("protocolVersion")
                reply["result"] = {"protocolVersion": version if version in versions else versions[-1],
                                   "capabilities": {"tools": {}}, "serverInfo": {"name": "buzz_thread", "version": "1"}}
            elif method == "ping":
                reply["result"] = {}
            elif method == "tools/list":
                reply["result"] = {"tools": [TOOL]}
            elif method == "tools/call" and params.get("name") == "reply":
                try:
                    send(store, ident, binary, params["arguments"])
                    text, failed = "Buzz CLI completed. Check the thread for delivery.", False
                except Exception:
                    text, failed = "Buzz reply unconfirmed. Check the thread before retrying.", True
                reply["result"] = {"content": [{"type": "text", "text": text}], "isError": failed}
            else:
                reply["error"] = {"code": -32601, "message": "Unknown method or tool"}
        except (ValueError, KeyError, AttributeError, TypeError, RecursionError):
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
        print(json.dumps(reply), flush=True)
    return 0
