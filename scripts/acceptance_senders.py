"""Signed, loopback-only pre-queue and ACP turn checks for selected senders."""
import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import queue
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acceptance_reply import Messages, TrialRelay, Store, atomic, identity, profile, require, runtime, stage, verify
from buzz_server import cli, config, terminal
from fixture_goose import check_closed, file_id


class SenderMessages(Messages):
    """Give the real bridge a loopback NIP-11 relay identity for workflow attribution."""
    def do_GET(self):
        if self.path in ("/", "/info") and self.headers.get("Upgrade", "").lower() != "websocket":
            self.reply({"self": self.server.relay_signer})
            return
        super().do_GET()


def sibling(keypair, owner):
    proof = identity.schnorr_sign(owner[0], profile.owner_digest(keypair[1], ""))
    tag = ["auth", owner[1], "", proof.hex()]
    event = profile.signed_event(*keypair, 0, '{"name":"Same name","is_agent":true}', [tag], int(time.time()))
    verify(event)
    profile.verify_owner_tag(tag, keypair[1], owner[1], event["created_at"])
    return event


def observe(stream, decisions):
    # Keep only a fixed disposition for each event. Never persist bridge logs,
    # identifiers, sender keys, message text, prompts or environment values.
    with stream:
        while line := stream.readline(8192):
            if b"authorized event matched no rule" in line:
                decisions.put("subscription")
            elif b"inbound author gate" in line and b"dropping event" in line:
                decisions.put("gate")
            elif b"admitted event" in line and b"resolved session scope" in line:
                decisions.put("admitted")
        decisions.put("exited")


