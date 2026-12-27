from ipaddress import ip_address
import json
from pathlib import Path
import re
from typing import NoReturn
from urllib.parse import urlsplit

from .errors import Error


# Dedicated workers use preinstalled adapters by their original basename.
# The pinned Buzz bridge uses that name to choose the prompt transport.
ADAPTERS = {"codex": "/usr/local/bin/codex-acp", "pi": "/usr/local/bin/pi-acp",
            "claude-code": "/usr/local/bin/claude-agent-acp"}
HARNESS_NAMES = {"goose": "Goose", "codex": "Codex", "pi": "Pi", "claude-code": "Claude Code"}


def require_goose(c):
    if c["harness"]["kind"] != "goose":
        raise Error("dedicated_required", "Use a dedicated account for this harness. Run doctor --account NAME before create.")


SENDER_MODES = ("owner-only", "allowlist", "anyone", "selected")
CONFIG_FIELDS = {"relay_url", "owner", "profile", "prompt_file", "provider", "harness"}
BRIDGE_DEFAULTS = {"session_policy": "channel", "memory_enabled": True}


def bridge_options(c):
    return {key: c.get(key, default) for key, default in BRIDGE_DEFAULTS.items()}


def valid_bridge_options(c):
    return (c.get("session_policy", "channel") in ("channel", "thread")
            and isinstance(c.get("memory_enabled", True), bool))


def record_options(doc, candidate):
    for key in (*BRIDGE_DEFAULTS, "sender_policy"):
        doc.pop(key, None)
        if key in candidate:
            doc[key] = candidate[key]
    # Keep the exact principal with the operator's selection for the check
    # against the dedicated account's definition on every explicit start.
    doc.pop("selected_owner", None)
    if sender_policy(candidate)["mode"] == "selected":
        doc["selected_owner"] = candidate["owner"]


def valid_sender_policy(policy, *, owner=None):
    if not isinstance(policy, dict) or set(policy) != {"mode", "allowlist"}:
        return False
    mode, keys = policy["mode"], policy["allowlist"]
    return (mode in SENDER_MODES and isinstance(keys, list) and len(keys) <= 128
            and (owner not in keys if mode == "selected" else bool(keys) == (mode == "allowlist"))
            and all(isinstance(key, str) and re.fullmatch("[0-9a-f]{64}", key) for key in keys)
            and len(set(keys)) == len(keys))


def sender_policy(c):
    return c.get("sender_policy", {"mode": "owner-only", "allowlist": []})


def sender_summary(c):
    policy = sender_policy(c)
    return {"mode": policy["mode"], "allowlist_count": len(policy["allowlist"])}


def matches_senders(doc, candidate):
    policy = sender_policy(candidate)
    return (sender_policy(doc) == policy and
            (policy["mode"] != "selected" or doc.get("selected_owner") == candidate["owner"]))


def require_sender_policy(c):
    if not valid_sender_policy(sender_policy(c), owner=c.get("owner")):
        raise Error("invalid_config", "Use an empty list with owner-only or anyone. For allowlist, supply "
                    "1–128 distinct 64-character lowercase hex public keys. For selected, supply 0–128 "
                    "distinct keys in the same format, leaving out the owner.")


def preserve_options(candidate, previous):
    # An older automation client can still replace the rest of the definition.
    for key, default in BRIDGE_DEFAULTS.items():
        value = candidate.get(key, previous.get(key, default))
        if value == default:
            candidate.pop(key, None)
        else:
            candidate[key] = value
    if "sender_policy" not in candidate and "sender_policy" in previous:
        candidate["sender_policy"] = previous["sender_policy"]
    # A replacement owner must not duplicate a retained selection.
    require_sender_policy(candidate)
    if sender_policy(candidate)["mode"] == "owner-only":
        # The default representation can be read by older workers on rollback.
        candidate.pop("sender_policy", None)
    return candidate


def invalid() -> NoReturn:
    raise Error("invalid_config", "Invalid configuration. Use the documented v1 schema, absolute file references and credential-free URLs; credentials belong in private harness state.")


