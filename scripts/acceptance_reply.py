#!/usr/bin/python3
"""Exercise pinned Buzz binaries against a loopback relay and synthetic ACP."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
import uuid

SOURCE = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(SOURCE), str(SOURCE / "tests")]
from buzz_server import dependencies, identity, profile, runtime
from buzz_server.storage import Store, atomic
from fixture_relay import Handler, Relay, frame


def require(condition):
    if not condition:
        raise ValueError()


def verify(event):
    fields = [0, event["pubkey"], event["created_at"], event["kind"], event["tags"], event["content"]]
    digest = hashlib.sha256(profile.json_bytes(fields)).digest()
    require(event["id"] == digest.hex())
    require(identity.schnorr_verify(bytes.fromhex(event["pubkey"]), digest, bytes.fromhex(event["sig"])))


def matches(event, rule):
    for name, values in rule.items():
        if name in ("ids", "authors", "kinds"):
            if event[{"ids": "id", "authors": "pubkey", "kinds": "kind"}[name]] not in values:
                return False
        elif name.startswith("#") and not any(tag[0] == name[1:] and tag[1] in values for tag in event["tags"]):
            return False
        elif name == "since" and event["created_at"] < values or name == "until" and event["created_at"] > values:
            return False
    return True


class Messages(Handler):
    """Store signed HTTP writes and expose the live channel subscription."""

    def subscribed(self, request):
        for rule in request[2:]:
            if self.server.channel in rule.get("#h", []) and 9 in rule.get("kinds", [9]):
                self.server.receiver = (self.wfile, request[1], rule)
                self.server.ready.set()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        require(0 < length <= 1048576)
        body = json.loads(self.rfile.read(length))
        if self.path == "/query" and isinstance(body, list):
            with self.server.guard:
                found = [e for e in reversed(self.server.events) if any(matches(e, f) for f in body)]
            self.reply(found)
        elif self.path == "/events" and isinstance(body, dict):
            verify(body)
            with self.server.guard:
                self.server.events.append(body)
            self.reply({"accepted": True, "message": "", "event_id": body["id"]})
        else:
            self.send_error(400)


class TrialRelay(Relay):
    def __init__(self, root, agent, principal, outsider, *, port=0):
        super().__init__(root, Messages, port=port)
        self.url = f"ws://127.0.0.1:{self.server_port}"
        self.channel = str(uuid.uuid4())
        self.ready = threading.Event()
        relay_key, relay_pub = identity.generate()
        now = int(time.time())
        self.metadata = profile.signed_event(relay_key, relay_pub, 39000, "",
            [["d", self.channel], ["name", "Fixture"], ["t", "stream"]], now)
        self.members = profile.signed_event(relay_key, relay_pub, 39002, "",
            [["d", self.channel], ["p", agent], ["p", principal], ["p", outsider]], now)
        self.events = [self.metadata, self.members]

    def handle_error(self, request, client_address):
        # Never emit connection data or tracebacks, even during shutdown.
        pass

    def deliver(self, event):
        stream, sub, rule = self.receiver
        require(matches(event, rule))
        stream.write(frame(["EVENT", sub, event]))
        stream.flush()

    def readback(self, signer, rule):
        events = profile.post(urlsplit(self.url), "/query", [rule], *signer)
        for event in events:
            verify(event)
        return events


def stage(source, tools):
    tools.mkdir()
    pins = next(p["member_sha256"] for p in dependencies.PACKAGES if p["name"] == "buzz")
    for name in ("buzz", "buzz-acp"):
        target = tools / name
        shutil.copyfile(source / name, target)
        with target.open("rb") as stream:
            require(hashlib.file_digest(stream, "sha256").hexdigest() == pins[name])
        target.chmod(0o700)
    shutil.copyfile(SOURCE / "tests/fixture_goose.py", tools / "fixture_goose.py")
    shutil.copyfile(SOURCE / "tests/fixture_reply.py", tools / "goose")
    (tools / "goose").chmod(0o700)
    (tools / "buzz-acp.toml").touch()


def mention(tools, relay, sender, agent, content, *, parent=None):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(relay.root), "LANG": "C.UTF-8",
           "BUZZ_PRIVATE_KEY": sender[0], "BUZZ_RELAY_URL": relay.url}
    result = subprocess.run([str(tools / "buzz"), "messages", "send", "--channel", relay.channel,
                             *(["--reply-to", parent] if parent else []),
                             "--mention", agent, "--content", content], cwd=relay.root, env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=10, check=True)
    event_id = json.loads(result.stdout)["event_id"]
    event, = relay.readback(sender, {"ids": [event_id]})
    require(event["pubkey"] == sender[1] and event["kind"] == 9 and event["content"] == content)
    require(["h", relay.channel] in event["tags"] and ["p", agent] in event["tags"])
    return event


def observe_gate(stream, outsider, denied):
    # The pinned bridge logs this decision. Discard everything except the
    # verdict for our known synthetic author. Never save raw runtime output.
    with stream:
        while line := stream.readline(8192):
            if b"inbound author gate" in line and b"dropping event" in line and outsider.encode() in line:
                denied.set()


def exercise(*args, **kwargs):
    turns = worker(*args, **kwargs)
    try:
        next(turns)
        return next(turns)
    finally:
        turns.close()


def worker(root, tools, relay, agent, owner, outsider, *, restored=None):
    if restored is None:
        store = Store(root / "state")
        directory = store.directory("trial")
        atomic(directory / "identity.key", agent[0].encode())
        atomic(directory / "user-prompt.txt", b"Synthetic loopback acceptance")
        definition = {"relay_url": relay.url, "owner": owner[1], "prompt_file": str(directory / "user-prompt.txt"),
                      "profile": {"name": "Fixture agent", "avatar": "", "about": ""},
                      "provider": {"kind": "goose-managed"},
                      "harness": {"kind": "goose", "command": str(tools / "goose")}}
        doc = {"id": "trial", "identity": agent[1], "config": definition}
    else:
        store, doc = restored
        definition = doc["config"]
        require(doc["identity"] == agent[1] and definition["owner"] == owner[1])
        require(doc["desired"] == "running" and definition["relay_url"] == relay.url)
    cmd, env, work = runtime.prepare(store, doc, tools=tools)
    home = Path(env["HOME"])
    tag = doc.get("owner_auth")
    if tag is None:
        conditions = f"kind=0&created_at<{int(time.time()) + 600}"
        proof = identity.schnorr_sign(owner[0], profile.owner_digest(agent[1], conditions))
        tag = ["auth", owner[1], conditions, proof.hex()]
    result = profile.publish_profile(relay.url, definition["profile"], *agent, owner_tag=tag, principal=owner[1])
    require(result["accepted"])
    metadata, = relay.readback(owner, {"kinds": [0], "authors": [agent[1]]})
    require(json.loads(metadata["content"])["is_agent"] is True and metadata["tags"] == [tag])
    profile.verify_owner_tag(metadata["tags"][0], agent[1], owner[1], metadata["created_at"])
    print("PASS signed agent profile and owner grant", flush=True)

    denied = threading.Event()
    env["RUST_LOG"] = "buzz_acp=info"
    bridge = subprocess.Popen(cmd, cwd=work, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        threading.Thread(target=observe_gate, args=(bridge.stderr, outsider[1], denied), daemon=True).start()
        require(relay.ready.wait(15) and bridge.poll() is None)
        print("PASS real bridge subscribed to fixture channel", flush=True)
        yield bridge
        rejected = mention(tools, relay, outsider, agent[1], "Denied fixture control")
        relay.deliver(rejected)
        require(denied.wait(10) and not (home / "turns").exists() and bridge.poll() is None)
        print("PASS unrelated member published and was denied before ACP", flush=True)
        token = secrets.token_hex(12)
        allowed = mention(tools, relay, owner, agent[1], "Owner fixture " + token)
        atomic(home / "expected", profile.json_bytes({"token": token, "channel": relay.channel,
                                                     "parent": allowed["id"], "relay": relay.url}))
        relay.deliver(allowed)
        end = time.monotonic() + 20
        while not (home / "replied").exists():
            require(bridge.poll() is None and time.monotonic() < end)
            time.sleep(0.1)
        require((home / "turns").read_text() == "turn\n")
        reply, = relay.readback(owner, {"kinds": [9], "authors": [agent[1]]})
        require(reply["content"] == "Signed fixture reply" and ["h", relay.channel] in reply["tags"])
        require([t for t in reply["tags"] if t[0] == "e"] == [["e", allowed["id"], "", "reply"]])
        require(bridge.poll() is None)
        events = [metadata, relay.metadata, relay.members, rejected, allowed, reply]
        for event in events:
            verify(event)
        print("PASS signed owner mention and agent reply in same channel and thread", flush=True)
        yield events
    finally:
        if bridge.poll() is None:
            bridge.terminate()
            try:
                bridge.wait(timeout=5)
            except subprocess.TimeoutExpired:
                bridge.kill()
                bridge.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", required=True, action="store_true")
    parser.add_argument("--tools", type=Path, required=True)
    parser.add_argument("--events", type=Path, help="Export only signed synthetic events to a new file")
    args = parser.parse_args()
    require(os.getuid() != 0)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="buzz-signed-reply-") as temp:
        root = Path(temp)
        tools = root / "tools"
        stage(args.tools, tools)
        print("PASS pinned Buzz tools verified", flush=True)
        agent, owner, outsider = identity.generate(), identity.generate(), identity.generate()
        with TrialRelay(root, agent[1], owner[1], outsider[1]) as relay:
            serving = threading.Thread(target=relay.serve_forever, daemon=True)
            serving.start()
            try:
                events = exercise(root, tools, relay, agent, owner, outsider)
            finally:
                relay.shutdown()
                serving.join(timeout=5)
        if args.events:
            with args.events.open("xb") as output:
                output.write(profile.json_bytes(events))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # A stage and line number are enough to debug without printing arguments.
        import traceback
        positions = [str(f.lineno) for f in traceback.extract_tb(error.__traceback__) if f.filename == __file__]
        sys.exit(f"FAIL signed reply qualification ({type(error).__name__}, lines {', '.join(positions)}).")
