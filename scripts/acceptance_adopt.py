#!/usr/bin/python3
"""Standalone Claude Code → adopted Pi → original Claude Code on one isolated relay.

Run after acceptance_harnesses.py --install. The host account, root filesystem,
systemd and offline transfer are fixtures. The CLI, target programs, deployed
worker, upstream bridges, adapters, model tool calls and signed events are real.
"""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import shlex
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
import acceptance_claude as claude
import acceptance_pi as pi
from acceptance_maintenance import LAUNCH
from acceptance_owner import proof
from acceptance_reply import TrialRelay, mention, require, stage
from buzz_server import account_process, accounts, adoption, adoption_reply, dependencies
from buzz_server import identity, move, profile, reply_tool, runtime
from buzz_server.account_commands import Commands
from buzz_server.storage import Store, atomic, private_dir, read_json, read_private, write_json
from test_account_cli import DedicatedCliTests


ID = "assistant"


class Ledger(list):
    """Model replaceable kind 0 profiles, preserving every signed message."""

    def append(self, event):
        if event["kind"] == 0:
            for prior in self:
                if prior["kind"] == 0 and prior["pubkey"] == event["pubkey"]:
                    require(prior["created_at"] < event["created_at"])
                    require(prior["content"] == event["content"] and prior["tags"] == event["tags"])
                    self.remove(prior)
                    break
        super().append(event)


def stop_group(child, *, managed=False):
    # Never expose the other copy if any member of this process group remains.
    if child.poll() is None:
        if managed:
            child.terminate()  # The worker supervises and reaps buzz-acp.
        else:
            os.killpg(child.pid, signal.SIGTERM)
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(child.pid, signal.SIGKILL)
        child.wait(timeout=5)
        raise
    deadline = time.monotonic() + 5
    while True:
        try:
            os.killpg(child.pid, 0)
        except ProcessLookupError:
            return
        require(time.monotonic() < deadline)
        time.sleep(0.1)


def readback(relay, owner, agent, event, challenge, grant):
    # The relay fixture verifies every signature again on this separate query.
    reply, = relay.readback(owner, {"kinds": [9], "authors": [agent], "#e": [event["id"]]})
    require(reply["content"] == challenge and reply["created_at"] >= event["created_at"])
    require([t for t in reply["tags"] if t[0] == "h"] == [["h", relay.channel]])
    require([t for t in reply["tags"] if t[0] == "e"] == [["e", event["id"], "", "reply"]])
    require([t for t in reply["tags"] if t[0] == "auth"] == [grant])
    profile.verify_owner_tag(grant, agent, owner[1], reply["created_at"])
    return reply["id"]


def standalone_reply(source):
    # Reuse the one-tool MCP protocol with this fixture's standalone metadata.
    # No CLI installation, managed state directory, binding or unit on the source.
    private_dir(source, create=False)
    info = read_json(source / "source.json")
    require(re.fullmatch(r"ws://127\.0\.0\.1:[1-9][0-9]{0,4}", info["relay_url"]))
    binary = source / "tools/buzz"
    require(binary.resolve(strict=True) == binary)
    require(sha256(binary.read_bytes()).hexdigest() == dependencies.PACKAGES[0]["member_sha256"]["buzz"])
    doc = {"identity": info["identity"], "owner_auth": info["owner_auth"], "desired": "running",
           "config": {**info, "harness": {"kind": "claude-code"}, "provider": {"kind": "claude-code-managed"}}}
    files = SimpleNamespace(load=lambda _: doc, directory=lambda _: source)
    return reply_tool.serve(files, ID, binary)


