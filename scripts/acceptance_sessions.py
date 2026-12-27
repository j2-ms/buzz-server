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
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acceptance_reply import TrialRelay, Store, atomic, identity, mention, profile, require, runtime, stage
from buzz_server import adoption_source


def observe_launch(stream, lines, ready):
    """Keep only the startup fields in memory. Discard all child diagnostics."""
    seen = set()
    with stream:
        while line := stream.readline(32768):
            for name in (adoption_source.START, adoption_source.OWNER, adoption_source.GRANT):
                if name.encode() in line and len(lines) < 8:
                    lines.append((str(time.monotonic_ns() // 1000), line.rstrip().decode("utf-8")))
                    seen.add(name)
                    if len(seen) == 3:
                        ready.set()


def check_launch(bridge, lines, started, agent, scope, enabled):
    """Real pinned executable, argv, environment and startup text. Synthetic journal envelope."""
    pid = str(bridge.pid)
    control = Path(f"/proc/{pid}/cgroup").read_text().strip().removeprefix("0::")
    state = {"MainPID": pid, "Id": "session-fixture.service", "InvocationID": secrets.token_hex(16),
             "ExecMainStartTimestampMonotonic": started, "ControlGroup": control}
    executable, options, complete = adoption_source.process(state)
    require(complete)
    fields = {"_SYSTEMD_UNIT": state["Id"], "_SYSTEMD_INVOCATION_ID": state["InvocationID"],
              "_PID": pid, "_EXE": executable, "_BOOT_ID": adoption_source.boot_id()}
    records = b"\n".join(json.dumps(dict(fields, MESSAGE=text, __MONOTONIC_TIMESTAMP=stamp)).encode()
                         for stamp, text in lines)
    with patch.object(adoption_source, "read", return_value=records):
        observed = adoption_source.startup(state, executable)
    summary = adoption_source.summary(observed[adoption_source.START])
    require(summary["identity"] == agent[1])
    launch = adoption_source.launch_settings(state, observed, summary, options, complete)
    require(launch["session_policy"] == scope and launch["memory_enabled"] is enabled)
    require(launch["harness"] == "goose" and launch["sender_policy"]["mode"] == "owner-only")
    require(launch["subscription"] == "mentions" and launch["grant"] == "full")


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
    started, lines, ready = str(time.monotonic_ns() // 1000), [], threading.Event()
    with subprocess.Popen(cmd, cwd=work, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as bridge:
        try:
            reader = threading.Thread(target=observe_launch, args=(bridge.stderr, lines, ready), daemon=True)
            reader.start()
            require(relay.ready.wait(10) and ready.wait(5))
            check_launch(bridge, lines, started, agent, scope, enabled)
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
                bridge.wait(timeout=5)
            reader.join(timeout=3)
    print(f"PASS observed {scope} sessions, injection {enabled}, explicit memory read and startup evidence", flush=True)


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
        lines = [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(error.__traceback__)
                 if f.filename in (__file__, adoption_source.__file__)]
        sys.exit(f"FAIL session trial ({type(error).__name__}, lines {lines}).")
