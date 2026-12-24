"""Observe session IDs and core inclusion at the synthetic ACP boundary."""
import argparse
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acceptance_reply import TrialRelay, Store, atomic, identity, mention, profile, require, runtime, stage


def exercise(root, tools, relay, agent, owner, scope, enabled):
    store = Store(root / "state")
    directory = store.directory("trial")
    atomic(directory / "identity.key", agent[0].encode())
    atomic(directory / "prompt", b"Synthetic session trial")
    config = {"relay_url": relay.url, "owner": owner[1], "prompt_file": str(directory / "prompt"),
              "profile": {"name": "Fixture agent", "avatar": "", "about": ""},
              "provider": {"kind": "goose-managed"}, "harness": {"kind": "goose", "command": str(tools / "goose")},
              "session_policy": scope, "memory_enabled": enabled}
    proof = identity.schnorr_sign(owner[0], profile.owner_digest(agent[1], ""))
    doc = {"id": "trial", "identity": agent[1], "config": config,
           "owner_auth": ["auth", owner[1], "", proof.hex()]}
    cmd, env, work = runtime.prepare(store, doc, tools=tools)
    home = Path(env["HOME"])
    marker = secrets.token_hex(16)
    atomic(home / "observe-core", marker.encode())

    def memory(*args):
        return subprocess.run([str(tools / "buzz"), "--relay", relay.url, "mem", *args],
                              cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=10, check=True).stdout

    memory("set", "core", marker)
    observations = home / "observations"
    with subprocess.Popen(cmd, cwd=work, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as bridge:
        try:
            require(relay.ready.wait(10))
            for index in range(3):
                event = mention(tools, relay, owner, agent[1], f"Fixture turn {index}",
                                parent=first if index == 2 else None)
                if index == 0:
                    first = event["id"]
                relay.deliver(event)
                deadline = time.monotonic() + 10
                while not observations.exists() or observations.read_bytes().count(b"\n") <= index:
                    require(bridge.poll() is None and time.monotonic() < deadline)
                    time.sleep(0.05)
            (a, included), (b, second), (follow, _) = map(json.loads, observations.read_text().splitlines())
            require(a and b and (a != b) == (scope == "thread") and a == follow)
            require(included is enabled and (scope == "channel" or second is enabled))
            require(marker.encode() in memory("get", "core"))
        finally:
            bridge.terminate()
            try:
                bridge.wait(timeout=5)
            except subprocess.TimeoutExpired:
                bridge.kill()
    print(f"PASS {scope} sessions, injection {enabled}, explicit memory read", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", required=True, action="store_true")
    parser.add_argument("--tools", type=Path, required=True)
    args = parser.parse_args()
    require(os.getuid() != 0)
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as temp:
        tools = Path(temp) / "tools"
        stage(args.tools, tools)
        shutil.copyfile(tools / "fixture_goose.py", tools / "goose")
        for scope in ("thread", "channel"):
            for enabled in (True, False):
                root = Path(temp) / f"{scope}-{enabled}"
                root.mkdir()
                agent, owner = identity.generate(), identity.generate()
                with TrialRelay(root, agent[1], owner[1], identity.generate()[1]) as relay:
                    serving = threading.Thread(target=relay.serve_forever, daemon=True)
                    serving.start()
                    try:
                        exercise(root, tools, relay, agent, owner, scope, enabled)
                    finally:
                        relay.shutdown()
                        serving.join(timeout=5)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        import traceback
        lines = [f.lineno for f in traceback.extract_tb(error.__traceback__) if f.filename == __file__]
        sys.exit(f"FAIL session trial ({type(error).__name__}, lines {lines}).")
