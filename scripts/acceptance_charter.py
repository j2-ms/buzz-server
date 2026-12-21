#!/usr/bin/python3
"""Apply one shared change across two roles and verify signed answers after rollback.

Run unprivileged on a disposable loopback-only runner. Synthetic managers
stand in for two dedicated accounts. The real bridge must deliver the selected
credential over ACP before the fixture can derive its expected answer.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acceptance_reply import TrialRelay, mention, require, stage
from acceptance_codex import serving
from buzz_server import charter_deployment, charter_proof, charter_sources, identity, profile, runtime, worker_payload
from buzz_server.account_commands import Commands
from buzz_server.errors import Error
from buzz_server.storage import Store, atomic, read_json, write_json
from test_account_cli import DedicatedCliTests


def revisions(root, owner):
    repo = root / "rules"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["/usr/bin/git", *args], cwd=repo, check=True, capture_output=True, timeout=10,
                              env={"PATH": "/usr/bin:/bin", "HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1",
                                   "GIT_CONFIG_GLOBAL": "/dev/null"}).stdout.decode().strip()

    git("init", "-b", "main")
    atomic(repo / "editor.md", b"Fixture role Editor.")
    atomic(repo / "writer.md", b"Fixture role Writer.")
    atomic(root / "local.md", b"Fixture exception applies.")
    plans = []
    for level in ("Amber", "Indigo"):
        atomic(repo / "shared.md", f"Fixture level {level}.".encode())
        git("add", ".")
        git("-c", "user.name=Fixture", "-c", "user.email=test@example.test", "commit", "-m", level)
        manifest = root / "manifest.json"
        write_json(manifest, {
            "version": 1, "repository": str(repo), "branch": "main", "commit": git("rev-parse", "HEAD"),
            "shared": ["shared.md"], "roles": {"editor": ["editor.md"], "writer": ["writer.md"]},
            "agents": {
                "alice": {"role": "editor", "owner": owner, "check": level + "-Editor-Local",
                          "local": str(root / "local.md")},
                "bob": {"role": "writer", "owner": owner, "check": level + "-Writer"},
            },
        })
        plans.append(charter_sources.load(manifest))
    require(plans[0]["commit"] != plans[1]["commit"])
    # No Git checkout or local exception will be available at rollback.
    repo.rename(root / "offline")
    (root / "local.md").rename(root / "offline-local")
    return [plan["targets"] for plan in plans]


def signed_sample(root, tools, host, ident, agent, owner, target):
    credential, = [Path(line.split(":", 1)[1]) for line in host.model.loaded_definition.decode().splitlines()
                   if line.startswith("LoadCredential=prompt:")]
    selected = host.deployment_files[credential]
    require(selected == target["text"].encode() and host.model.active)
    file = root / "credentials" / "prompt"
    atomic(file, selected)
    file.chmod(0o400)
    account = root / ident
    store = Store(account / ".local/share/buzz-server-managed/fixture" / ident / "state")

    def query_target(commands, program, *, input):
        # Substitute the test NSS record, on-disk layout and unprivileged
        # UID. Run the real query program against the packaged worker.
        binding, _, *query = json.loads(input)
        require(binding == commands.binding.document() and binding["id"] == ident)
        binding.update(home=str(account), data=str(store.root.parent), uid=os.getuid(), gid=os.getgid(),
                       service=f"buzz-server-account-fixture-{ident}.service")
        shim = """import os, pwd, types
