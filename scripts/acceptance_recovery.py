#!/usr/bin/python3
"""Exercise a real Pi backup, session resume, signed readback and rollback.

Run with the acceptance_pi.py arguments on a loopback-only disposable runner.
Two private directories stand in for separate hosts. Both use the same real
unprivileged UID. The fixture simulates fencing, transfer and provider setup.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import pwd
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acceptance_pi as pi
import acceptance_iron as iron
from acceptance_reply import TrialRelay, mention, require
from buzz_server import accounts, identity, profile, recovery_data, recovery_reply, runtime, worker_payload
from buzz_server.account_lifecycle import Lifecycle
from buzz_server.errors import Error
from buzz_server.storage import Store, atomic, private_dir


PROMPT = "Reply to the fixture owner in the original thread."
ATTEMPT = secrets.token_hex(16)


class Host:
    """Run the production target program with only the NSS home substituted."""

    def __init__(self, home):
        self.home = private_dir(home)
        entry = SimpleNamespace(pw_name=pwd.getpwuid(os.getuid()).pw_name,
                                pw_uid=os.getuid(), pw_gid=os.getgid(), pw_dir=str(home))
        self.binding = accounts.binding_for(home / "operator", "trial", entry)
        self.data = Path(self.binding.data)
        self.agent = self.data / "state/agents/trial"
        self.backup = home / ".buzz-server-recovery" / ATTEMPT

    def target(self, program, *, input, stdin=None, terminal=False):
        require(stdin is None and not terminal)
        shim = """import os, pwd
lookup = pwd.getpwnam
def account(name):
    entry = lookup(name)
    return pwd.struct_passwd((*entry[:5], os.environ['HOME'], entry.pw_shell))