@contextmanager
def running(store, doc, tools, relay):
    command, env, work = runtime.prepare(store, doc, tools=tools)
    env["RUST_LOG"] = "buzz_acp=debug"
    relay.ready.clear()
    home = Path(env["HOME"])
    selected = config.sender_policy(doc["config"])["mode"] == "selected"
    with runtime.bridge(command, doc["config"]) as argv:
        forbidden = [file_id(argv[0]), file_id(argv[-1])] if selected else []
        atomic(home / "observe-fds", json.dumps(forbidden).encode())
        child = subprocess.Popen(argv, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        decisions = queue.Queue()
        monitor = threading.Thread(target=observe, args=(child.stderr, decisions), daemon=True)
        monitor.start()
        try:
            require(relay.ready.wait(12) and child.poll() is None)
            check_closed(child.pid, forbidden)
            yield child, decisions, home
            require(child.poll() is None and decisions.empty())
            check_closed(child.pid, forbidden)
        finally:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
                raise
            monitor.join(timeout=3)


def count_turns(path):
    if not path.exists():
        return 0
    lines = path.read_bytes().splitlines()
    # The synthetic adapter records exactly one entry per session/prompt.
    # Its boolean proves the fresh marker reached that particular turn.
    require(all(json.loads(row)[1] is True for row in lines))
    return len(lines)


def reviewed(store, tools, selected):
    """Use only the guided CLI to change access. Reload the saved policy at every launch."""
    before = store.load("trial")
    previous = config.sender_policy(before["config"])
    if selected is None:
        require(previous["mode"] == "owner-only")
        return before
    policy = {"mode": "selected", "allowlist": selected}
    if previous == policy:
        return before  # Restart with no further edit.
    screen, summary = io.StringIO(), io.StringIO()
    state = {"ActiveState": "inactive", "UnitFileState": "disabled", "MainPID": "0", "ControlGroup": ""}
    args = ["--state-dir", str(store.root), "--unit-dir", str(store.root / "units")]
    with (patch.object(cli.Systemd, "check"), patch.object(cli.Systemd, "inspect", return_value=state),
          patch.object(cli.Systemd, "call", side_effect=AssertionError("unexpected service action")),
          patch.object(terminal, "interactive", return_value=True),
          patch.object(runtime.dependencies, "resolve", side_effect=lambda name, root: str(tools / name)),
          patch("builtins.input", return_value="selected"),
          patch.object(terminal, "_decision_line", return_value=b"yes\n"),
          patch.object(terminal, "_private_line", side_effect=[*selected, ""]),
          redirect_stdout(screen), redirect_stderr(screen)):
        require(cli.main([*args, "senders", "trial"]) == 0)
        require(cli.main([*args, "status", "trial", "--verbose"]) == 0)
        with redirect_stdout(summary):
            require(cli.main([*args, "--json", "status", "trial"]) == 0)
    report = json.loads(summary.getvalue())["data"]
    require(report["desired"] == "stopped" and report["configuration"]["sender_policy"] == {
        "mode": "selected", "allowlist_count": len(selected)})
    after = store.load("trial")
    require(after == {**before, "revision": before["revision"] + 1,
                      "config": {**before["config"], "sender_policy": policy}})
    require(not any(key in screen.getvalue() + summary.getvalue() for key in selected + previous["allowlist"]))
    return after


def exercise(store, tools, relay, people, selected, dm, relay_key):
    owner, coordinator, peer, outsider = people
    restricted = selected is not None
    doc = reviewed(store, tools, selected)
    with running(store, doc, tools, relay) as (child, decisions, home):
        observations = home / "observations"
        turns = count_turns(observations)
        parent = None
        # Also exercise a relay-signed workflow attributed to the operator.
        # The relay's own plain message must never inherit that authority.
        cases = [(owner, 9), (peer, 9), (coordinator, 9), (outsider, 9)]
        if restricted:
            cases.extend((peer, kind) for kind in (40003, 40007, 46010))
        cases.extend(((relay_key, "workflow"), (relay_key, 9), (owner, 9)))
        for author, kind in cases:
            marker = secrets.token_hex(16)
            atomic(home / "observe-core", marker.encode())
            tags = [["p", doc["identity"]], ["h", relay.channel]]
            if parent is not None:
                tags.append(["e", parent, "", "reply"])
            if kind == "workflow":
                tags.extend([["buzz:workflow", "true"], ["buzz:workflow-owner", owner[1]],
                             ["buzz:workflow-mention", doc["identity"]]])
            event = profile.signed_event(*author, 9 if kind == "workflow" else kind,
                                         "Synthetic request " + marker, tags, int(time.time()))
            verify(event)
            parent = parent or event["id"]
            relay.deliver(event)
            # Same-owner peers first pass the ordinary gate, even in DMs.
            # The opt-in subscription then decides on the verified event key.
            if author == relay_key and kind != "workflow":
                expected = "gate"
            elif author == outsider and (dm or not selected or author[1] not in selected):
                expected = "gate"
            elif restricted and author != owner and author[1] not in selected:
                expected = "subscription"
            else:
                expected = "admitted"
            decision = decisions.get(timeout=12)
            if decision != expected:
                print(f"Expected {expected}, observed {decision} for {kind}", flush=True)
                raise ValueError()
            if expected == "admitted":
                turns += 1
                end = time.monotonic() + 12
                while count_turns(observations) < turns:
                    require(child.poll() is None and time.monotonic() < end)
                    time.sleep(0.05)
            require(count_turns(observations) == turns and child.poll() is None)
        require(count_turns(observations) == turns)


def trial(root, tools, dm):
    agent = identity.generate()
    people = [identity.generate() for _ in range(4)]
    owner, coordinator, peer, outsider = people
    store = Store(root / "state")
    directory = store.directory("trial")
    atomic(directory / "identity.key", agent[0].encode())
    atomic(directory / "prompt", b"Synthetic author boundary trial")
    with TrialRelay(root, agent[1], owner[1], outsider[1]) as relay:
        relay_key = identity.generate()
        relay.relay_signer = relay_key[1]
        relay.RequestHandlerClass = SenderMessages
        kind = "dm" if dm else "stream"
        now = int(time.time())
        relay.metadata = profile.signed_event(*relay_key, 39000, "",
            [["d", relay.channel], ["name", "Fixture"], ["t", kind]], now)
        relay.members = profile.signed_event(*relay_key, 39002, "",
            [["d", relay.channel], *[["p", pair[1]] for pair in [agent, *people]]], now)
        relay.events = [relay.metadata, relay.members, sibling(coordinator, owner), sibling(peer, owner)]
        settings = {"relay_url": relay.url, "owner": owner[1], "prompt_file": str(directory / "prompt"),
                    "profile": {"name": "Same name", "about": "", "avatar": ""},
                    "provider": {"kind": "goose-managed"}, "session_policy": "thread",
                    "harness": {"kind": "goose", "command": str(tools / "goose")}}
        store.save({"id": "trial", "identity": agent[1], "config": settings,
                    "revision": 1, "version": 1, "desired": "stopped"})
        server = threading.Thread(target=relay.serve_forever, daemon=True)
        server.start()
        try:
            # Reach the final subscription rule with a real signed request.
            # A parser error or a truncated list must fail the trial.
            full = [identity.generate()[1] for _ in range(127)] + [coordinator[1]]
            for label, selected in (("usual peers", None), ("one peer", [coordinator[1]]),
                                    ("one peer after restart", [coordinator[1]]), ("no peers", []),
                                    ("no peers after restart", []), ("explicit unrelated key", [outsider[1]]),
                                    ("last of 128 selected keys", full)):
                exercise(store, tools, relay, people, selected, dm, relay_key)
                print(f"PASS {kind} · {label} · signed gate decisions and ACP turns", flush=True)
        finally:
            relay.shutdown()
            server.join(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", required=True, action="store_true")
    parser.add_argument("--tools", type=Path, required=True)
    args = parser.parse_args()
    require(os.getuid() != 0)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="buzz-senders-") as temp:
        tools = Path(temp) / "tools"
        stage(args.tools, tools)
        shutil.copyfile(tools / "fixture_goose.py", tools / "goose")
        for dm in (False, True):
            root = Path(temp) / ("direct" if dm else "stream")
            root.mkdir()
            trial(root, tools, dm)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        import traceback
        lines = [f.lineno for f in traceback.extract_tb(error.__traceback__) if f.filename == __file__]
        sys.exit(f"FAIL sender trial ({type(error).__name__}, lines {lines}).")