def text(value, maxlen=4096, empty=False):
    return isinstance(value, str) and (empty or bool(value)) and len(value) <= maxlen and not any(ord(c) < 32 and c not in "\n\t" for c in value)


def absolute(value):
    return text(value, 4096) and Path(value).is_absolute() and "\n" not in value


def url(value, schemes):
    if not text(value, 2048):
        return False
    try:
        u = urlsplit(value)
        return u.scheme in schemes and bool(u.hostname) and not u.username and not u.password and not u.query and not u.fragment and u.port != 0
    except ValueError:
        return False


def validate_relay_transport(value):
    relay = urlsplit(value)
    if any(c.isspace() for c in value) or "\\" in value or relay.username is not None or relay.password is not None:
        invalid()
    if value.startswith("wss://"):
        return
    host = relay.hostname
    try:
        if value.startswith("ws://") and host and "%" not in host and ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise Error("invalid_config", "Use wss:// for the relay. ws:// is allowed only for a literal loopback IP address in local tests.")


def validate_profile(profile):
    if not isinstance(profile, dict) or set(profile) != {"name", "about", "avatar"}:
        invalid()
    avatar = profile["avatar"]
    if (not text(profile["name"], 100) or not text(profile["about"], 4096, True)
            or not (avatar == "" or url(avatar, ("https",)))):
        invalid()
    try:
        for value in profile.values():
            value.encode("utf-8")
    except UnicodeError:
        invalid()
    return profile


def validate(c):
    if not isinstance(c, dict) or set(c) - {"sender_policy", *BRIDGE_DEFAULTS} != CONFIG_FIELDS:
        invalid()
    if not valid_bridge_options(c):
        raise Error("invalid_config", "Use channel or thread for session_policy and a JSON boolean for memory_enabled.")
    require_sender_policy(c)
    if not url(c["relay_url"], ("ws", "wss")) or not isinstance(c["owner"], str) or not re.fullmatch("[0-9a-f]{64}", c["owner"]):
        invalid()
    validate_profile(c["profile"])
    h = c["harness"]
    if not isinstance(h, dict) or set(h) != {"kind", "command"} or not absolute(h["command"]):
        invalid()
    kind = h["kind"]
    if not isinstance(kind, str) or (kind != "goose" and ADAPTERS.get(kind) != h["command"]):
        invalid()
    if c["provider"] != {"kind": kind + "-managed"} or not absolute(c["prompt_file"]):
        invalid()
    return c


def validate_stored(c):
    """Recognize pre-release definitions only so they can be taken out of service."""
    p = c.get("provider") if isinstance(c, dict) else None
    if not isinstance(p, dict) or p.get("kind") not in ("goose-openai", "openai", "anthropic"):
        return validate(c)
    replacement = {**c, "provider": {"kind": "goose-managed"}}
    fields = {"kind", "model", "env_file"}
    if p["kind"] == "goose-openai":
        fields.add("command")
        if "harness" in c:
            invalid()
        replacement["harness"] = {"kind": "goose", "command": p.get("command")}
    if (set(p) != fields or not absolute(p["env_file"]) or not isinstance(p["model"], str) or
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", p["model"])):
        invalid()
    validate(replacement)
    return c


def current(c):
    return any(c["provider"] == {"kind": kind + "-managed"} for kind in HARNESS_NAMES)


def require_current(c):
    if not current(c):
        raise Error("obsolete_config", "This pre-release agent cannot run. Stop it, replace its definition with configure --config using the current schema, then run inference configure.")


def load(path):
    # Configuration contains references, never inline credentials.
    from .storage import _unique_keys, read_private
    try:
        raw = read_private(path)
    except Error:
        raise Error("invalid_config", "Cannot read --config. Use a regular file owned by the service user with mode 0600, and check the supplied path.") from None
    try:
        document = json.loads(raw, object_pairs_hook=_unique_keys)
    except (Error, ValueError, RecursionError):
        invalid()
    config = validate(document)
    validate_relay_transport(config["relay_url"])
    return config