pwd.getpwnam = lambda name: types.SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid(), pw_dir=os.environ["HOME"])
"""
        result = subprocess.run(["/usr/bin/python3", "-I", "-c", shim + program], cwd="/",
                                input=json.dumps([binding, str(tools), *query]).encode(),
                                env={"HOME": str(account), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
        if result.returncode:
            raise Error("account_command_failed", "Target query refused.")
        return result.stdout

    with serving(TrialRelay(root, agent[1], owner[1], identity.generate()[1])) as relay:
        config = {**read_json(host.config), "relay_url": relay.url}
        doc = {"version": 1, "id": ident, "identity": agent[1], "config": config, "revision": 1, "desired": "running"}
        store.save(doc)
        key = store.directory(ident) / "identity.key"
        if not key.exists():
            atomic(key, agent[0].encode())
        with patch.dict(os.environ, CREDENTIALS_DIRECTORY=str(file.parent)):
            cmd, env, work = runtime.prepare(store, doc, tools=tools, managed_prompt=True)
        home = Path(env["HOME"])
        bridge = subprocess.Popen(cmd, env=env, cwd=work, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            require(relay.ready.wait(15) and bridge.poll() is None)
            since, code = int(time.time()), secrets.token_hex(12)
            request = mention(tools, relay, owner, agent[1], charter_proof.mention(code))
            # The fixture receives the routing data but no expected answer.
            write_json(home / "expected", {"charter": True, "token": code, "parent": request["id"],
                                           "channel": relay.channel, "relay": relay.url})
            relay.deliver(request)
            end = time.monotonic() + 20
            while not (home / "replied").exists():
                require(bridge.poll() is None and time.monotonic() < end)
                time.sleep(0.1)
            (home / "replied").unlink()
            reply, = relay.readback(owner, {"kinds": [9], "authors": [agent[1]]})
            events = root / "events.json"
            write_json(events, [request, reply])
            with host.store.lock(), patch.object(Commands, "target", query_target):
                for source in (events, None):
                    verified = charter_proof.verify(agent[1], target["owner"], code, since, target["check"],
                                                     source, store=host.store, ident=ident)
                    require(verified == reply["id"])
                note = profile.signed_event(*agent, 9, "Working", [["h", relay.channel],
                                            ["e", request["id"], "", "reply"]], int(time.time()))
                for order in ([reply, note], [note, reply]):
                    with relay.guard:
                        relay.events[:] = [request, *order]
                    try:
                        charter_proof.verify(agent[1], target["owner"], code, since, target["check"],
                                             None, store=host.store, ident=ident)
                    except Error as error:
                        require(error.code == "charter_proof")
                    else:
                        raise ValueError("Ambiguous readback was accepted.")
        finally:
            if bridge.poll() is None:
                bridge.terminate()
                try:
                    bridge.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    bridge.kill()
                    bridge.wait(timeout=5)


def trial(root, tools):
    atomic(tools / "worker.pyz", worker_payload.build())
    owner = identity.generate()
    first, second = revisions(root, owner[1])
    for ident in ("alice", "bob"):
        agent = identity.generate()
        host = DedicatedCliTests()
        try:
            host.setUp()
            host.initial_identity = agent[1]
            write_json(host.config, {**read_json(host.config), "owner": owner[1]})
            host.call("create", ident, "--account", "fixture", "--config", str(host.config))
            packages, staging = host.upgrade_fixture()
            with packages, staging:
                host.call("worker", "upgrade", ident)
            control = host.model.control

            def restart(operation):
                control(operation)
                if operation == "start":
                    host.model.overrides["InvocationID"] = secrets.token_hex(16)

            host.model.control = restart
            host.call("start", ident)
            for version in (first, second):
                with host.store.lock():
                    before = charter_deployment.snapshot(host.store, ident)
                    revision = secrets.token_hex(16)
                    charter_deployment.apply(host.store, before, version[ident]["text"], revision)
                signed_sample(root, tools, host, ident, agent, owner, version[ident])
            with host.store.lock():
                charter_deployment.rollback(host.store, before, second[ident]["text"], revision)
            signed_sample(root, tools, host, ident, agent, owner, first[ident])
            host.call("stop", ident)
            print(f"PASS {ident} signed answers by file and query for original, shared change and offline rollback",
                  flush=True)
        finally:
            host.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("--tools", required=True, type=Path)
    args = parser.parse_args()
    if not os.getuid() == os.geteuid() != 0 or {name for _, name in socket.if_nameindex()} != {"lo"}:
        sys.exit("Use a disposable unprivileged account with PrivateNetwork=yes.")
    os.umask(0o077)
    try:
        with tempfile.TemporaryDirectory(prefix="buzz-charter-") as scratch:
            root = Path(scratch)
            stage(args.tools, root / "tools")
            trial(root, root / "tools")
    except Exception as error:
        lines = [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(error.__traceback__)]
        sys.exit(f"Charter trial failed ({type(error).__name__}, {', '.join(lines)}).")