@contextmanager
def standalone(source, args, relay, owner, gateway, challenge, *, first=False):
    info = read_json(source / "source.json")
    tools = source / "tools"
    home, work = private_dir(source / "home"), private_dir(source / "work")
    settings = private_dir(home / ".claude")
    bins = args.stage / "node_modules/.bin"
    cli = args.stage / "node_modules/@anthropic-ai/claude-agent-sdk-linux-x64/claude"
    env = dict(PATH=f"{tools}:{args.node.parent}:{bins}:/usr/bin:/bin", HOME=str(home), LANG="C.UTF-8",
               CLAUDE_CODE_EXECUTABLE=str(cli), CLAUDE_CONFIG_DIR=str(settings), CLAUDE_AGENT_ACP_PROTOCOL="v1",
               DISABLE_AUTOUPDATER="1", ENABLE_TOOL_SEARCH="false", RUST_LOG="buzz_acp=info,pool::prompt=info",
               ANTHROPIC_BASE_URL=f"http://127.0.0.1:{gateway.server_port}", ANTHROPIC_AUTH_TOKEN=gateway.credential)
    if first:
        subprocess.run([cli, "mcp", "add", "--scope", "user", "buzz_thread", "--", "/usr/bin/python3", "-IB",
                        Path(__file__).resolve(), "--disposable", "--standalone-reply", source], cwd=work, env=env,
                       timeout=20, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        write_json(settings / "settings.json", {"permissions": {"allow": [claude.TOOL]}})
        atomic(source / "prompt.txt", b"Reply to the owner in the same Buzz thread with the requested code.")
    env["BUZZ_PRIVATE_KEY"] = read_private(source / "identity.key", 64).decode("ascii")
    env.update(profile.full_auth_env({"identity": info["identity"], "config": info, "owner_auth": info["owner_auth"]}))
    command = [tools / "buzz-acp", "--relay-url", info["relay_url"], "--agent-owner", info["owner"],
               "--agent-command", bins / "claude-agent-acp", "--agent-args", "",
               "--system-prompt-file", source / "prompt.txt", "--session-title", info["profile"]["name"],
               "--config", tools / "buzz-acp.toml", "--respond-to", info["sender_policy"]["mode"],
               "--permission-mode", "dont-ask"]
    relay.ready.clear()
    gateway.nonce = challenge
    gateway.received = gateway.tool_sent = gateway.tool_returned = gateway.tool_failed = False
    with (patch.object(claude, "REPLY", challenge), patch.object(claude, "CALL", "toolu_" + secrets.token_hex(8))):
        bridge = subprocess.Popen(command, cwd=work, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        finished, flags = threading.Event(), set()
        monitor = threading.Thread(target=claude.watch, args=(bridge.stderr, finished, flags), daemon=True)
        monitor.start()
        try:
            require(relay.ready.wait(15) and bridge.poll() is None)
            event = mention(tools, relay, owner, info["identity"], adoption_reply.mention(challenge))
            gateway.parent = event["id"]
            relay.deliver(event)
            if not (finished.wait(50) and "end_turn" in flags and bridge.poll() is None):
                print(f"Claude received={gateway.received}, tool returned={gateway.tool_returned}, "
                      f"unauthorized={gateway.unauthorized.is_set()}, rejected={gateway.rejected.is_set()}, "
                      f"observations={','.join(sorted(flags)) or 'none'}", flush=True)
                raise ValueError()
            require(gateway.received and gateway.tool_sent and gateway.tool_returned and not gateway.tool_failed)
            require(not gateway.unauthorized.is_set() and not gateway.rejected.is_set())
            yield readback(relay, owner, info["identity"], event, challenge, info["owner_auth"])
            require(bridge.poll() is None)
        finally:
            stop_group(bridge)
            monitor.join(timeout=2)


class Destination(DedicatedCliTests):
    """Substitute the system manager and account boundary, retaining real file and CLI operations."""

    def prepare(self, root, args, package, relay):
        self.root, self.args, self.relay = root, args, relay
        self.scratch = root / "system/worker-0"
        self.child = None
        self.home = private_dir(root / "destination")
        self.entry.pw_dir, self.entry.pw_uid, self.entry.pw_gid = str(self.home), os.getuid(), os.getgid()
        self.data = Path(self.bindings.expected(ID, self.entry).data)
        self.agent = self.data / "state/agents" / ID
        # Run as the same non-root fixture user on both sides. The manager
        # still checks the exact generated command, binding and transition order.
        for module in (accounts, move, adoption):
            self.enterContext(patch.object(module, "account", return_value=self.entry))
        self.enterContext(patch.object(Commands, "deployment_root", self.scratch.parent))
        self.enterContext(patch("buzz_server.pi.package_version", side_effect=lambda *spec: spec[-1]))
        self.enterContext(patch.object(runtime, "check_system_tool"))
        self.enterContext(patch.object(runtime, "node_version", return_value=runtime.read_node_version(args.node)))
        # Only Pi launchers are present on the destination's adapter path.
        self.bins = private_dir(self.home / "bin")
        for name in ("pi", "pi-acp"):
            (self.bins / name).symlink_to(args.stage / "node_modules/.bin" / name)
        for name in ("buzz", "buzz-acp"):
            shutil.copyfile(args.tools / name, self.store.root / "tools/bin" / name)
        # The unused Goose file is inert. Both real Buzz executables retain their repository pins.
        digest = sha256(b"goose").hexdigest()
        goose = {"name": "goose", "version": "v0.0.1", "sha256": digest, "members": {"goose": ("goose", 5)},
                 "member_sha256": {"goose": digest}}
        self.enterContext(patch.object(dependencies, "PACKAGES", (package, goose)))

    def stage_deployment(self, slot, files, *, prompt=False):
        require(slot == 0 and not prompt)
        for name, path in files.items():
            target = self.scratch / name
            atomic(target, path.read_bytes())
            target.chmod(0o700 if name in dependencies.NAMES else 0o600)
            self.deployment_files[target] = target.read_bytes()

    def clean(self, value):
        require(all(secret not in value for secret in self.secrets))

    def call(self, *args, **kwargs):
        result = super().call(*args, **kwargs)
        self.clean(json.dumps(result))
        return result

    def system_run(self, argv, **kwargs):
        self.clean(json.dumps(argv))
        if len(argv) < 3 or not argv[2].startswith("--user="):
            return super().system_run(argv, **kwargs)
        require(argv[:-1] == ["/usr/bin/sudo", "--non-interactive", f"--user=#{os.getuid()}",
                              f"--group=#{os.getgid()}", "--", "/usr/bin/env", "-i", "PATH=/usr/bin:/bin",
                              "LANG=C.UTF-8", "HOME=" + str(self.home), "/usr/bin/python3", "-I", "-c"])
        shim = """import os, pwd
from types import SimpleNamespace
pwd.getpwnam = lambda name: SimpleNamespace(pw_uid=os.getuid(),pw_gid=os.getgid(),pw_dir=os.environ['HOME'])
"""
        if self.scratch.exists():
            shim += ("import sys\nsys.path.insert(0, " + repr(str(self.scratch / "worker.pyz")) +
                     ")\nfrom buzz_server import runtime\nruntime.check_harness = lambda kind: None\n")
        kwargs["env"]["HOME"] = str(self.home)
        result = account_process.run(["/usr/bin/python3", "-IB", "-c", shim + argv[-1]], **kwargs)
        if getattr(self, "interrupt_import", False) and (self.agent / "identity.key").exists():
            self.interrupt_import = False
            require(result.returncode == 0)
            raise KeyboardInterrupt  # Lost acknowledgement after the key was published.
        return result

    def launch(self):
        require(not (self.root / "source").exists() and self.child is None and not self.model.enabled)
        unit = self.model.loaded_definition.decode()
        command, = [line.split("=:", 1)[1] for line in unit.splitlines() if line.startswith("ExecStart=")]
        require(command.split() == ["/usr/bin/python3", "-I", str(self.scratch / "worker.pyz"),
                                    str(self.data / "state"), ID, "local"])
        self.relay.ready.clear()
        self.child = subprocess.Popen(["/usr/bin/python3", "-IB", "-c", LAUNCH, self.args.node, self.bins,
                                       *command.split()[2:]], cwd="/", start_new_session=True,
                                      env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(self.home)},
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ready = self.agent / "ready.json"
        deadline = time.monotonic() + 20
        while not self.relay.ready.is_set() or not ready.exists():
            require(time.monotonic() < deadline and self.child.poll() is None)
            time.sleep(0.1)
        require(read_json(ready)["worker_pid"] == self.child.pid)
        self.model.overrides.update(InvocationID=secrets.token_hex(16), MainPID=str(self.child.pid))

    def stop_worker(self):
        if self.child is not None:
            stop_group(self.child, managed=True)
            require(self.child.returncode == 0)
            self.child = None
            self.model.overrides.clear()

    def control(self, operation):
        if operation == "stop":
            self.stop_worker()
        self.original_control(operation)
        if operation == "start":
            self.launch()
            if self.model.effects.count("start") == 1:
                raise KeyboardInterrupt  # The service was started, but its acknowledgement was lost.

    def turn(self, owner, key, model, challenge, *, silent=False):
        model.completed.clear()
        model.token, model.requests = challenge, 0
        event = mention(self.scratch, self.relay, owner, key, adoption_reply.mention(challenge))
        model.parent = event["id"]
        note = shlex.quote(str(self.agent / "work/reconciliation.txt"))
        with patch.object(pi, "REPLY", challenge):
            model.command = (f"printf 'trial work' > {note}" if silent
                             else pi.fixed_reply(self.scratch, self.relay, model.parent))
        self.relay.deliver(event)
        if not (model.completed.wait(45) and model.requests == 2 and not model.rejected.is_set()):
            print(f"Pi requests={model.requests}, rejected={model.rejected.is_set()}, "
                  f"worker alive={self.child.poll() is None}", flush=True)
            raise ValueError()
        require(self.child.poll() is None and not self.model.enabled)
        if silent:
            require(not self.relay.readback(owner, {"kinds": [9], "authors": [key], "#e": [event["id"]]}))
            return event
        return readback(self.relay, owner, key, event, challenge, self.grant)


def exercise(host, source, args, relay, owner, outsider, gateway, model):
    info = read_json(source / "source.json")
    key = info["identity"]
    host.grant = info["owner_auth"]
    agent_secret = read_private(source / "identity.key", 64).decode("ascii")
    host.secrets = (agent_secret, owner[0], gateway.credential, model.key, host.grant[3])
    neighbor_key, neighbor_pub = identity.generate()
    neighbor = {"version": 1, "id": "neighbor", "identity": neighbor_pub, "config": read_json(host.config),
                "revision": 1, "desired": "stopped"}
    atomic(host.store.directory("neighbor") / "identity.key", neighbor_key.encode())
    host.store.save(neighbor)
    config = {k: info[k] for k in ("owner", "relay_url", "profile", "sender_policy")}
    config.update(prompt_file=str(host.prompt), harness={"kind": "pi", "command": runtime.ADAPTERS["pi"]},
                  provider={"kind": "pi-managed"})
    write_json(host.config, config)
    inbox = host.home / ".buzz-server-adopt" / ID
    shutil.copyfile(source / "identity.key", private_dir(inbox) / "identity.key")
    write_json(inbox / "source.json", info)
    source.rename(host.root / "excluded")
    options = ("--account", "fixture", "--config", str(host.config), "--expect-identity", key, "--channel", relay.channel)

    def adopt(action, *flags, **kwargs):
        return host.call("adopt", action, ID, *flags, **kwargs)

    private = inbox / "identity.key"
    wrong, _ = identity.generate()
    host.secrets += (wrong,)
    atomic(private, wrong.encode())
    require(adopt("preview", *options, success=False)["code"] == "adoption_data")
    require(private.read_bytes() == wrong.encode() and not host.bindings.path(ID).exists())
    shutil.copyfile(host.root / "excluded/identity.key", private)
    for invalid in (proof(key, outsider, ""), proof(key, owner, "kind=0"), [*host.grant[:3], "0" * 128]):
        host.secrets += (invalid[3],)
        write_json(inbox / "source.json", {**info, "owner_auth": invalid})
        require(adopt("preview", *options, success=False)["code"] == "adoption_data")
        require(not host.bindings.path(ID).exists() and not host.data.exists())
    write_json(inbox / "source.json", info)
    atomic(host.data / "foreign", b"occupied")
    adopt("preview", *options, success=False)
    require((host.data / "foreign").read_bytes() == b"occupied" and not host.bindings.path(ID).exists())
    host.data.parent.parent.rename(host.root / "occupied")
    preview = adopt("preview", *options)
    require(preview["vacant"] and not preview["reserved"] and not host.data.exists() and not host.bindings.path(ID).exists())
    require(preview["identity"] == key and preview["owner"] == owner[1] and preview["source_harness"] == "claude-code")
    require(preview["sender_policy"] == {"mode": "owner-only", "allowlist_count": 0})
    require(preview["owner_grant"] == {"state": "permanent", "scope": "full"} and "trust_full_grant" in preview["required"])
    staging = ("stage", *options, "--approve", preview["approval"])
    adopt(*staging, success=False)
    require(not host.bindings.path(ID).exists() and not host.data.exists())
    print("PASS wrong key, owner, scope, signature, occupied target and missing trust refused before reservation", flush=True)
    host.interrupt_import = True
    require(adopt(*staging, "--trust-full-grant", success=False)["code"] == "interrupted")
    interrupted = adopt("status")
    require(interrupted["step"] == "importing" and not host.scratch.exists())
    require("stay reserved" in interrupted["next"] and "adopt resume" in interrupted["next"])
    keyfile = host.agent / "identity.key"
    seed = host.agent / "owner-auth.json"
    require(read_json(seed) == host.grant)
    original = keyfile.stat()
    require(adopt("resume")["step"] == "staged" and os.path.samestat(original, keyfile.stat()))
    doc = Store(host.data / "state", create=False).load(ID)
    require(doc["desired"] == "stopped" and doc["identity"] == key and not host.model.active and not host.model.enabled)
    require(doc["owner_auth"] == host.grant and not seed.exists())
    expected = {**config, "prompt_file": str(host.agent / "user-prompt.txt")}
    expected.pop("sender_policy")  # Owner-only is the canonical default.
    require(doc["config"] == expected and (host.agent / "user-prompt.txt").read_bytes() == host.prompt.read_bytes())
    require(keyfile.read_bytes() == (host.root / "excluded/identity.key").read_bytes())
    require(not (host.agent / "home/.claude").exists())
    settings = host.agent / "home/.pi/agent"
    require(not any((settings / name).exists() for name in ("auth.json", "models.json", "settings.json")))
    host.call("start", ID, success=False)
    adopt("start", "--access-ready", success=False)
    adopt("start", "--source-excluded", success=False)
    require("start" not in host.model.effects)
    pi.write_models_json(settings, model)
    print("PASS interrupted import resumed with the same key file, stopped Pi requires access and exclusion", flush=True)
    host.original_control = host.model.control
    host.model.control = host.control
    start = ("start", "--source-excluded", "--access-ready")
    require(adopt(*start, success=False)["code"] == "interrupted")
    pid = host.child.pid
    trial = adopt("resume")
    require(trial["step"] == "trial" and host.child.pid == pid and host.model.effects.count("start") == 1)
    # An unrelated channel member can publish, but the owner-only gate must
    # keep this message out of the model (which rejects any other challenge).
    denied = mention(host.scratch, relay, outsider, key, "Unlisted sender control")
    relay.deliver(denied)
    parent = host.turn(owner, key, model, trial["challenge"], silent=True)
    require(not relay.readback(owner, {"kinds": [9], "authors": [key], "#e": [denied["id"]]}))
    note = host.agent / "work/reconciliation.txt"
    require(adopt("finish", success=False)["code"] == "adoption_reply")
    require(not host.model.enabled and note.read_bytes() == b"trial work")
    # The real Buzz CLI can post the exact answer with the agent key alone.
    # Even a correctly signed, timely reply on this parent cannot qualify Pi.
    with patch.object(pi, "REPLY", trial["challenge"]):
        bare = shlex.split(pi.fixed_reply(host.scratch, relay, parent["id"]))
    subprocess.run(bare, cwd=host.home, env={"HOME": str(host.home), "BUZZ_PRIVATE_KEY": agent_secret},
                   check=True, timeout=10, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    answer, = relay.readback(owner, {"kinds": [9], "authors": [key], "#e": [parent["id"]]})
    require(answer["content"] == trial["challenge"] and not any(t[0] == "auth" for t in answer["tags"]))
    require(answer["created_at"] >= parent["created_at"] and ["h", relay.channel] in answer["tags"])
    require(adopt("finish", success=False)["code"] == "adoption_reply" and not host.model.enabled)
    host.call("stop", ID)
    require(host.child is None and not host.model.enabled)
    print("PASS interrupted start resumed once, silence and an unattested signed reply both refused", flush=True)
    retry = adopt(*start)
    require(retry["challenge"] != trial["challenge"])
    reply = host.turn(owner, key, model, retry["challenge"])
    result = adopt("finish")
    require(result["step"] == "complete" and result["reply_event"] == reply and host.model.enabled)
    require(f"~/.buzz-server-adopt/{ID}/identity.key" in result["next"])
    require(private.read_bytes() == keyfile.read_bytes() and not os.path.samestat(private.stat(), keyfile.stat()))
    # Simulate the custodian setting the transfer aside. Return verification
    # must work with the managed identity and grant, without the inbox.
    inbox.rename(host.home / "retained-transfer")
    print("PASS exactly one owner-attested Pi reply verified by CLI under original key, channel and parent", flush=True)
    adopt("rollback", "--destination-excluded", success=False)
    require(adopt("exclude")["step"] == "excluded")
    require(host.child is None and not host.model.active and not host.model.loaded and not host.model.enabled)
    host.call("start", ID, success=False)
    host.call("release", ID, success=False)
    adopt("rollback", success=False)
    rollback = adopt("rollback", "--destination-excluded")
    require(rollback["step"] == "returning" and rollback["challenge"] != retry["challenge"])
    adopt("verify-return", success=False)
    (host.root / "excluded").rename(source)
    with standalone(source, args, relay, owner, gateway, rollback["challenge"]) as returned:
        verified = adopt("verify-return")
        require(verified["step"] == "returned" and verified["reply_event"] == returned != reply)
    require(note.read_bytes() == b"trial work" and os.path.samestat(original, keyfile.stat()))
    host.call("release", ID, success=False)
    require(len(relay.readback(owner, {"kinds": [9], "authors": [key]})) == 4)
    require(not host.model.enabled and not host.model.loaded and host.model.effects.count("start") == 2)
    require(host.store.load("neighbor") == neighbor)
    for path in host.store.root.rglob("*"):
        if path.is_file() and host.store.root / "tools" not in path.parents:
            host.clean(path.read_bytes().decode("utf-8", errors="ignore"))
    host.acquire.assert_not_called()
    print("PASS excluded Pi, retained work, CLI verified an owner-attested return from the original Claude worker", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", required=True, action="store_true")
    parser.add_argument("--standalone-reply", type=Path, help=argparse.SUPPRESS)
    for field in ("stage", "tools", "node"):
        parser.add_argument("--" + field, type=Path)
    args = parser.parse_args()
    require(os.getuid() == os.geteuid() != 0 and {name for _, name in socket.if_nameindex()} == {"lo"})
    os.umask(0o077)
    if args.standalone_reply:
        return standalone_reply(args.standalone_reply)
    require(args.stage and args.tools and args.node)
    args.stage = args.stage.resolve(strict=True)
    args.node = args.node.absolute()
    require(args.stage.stat().st_uid == os.getuid() and not args.stage.stat().st_mode & 0o077)
    pi.acceptance_harnesses.verify(args.stage)
    agent, owner, outsider = identity.generate(), identity.generate(), identity.generate()
    with (tempfile.TemporaryDirectory(prefix="buzz-adopt-") as scratch, pi.serving(claude.Gateway(True)) as gateway,
          pi.serving(pi.Model()) as model,
          pi.serving(TrialRelay(Path(scratch), agent[1], owner[1], outsider[1])) as relay):
        relay.events = Ledger(relay.events)
        root = Path(scratch)
        source = private_dir(root / "source")
        stage(args.tools, source / "tools")
        (source / "tools/goose").unlink()
        info = {"version": 1, "bridge": "buzz-acp", "harness": "claude-code", "identity": agent[1],
                "relay_url": relay.url, "owner": owner[1], "profile": {"name": "Fixture agent", "about": "", "avatar": ""},
                "sender_policy": {"mode": "owner-only", "allowlist": []}, "owner_auth": proof(agent[1], owner, "")}
        write_json(source / "source.json", info)
        atomic(source / "identity.key", agent[0].encode())
        require(profile.publish_profile(relay.url, info["profile"], *agent, owner_tag=info["owner_auth"],
                                        principal=owner[1])["accepted"])
        with standalone(source, args, relay, owner, gateway, secrets.token_hex(12), first=True):
            require(not (root / "destination").exists())
        print("PASS standalone Claude Code replied once and its process group is empty", flush=True)
        package = dependencies.PACKAGES[0]
        host = Destination()
        try:
            host.setUp()
            host.prepare(root, args, package, relay)
            exercise(host, source, args, relay, owner, outsider, gateway, model)
        finally:
            try:
                if getattr(host, "child", None) is not None:
                    host.stop_worker()
            finally:
                host.doCleanups()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        frames = traceback.extract_tb(error.__traceback__)
        lines = ", ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames if f.filename.endswith(".py"))
        sys.exit(f"FAIL standalone adoption ({type(error).__name__}, {lines}).")
