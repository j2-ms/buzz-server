#!/usr/bin/python3
"""Prove a fresh Pi reply at each of two actual systemd guest boots.

Only for a disposable offline VM. The guest's unprivileged fixture service
prepares the state once, serves the loopback endpoints on each boot and
signals readiness. The independently enabled worker service runs the real
payload. No service management, account creation or reboot in this script.
"""
import argparse
import hashlib
import os
from pathlib import Path
import socket
import sys
import time
from types import SimpleNamespace
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acceptance_pi import Model, fixed_reply, read_reply, write_models_json
from acceptance_codex import serving
from acceptance_reply import TrialRelay, mention, require
from buzz_server import dependencies, identity, pi, runtime
from buzz_server.storage import Store, atomic, private_dir, read_json, write_json


ROOT = Path("/var/lib/buzz-trial")
TOOLS = Path("/opt/tools")
RELAY_PORT, MODEL_PORT = 18577, 18578


def tooling():
    expected = next(p["member_sha256"] for p in dependencies.PACKAGES if p["name"] == "buzz")
    for name, digest in expected.items():
        with (TOOLS / name).open("rb") as stream:
            require(hashlib.file_digest(stream, "sha256").hexdigest() == digest)
    with (TOOLS / "worker.pyz").open("rb") as stream:
        worker = hashlib.file_digest(stream, "sha256").hexdigest()
    report = pi.preflight()
    return {"worker_sha256": worker, **{k: report[k] for k in ("pi", "pi_acp", "node")}}


def prepare():
    if (ROOT / "fixture.json").exists():
        # Never replace a missing or mismatched key during the second boot.
        require(read_json(ROOT / "fixture.json")["tools"] == tooling())
        return
    require(not (ROOT / "state").exists())
    tools = tooling()
    store = Store(ROOT / "state")
    directory = store.directory("trial")
    agent, owner = identity.generate(), identity.generate()
    atomic(directory / "identity.key", agent[0].encode())
    atomic(directory / "user-prompt.txt", b"Reply to the fixture owner in the same thread using Buzz.")
    config = {"relay_url": f"ws://127.0.0.1:{RELAY_PORT}", "owner": owner[1],
              "prompt_file": str(directory / "user-prompt.txt"),
              "profile": {"name": "Fixture agent", "avatar": "", "about": ""},
              "provider": {"kind": "pi-managed"},
              "harness": {"kind": "pi", "command": runtime.ADAPTERS["pi"]}}
    store.save({"version": 1, "id": "trial", "identity": agent[1], "desired": "running",
                "config": config, "revision": 1})
    model = SimpleNamespace(server_port=MODEL_PORT, key=os.urandom(24).hex())
    write_models_json(directory / "home/.pi/agent", model)
    write_json(ROOT / "fixture.json", {"owner": owner, "agent": agent[1], "tools": tools, "key": model.key})
    print("PASS prepared private Pi fixture and checked external tools", flush=True)


def exercise():
    require(not (ROOT / "after.json").exists())
    previous = read_json(ROOT / "before.json") if (ROOT / "before.json").exists() else None
    boot = str(uuid.UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()))
    saved = read_json(ROOT / "fixture.json")
    agent, owner = saved["agent"], saved["owner"]
    require(saved["tools"] == tooling())
    require(Store(ROOT / "state").load("trial")["identity"] == agent)
    if previous is not None:
        require(previous["boot_id"] != boot and previous["agent"] == agent and previous["tools"] == saved["tools"])
    with (serving(TrialRelay(ROOT, agent, owner[1], identity.generate()[1], port=RELAY_PORT)) as relay,
          serving(Model(MODEL_PORT)) as model):
        model.key = saved["key"]
        runtime.notify_startup("loopback", ready=True)
        print("PASS loopback ready for the independently enabled worker", flush=True)
        require(relay.ready.wait(45))
        profile, = relay.readback(owner, {"kinds": [0], "authors": [agent]})
        require(profile["pubkey"] == agent and profile["kind"] == 0)
        event = mention(TOOLS, relay, owner, agent, "Disposable reboot trial " + model.token)
        model.parent = event["id"]
        model.command = fixed_reply(TOOLS, relay, model.parent)
        relay.deliver(event)
        print("PASS signed Pi owner mention delivered", flush=True)
        deadline = time.monotonic() + 90
        while not model.completed.wait(0.1):
            require(time.monotonic() < deadline and not model.rejected.is_set())
        require(model.requests == 2 and not model.rejected.is_set())
        reply = read_reply(relay, owner, agent, model.parent)
        if previous is not None:
            require(previous["mention"] != model.parent and previous["reply"] != reply["id"])
        phase = "before" if previous is None else "after"
        write_json(ROOT / (phase + ".json"),
                   {"boot_id": boot, "agent": agent, "tools": saved["tools"], "mention": model.parent,
                    "reply": reply["id"], "channel": relay.channel, "verified": True})
        print(f"PASS {phase} reboot, verified signed Pi reply in the same channel and thread "
              f"(boot {boot}, agent {agent[:12]}, reply {reply['id'][:12]})", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("phase", choices=("prepare", "exercise"))
    args = parser.parse_args()
    require(os.getuid() == os.geteuid() != 0 and {name for _, name in socket.if_nameindex()} == {"lo"})
    os.umask(0o077)
    private_dir(ROOT)
    if args.phase == "prepare":
        prepare()
    else:
        exercise()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        import traceback
        frames = [str(f.lineno) for f in traceback.extract_tb(error.__traceback__) if f.filename == __file__]
        sys.exit(f"FAIL Pi reboot fixture ({type(error).__name__}, lines {','.join(frames)}).")