pwd.getpwnam = account
"""
        if getattr(self, "payload", None):
            # Only the fixture's host installation differs. The actual
            # staged adapters are exercised below with the same workspace.
            shim += ("import sys\nsys.path.insert(0, " + repr(str(self.payload / "worker.pyz")) +
                     ")\nfrom buzz_server import runtime\nruntime.check_harness = lambda kind: None\n")
        result = subprocess.run(["/usr/bin/python3", "-I", "-c", shim + program],
                                env={"HOME": str(self.home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                                cwd="/", input=input, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=30)
        if result.returncode:
            raise Error("account_command_failed", "Fixture target refused the operation.")
        return result.stdout

    def configure(self, key, config, *, payload=None):
        store = Store(self.data / "state")
        path = self.agent / "user-prompt.txt"
        # Query the local worker using the unversioned layout on each side.
        atomic(self.data / "worker.pyz", worker_payload.build())
        if payload is None:
            atomic(path, PROMPT.encode())
            store.save({"version": 1, "id": "trial", "identity": key, "desired": "stopped", "revision": 1,
                        "config": {**config, "prompt_file": str(path)}})
        else:
            atomic(payload / "worker.pyz", worker_payload.build())
            self.payload = payload
            manager = Lifecycle(Store(self.home / "operator"), self.binding)
            manager.commands = self
            manager.supervisor = SimpleNamespace(payload=payload)
            manager.apply({"version": 1, "id": "trial", "identity": key, "desired": "stopped",
                           "phase": "creating", "revision": 1, "harness": "pi"}, config, PROMPT)
            self.payload = None
        return store

    def inspect(self, operation, key, config=None, expected=None):
        details = {"config": config, "prompt": PROMPT, "revision": 1} if config else {}
        return recovery_data.inspect(self, operation, ATTEMPT, key, expected=expected, **details)


@contextmanager
def provider(args):
    if args.archive is None:
        with pi.serving(pi.Model()) as model:
            yield model, None
        return
    # A separate gateway, rule and disposable secret per phase. Each model
    # rejects the client placeholder. Only the current gateway can replace it.
    with (tempfile.TemporaryDirectory(prefix="provider-") as folder,
          patch("buzz_server.pi.package_version"),
          patch.object(runtime, "node_version", return_value=runtime.read_node_version(args.node)),
          iron.gateway(Path(folder), args) as (model, route, _, proxy, _),
          pi.serving(model)):
        yield model, route
        require(proxy.poll() is None and model.requests > 0 and not model.rejected.is_set())
        print("PASS Pi requests brokered with fresh Iron credentials", flush=True)


def prepare(store, tools, args, model, route):
    # Preserve the restored identity and actual private work and session paths.
    # The host-installed launchers alone come from the checked scratch packages.
    doc = store.load("trial")
    bins = args.stage / "node_modules/.bin"
    with (patch.dict(runtime.ADAPTERS, {"pi": str(bins / "pi-acp")}),
          patch.dict(runtime.LOGIN, {"pi": (str(bins / "pi"),)}),
          patch.object(runtime, "node_version", return_value=runtime.read_node_version(args.node)),
          patch.object(runtime, "check_system_tool")):
        cmd, env, work = runtime.prepare(store, doc, tools=tools, iron=route)
    env["PATH"] = f"{tools}:{args.node.parent}:{bins}:/usr/bin:/bin"
    env["RUST_LOG"] = "buzz_acp=info,pool::prompt=info"
    require(env["PI_OFFLINE"] == "1")
    pi.write_models_json(Path(env["PI_CODING_AGENT_DIR"]), model)
    if route:
        require(env["HTTPS_PROXY"] == route["proxy"] and model.key not in json.dumps(env))
        require(model.key not in (Path(env["PI_CODING_AGENT_DIR"]) / "models.json").read_text())
    return cmd, env, work


def session(store, tools, args, memory, note, *, resume):
    """Pi must supply history to the model and read a different token from disk."""
    ordinary = pi.next_chunk

    def respond(model, body):
        messages = body["messages"]
        if not resume:
            require(body["model"] == pi.MODEL and body["stream"] is True and not model.requests)
            require(messages[-1]["role"] == "user")
            model.requests += 1
            return {"role": "assistant", "content": memory}, "stop"
        if model.requests == 0:
            require(any(m["role"] == "assistant" and memory in json.dumps(m["content"])
                        for m in messages[:-1]))
        else:
            require(note in json.dumps(messages[-1]["content"]))
        return ordinary(model, body)

    with patch.object(pi, "next_chunk", respond), provider(args) as (model, route):
        _, env, work = prepare(store, tools, args, model, route)
        del env["BUZZ_PRIVATE_KEY"]
        model.command = "cat -- recovery-note.txt"
        model.token, model.parent = "Resume", "workspace"
        command = [env["PI_ACP_PI_COMMAND"], "--print", "--no-extensions"]
        if resume:
            command.append("--continue")
        else:
            atomic(work / "recovery-note.txt", note.encode())
        result = subprocess.run(command, env=env, cwd=work, timeout=35,
                                input=b"Resume workspace check." if resume else b"Remember the fixture.",
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode or not model.completed.wait(1) or model.rejected.is_set():
            print(f"Pi resume={resume} requests={model.requests} rejected={model.rejected.is_set()} "
                  f"completed={model.completed.is_set()} exit={result.returncode}", flush=True)
            raise ValueError()
        require(model.requests == (2 if resume else 1))
        path, = (Path(env["PI_CODING_AGENT_DIR"]) / "sessions").glob("*/*.jsonl")
        with path.open() as stream:
            header = json.loads(stream.readline())
        require(header["type"] == "session" and header["version"] == 3 and header["cwd"] == str(work))
        return header["id"]


def signed_reply(host, store, tools, args, relay, owner, agent):
    """Only one bridge runs. Close its entire process group before rollback."""
    lifecycle = Lifecycle(Store(host.home / "operator"), host.binding)
    lifecycle.commands = host
    config = store.load("trial")["config"]
    with provider(args) as (model, route):
        cmd, env, work = prepare(store, tools, args, model, route)
        bridge = subprocess.Popen(cmd, env=env, cwd=work, start_new_session=True,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        finished, flags = threading.Event(), set()
        monitor = threading.Thread(target=pi.watch, args=(bridge.stderr, finished, flags), daemon=True)
        monitor.start()
        try:
            require(relay.ready.wait(15) and bridge.poll() is None)
            since = int(time.time())
            model.token = secrets.token_hex(12)
            event = mention(tools, relay, owner, agent, "Reply in this thread with only this code: " + model.token)
            model.parent = event["id"]
            with patch.object(pi, "REPLY", model.token):
                model.command = pi.fixed_reply(tools, relay, model.parent)
            relay.deliver(event)
            require(finished.wait(45) and "end_turn" in flags and bridge.poll() is None)
            require(model.requests == 2 and not model.rejected.is_set())
            with patch.object(pi, "REPLY", model.token):
                reply = pi.read_reply(relay, owner, agent, model.parent)
            events = host.home / "operator/events.json"
            atomic(events, profile.json_bytes([event, reply]))
            for source in (events, None):
                verified = recovery_reply.verify(lifecycle, config, agent, model.token, since, events=source)
                require(verified == reply["id"])
            return reply["id"]
        finally:
            if bridge.poll() is None:
                bridge.terminate()
                try:
                    bridge.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(bridge.pid, signal.SIGKILL)
                    bridge.wait(timeout=5)
            monitor.join(timeout=2)
            deadline = time.monotonic() + 5
            while True:
                try:
                    os.killpg(bridge.pid, 0)
                except ProcessLookupError:
                    break
                require(time.monotonic() < deadline)
                time.sleep(0.1)


def trial(root, args):
    tools = root / "tools"
    pi.stage(args.tools, tools)
    (tools / "goose").unlink()
    private_key, key = identity.generate()
    owner, outsider = identity.generate(), identity.generate()[1]
    memory, note = secrets.token_hex(16), secrets.token_hex(16)
    source, target = Host(root / "original"), Host(root / "destination")
    with pi.serving(TrialRelay(root, key, owner[1], outsider)) as relay:
        config = {"relay_url": relay.url, "owner": owner[1], "prompt_file": str(root / "prompt.txt"),
                  "profile": {"name": "Fixture agent", "avatar": "", "about": ""},
                  "provider": {"kind": "pi-managed"},
                  "harness": {"kind": "pi", "command": runtime.ADAPTERS["pi"]}}
        atomic(source.agent / "identity.key", private_key.encode())
        original = source.configure(key, config)
        session_id = session(original, tools, args, memory, note, resume=False)
        print("PASS real Pi saved a private session and workspace", flush=True)

        preview = source.inspect("preview", key, config)
        require(preview["sessions"] == 1)
        report = source.inspect("backup", key, config)
        digest = report["digest"]
        require(report == preview)
        shutil.copytree(source.backup, target.backup)
        source.home.rename(root / "source-excluded")
        print("PASS transferred the agent backup and set the source aside", flush=True)

        transferred = target.backup / "work/recovery-note.txt"
        require(transferred.read_bytes() == note.encode())
        atomic(transferred, b"damaged")
        for operation in ("rehearse", "restore"):
            try:
                target.inspect(operation, key, expected=digest)
            except Error as error:
                require(error.code == "recovery_data" and not target.agent.exists())
            else:
                raise ValueError("Corrupt transfer accepted")
        atomic(transferred, note.encode())
        require(target.inspect("rehearse", key, expected=digest) == report and not target.agent.exists())
        # Lose the acknowledgement after publication. A retry must verify
        # the same key file in place, without replacing it or rerunning Pi.
        target.inspect("restore", key, expected=digest)
        restored_key = target.agent / "identity.key"
        published = restored_key.stat()
        require(target.inspect("restore", key, expected=digest) == report)
        require(os.path.samestat(published, restored_key.stat()))
        home = target.agent / "home/.pi/agent"
        require(not any((home / name).exists() for name in ("auth.json", "models.json", "settings.json")))
        restored = target.configure(key, config, payload=tools)
        target.inspect("verify", key, config, digest)
        require(restored.load("trial")["desired"] == "stopped" and not source.home.exists())
        print("PASS damaged transfer refused, interrupted restore verified in place without Pi authorization", flush=True)

        require(session(restored, tools, args, memory, note, resume=True) == session_id)
        print("PASS Pi resumed the same session, supplied its history and read the restored workspace", flush=True)
        destination_reply = signed_reply(target, restored, tools, args, relay, owner, key)
        print("PASS signed reply under the original identity, channel and parent by file and relay query", flush=True)

    # The bridge has exited. Hide the destination before exposing the source,
    # then issue a new signed challenge against a fresh relay on the same URL.
    target.home.rename(root / "destination-excluded")
    (root / "source-excluded").rename(source.home)
    require(not target.home.exists())
    source.inspect("verify", key, config, digest)
    with pi.serving(TrialRelay(root, key, owner[1], outsider, port=relay.server_port)) as rollback:
        require(signed_reply(source, original, tools, args, rollback, owner, key) != destination_reply)
    print("PASS offline destination, original source restored and fresh signed rollback reply", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    for field in ("stage", "tools", "node"):
        parser.add_argument("--" + field, type=Path, required=True)
    for field in ("archive", "ca", "key"):
        parser.add_argument("--" + field, type=Path)
    args = parser.parse_args()
    if not os.getuid() == os.geteuid() != 0 or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Use the disposable unprivileged account with PrivateNetwork=yes.")
    os.umask(0o077)
    if any((args.archive, args.ca, args.key)):
        require(all((args.archive, args.ca, args.key)))
        require(args.key.stat().st_uid == os.getuid() and not args.key.stat().st_mode & 0o077)
        args.iron_operation = "install"
    args.stage = args.stage.resolve(strict=True)
    require(args.stage.stat().st_uid == os.getuid() and not args.stage.stat().st_mode & 0o077)
    pi.acceptance_harnesses.verify(args.stage)
    with tempfile.TemporaryDirectory(prefix="buzz-recovery-") as temp:
        trial(Path(temp), args)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        frames = [str(f.lineno) for f in traceback.extract_tb(error.__traceback__) if f.filename == __file__]
        sys.exit(f"FAIL Pi recovery fixture ({type(error).__name__}, lines {','.join(frames)}).")
