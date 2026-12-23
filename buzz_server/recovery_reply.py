"""Verify a fresh, signed owner challenge and its Buzz thread reply."""
from hashlib import sha256
from pathlib import Path
import re
import time

from . import move, profile, worker_payload
from .config import url, validate_relay_transport
from .errors import Error
from .identity import schnorr_verify


# Append to the fixed target-UID account helper. The operator validates the
# selected deployment. An original, unversioned worker stays under its own UID.
# Neither a relay response nor the target account is trusted for verification.
QUERY = '''
import re
from urllib.parse import urlsplit

BINDING, payload, relay, owner, agent, challenge, since, charter = json.load(sys.stdin)
require(Path(BINDING["home"]).is_dir())
assert_identity()
data = Path(BINDING["data"])
worker = (Path(payload) if payload is not None else data) / "worker.pyz"
if payload is None:
    info = worker.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600 and worker.resolve() == worker)
sys.path.insert(0, str(worker))
from buzz_server import profile
from buzz_server.identity import public
from buzz_server.storage import Store, read_private

store = Store(data / "state", create=False)
doc = store.load(BINDING["id"])
if charter:
    from buzz_server.config import validate_relay_transport
    require(payload is not None and relay is None and doc["desired"] == "running")
    relay = doc["config"]["relay_url"]
    validate_relay_transport(relay)
require(doc["identity"] == agent and doc["config"]["owner"] == owner and doc["config"]["relay_url"] == relay)
key = read_private(store.directory(BINDING["id"]) / "identity.key", 64).decode("ascii")
require(public(key) == agent)

def query(author, tag, value):
    rule = {"kinds": [9], "authors": [author], tag: [value], "since": since, "limit": 32}
    events = profile.post(urlsplit(relay), "/query", [rule], key, agent)
    require(isinstance(events, list) and len(events) <= 32)
    return events

mentions = query(owner, "#p", agent)
if charter:
    # An ambiguous query is inconclusive. Never let relay ordering decide
    # whether a signed wrong answer closes the gate or a right one opens it.
    mention, = [event for event in mentions if event["content"] == "Charter check " + challenge]
else:
    mention = next(event for event in mentions if challenge in event["content"])
require(re.fullmatch("[0-9a-f]{64}", mention["id"]))
replies = query(agent, "#e", mention["id"])
if charter:
    reply, = replies
else:
    reply = next(event for event in replies if event["content"].strip() == challenge)
sys.stdout.buffer.write(profile.json_bytes([mention, reply]))
'''


def query_thread(lifecycle, relay, owner, agent, challenge, since, *, charter=False):
    """Read under the service UID. Only recovery supplies an operator-held relay URL."""
    if charter:
        if relay is not None or lifecycle.supervisor.payload is None:
            raise ValueError()
    elif not url(relay, ("ws", "wss")):
        raise ValueError()
    else:
        validate_relay_transport(relay)
    lifecycle.deployment.guard(None)
    lifecycle.deployment.validate(lifecycle.supervisor)
    payload = lifecycle.supervisor.payload
    request = [lifecycle.binding.document(), str(payload) if payload is not None else None,
               relay, owner, agent, challenge, since, charter]
    raw = lifecycle.commands.target(worker_payload.source("account_target") + QUERY,
                                    input=profile.json_bytes(request))
    if not isinstance(raw, bytes) or len(raw) > 65536:
        raise ValueError()
    return raw


def _channel(event, author, earliest, now):
    """Check the event independently and return its single signed channel."""
    if (not isinstance(event, dict) or event["pubkey"] != author
            or type(event["kind"]) is not int or event["kind"] != 9
            or type(event["created_at"]) is not int or not earliest <= event["created_at"] <= now
            or not isinstance(event["content"], str) or not event["content"].strip()
            or not isinstance(event["tags"], list)
            or not all(isinstance(t, list) and t and all(isinstance(s, str) for s in t) for t in event["tags"])
            or not re.fullmatch("[0-9a-f]{128}", event["sig"])):
        raise ValueError()
    fields = [0, author, event["created_at"], 9, event["tags"], event["content"]]
    digest = sha256(profile.json_bytes(fields)).digest()
    if event["id"] != digest.hex() or not schnorr_verify(bytes.fromhex(author), digest, bytes.fromhex(event["sig"])):
        raise ValueError()
    channel, = [tag for tag in event["tags"] if tag[0] == "h"]
    if len(channel) != 2 or not channel[1].strip():
        raise ValueError()
    return channel[1]


def signed_mention(mention, owner, identity, since, now):
    """Authenticate the parent before using its ID in another query."""
    channel = _channel(mention, owner, since, now)
    if [t for t in mention["tags"] if t[0] == "p"] != [["p", identity]]:
        raise ValueError()
    return channel


def signed_reply(reply, identity, mention, channel, now):
    if (_channel(reply, identity, mention["created_at"], now) != channel
            or [t for t in reply["tags"] if t[0] == "e"] != [["e", mention["id"], "", "reply"]]):
        raise ValueError()


def signed_thread(raw, owner, identity, since):
    """Validate the signed channel, participants, times and thread before checking behavior."""
    pair = move.load(raw.decode("utf-8"))
    if not isinstance(pair, list):
        raise ValueError()
    mention, reply = pair
    now = int(time.time())
    channel = signed_mention(mention, owner, identity, since, now)
    signed_reply(reply, identity, mention, channel, now)
    return mention, reply


def verify(lifecycle, config, identity, challenge, since, events=None):
    """Return only the reply ID. Neither path publishes events or changes state."""
    try:
        owner = config["owner"]
        if (not re.fullmatch("[0-9a-f]{64}", owner) or not re.fullmatch("[0-9a-f]{64}", identity)
                or owner == identity or not re.fullmatch("[0-9a-f]{24}", challenge)
                or type(since) is not int or not 0 < since <= int(time.time())):
            raise ValueError()
        raw = (move.private(Path(events), 256 * 1024) if events is not None else
               query_thread(lifecycle, config["relay_url"], owner, identity, challenge, since))
        mention, reply = signed_thread(raw, owner, identity, since)
        if not re.search(r"\b" + challenge + r"\b", mention["content"]) or reply["content"].strip() != challenge:
            raise ValueError()
        return reply["id"]
    except (Error, KeyError, OSError, ValueError, TypeError, RuntimeError):
        hint = ("Supply a private JSON file with the signed mention and reply, in that order."
                if events is not None else "Check relay access or supply the signed pair with --events.")
        raise Error("recovery_reply", "No verified reply yet. Have the owner mention this agent with the current "
                    "code and check that the reply contains only that code in the same thread. " + hint) from None
