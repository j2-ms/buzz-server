#!/usr/bin/python3
"""An interrupted worker upgrade and rollback under one required Iron route.

The system manager, dedicated account and older version number are synthetic.
Run both worker archives with the actual bridge, Pi and disposable Iron gateway.
"""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acceptance_iron as iron
import acceptance_pi as pi
from acceptance_reply import TrialRelay, mention, require
from buzz_server import account_deployment, dependencies, identity, iron_route, maintenance_plan, maintenance_worker
from buzz_server import runtime, worker_payload
from buzz_server.storage import Store, atomic, read_json, write_json
from test_account_cli import DedicatedCliTests


ID = "assistant"
# Load the selected zipapp, substituting only the scratch Pi installation.
# Keep the archive's real entry point, route checks, environment and worker.
LAUNCH = """
import runpy, sys
from pathlib import Path
node, bins, archive, *arguments = sys.argv[1:]
sys.path.insert(0, archive)
from buzz_server import dependencies, pi, runtime
dependencies.SYSTEM_PATH = f"{Path(node).parent}:{bins}:/usr/bin:/bin"
runtime.ADAPTERS = dict(runtime.ADAPTERS, pi=bins + "/pi-acp")
runtime.LOGIN["pi"] = (bins + "/pi",)
runtime.check_system_tool = lambda path: None
runtime.node_version = lambda: runtime.read_node_version(node)
pi.package_version = lambda *spec: spec[-1]
sys.argv = [archive, *arguments]
runpy.run_path(archive, run_name="__main__")
"""


class Pilot:
    def __init__(self, root, args, host, model, route, relay, owner, agent):
        self.root, self.args, self.host = root, args, host
        self.model, self.route, self.relay, self.owner = model, route, relay, owner
        self.agent = agent[1]
        self.store = Store(root / "state")
        self.directory = self.store.directory(ID)
        atomic(self.directory / "identity.key", agent[0].encode())
        config = read_json(host.config)
        prompt = self.directory / "user-prompt.txt"
        atomic(prompt, host.prompt.read_bytes())
        config["prompt_file"] = str(prompt)
        self.store.save({"version": 1, "id": ID, "identity": self.agent, "desired": "running",
                         "revision": 1, "config": config})
        settings = self.directory / "home/.pi/agent"
        pi.write_models_json(settings, model)
        require(model.key not in (settings / "models.json").read_text())
        self.control = host.model.control
        host.model.control = self.service
        self.process = None
        self.launches = []
        self.interrupt = False

    def service(self, operation):
        if operation == "stop":
            self.stop()
        self.control(operation)
        if operation != "start":
            return
        # Inspect the actual generated unit and map its slot to the exact
        # bytes staged by the operator in the synthetic root filesystem.
        unit = self.host.model.loaded_definition.decode()
        command, = [line.split("=:", 1)[1] for line in unit.splitlines() if line.startswith("ExecStart=")]
        python, isolated, archive, state, ident, mode, route = command.split()
        require([python, isolated, ident, mode] == ["/usr/bin/python3", "-I", ID, "local"])
        require(state == self.host.model.binding.data + "/state" and iron_route.decode(route) == self.route)
        require("NoNewPrivileges=yes" in unit and f"User={self.host.entry.pw_uid}\n" in unit)
        slot = Path(archive).parent
        tools = self.root / slot.name
        for name in ("worker.pyz", "buzz", "buzz-acp", "buzz-acp.toml"):
            data = self.host.deployment_files[slot / name]
            if not (tools / name).exists():
                atomic(tools / name, data)
                (tools / name).chmod(0o700 if name in ("buzz", "buzz-acp") else 0o600)
            require((tools / name).read_bytes() == data)
        self.tools = tools
        self.launches.append(sha256((tools / "worker.pyz").read_bytes()).hexdigest())
        self.argv = [python, "-IB", "-c", LAUNCH, self.args.node, self.args.stage / "node_modules/.bin",
                     tools / "worker.pyz", self.store.root, ident, mode, route]
        self.options = dict(cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "NO_PROXY": "*"})
        self.relay.ready.clear()
        with self.relay.guard:
            self.relay.events[:] = [self.relay.metadata, self.relay.members]
        self.process = subprocess.Popen(self.argv, **self.options, start_new_session=True)
        deadline = time.monotonic() + 20
        ready = self.directory / "ready.json"
        while not self.relay.ready.is_set() or not ready.exists():
            if self.process.poll() is not None:
                print(f"Worker exited before readiness with code {self.process.returncode}", flush=True)
                raise ValueError()
            require(time.monotonic() < deadline)
            time.sleep(0.1)
        require(read_json(ready)["worker_pid"] == self.process.pid)
        self.host.model.overrides.update(InvocationID=secrets.token_hex(16), MainPID=str(self.process.pid))
        if self.interrupt:
            self.interrupt = False
            raise KeyboardInterrupt

    def stop(self):
        if self.process is None:
            return
        child, self.process = self.process, None
        self.host.model.overrides.clear()
        child.terminate()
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
                break
            require(time.monotonic() < deadline)
            time.sleep(0.1)
        require(child.returncode == 0)

    def check(self, current):
        token = current["invocation"]
        require(current["protected"] and current["identity"] == self.agent)
        require(not maintenance_worker.iron_verified(self.host.store, ID, token))
        model = self.model
        model.completed.clear()
        model.requests = 0
        model.token = secrets.token_hex(12)
        event = mention(self.tools, self.relay, self.owner, self.agent, "Protected worker trial " + model.token)
        model.parent = event["id"]
        with patch.object(pi, "REPLY", model.token):
            model.command = pi.fixed_reply(self.tools, self.relay, model.parent)
            self.relay.deliver(event)
            end = time.monotonic() + 45
            while not model.completed.wait(0.1):
                require(time.monotonic() < end and self.process.poll() is None and not model.rejected.is_set())
            require(model.requests == 2 and not model.rejected.is_set())
            pi.read_reply(self.relay, self.owner, self.agent, model.parent)
        self.host.call("iron", "verify", ID, "--confirm", token)
        require(maintenance_worker.iron_verified(self.host.store, ID, token))

    def confirm(self, plan, report, *, restored=False):
        host = self.host
        agent, = report["agents"]
        token = agent["invocation"]
        require(report["state"] == "check" and agent["id"] == ID and agent["service"] == "running")
        require(agent["reply"] == agent["iron"] == "pending")
        require(agent["installation"] == ("restored" if restored else "verified"))
        current = maintenance_worker.snapshot(host.store, ID)
        require(current["invocation"] == token and current["worker"]["sha256"] == self.launches[-1])
        verify = ("maintain", "verify", plan, ID, "--confirm", token)
        require(host.call(*verify, success=False)["code"] == "maintenance_check")
        if not restored:
            require(host.call("maintain", "apply", plan, success=False)["code"] == "pilot_unverified")
        self.check(current)
        require(host.call(*verify)["state"] == ("restored" if restored else "complete"))
        status = host.call("maintain", "status", plan)
        checked, = status["agents"]
        require(status["outstanding"] == 0 and checked["reply"] == checked["iron"] == "confirmed")

    def exercise(self):
        host = self.host
        host.call("start", ID)
        before = maintenance_worker.snapshot(host.store, ID)
        unverified = host.call("maintain", "preview", ID)
        require(unverified["approval"] is None and unverified["agents"][0]["reason"] == "iron_unverified")
        self.check(before)
        print("PASS protected baseline, signed Pi reply and fresh proxy evidence", flush=True)
        preview = host.call("maintain", "preview", ID)
        codes = preview["approval"]
        require(preview["pilots"] == [ID] and codes["iron"])
        command = ("maintain", "plan", ID, "--pilot", ID, "--approve", codes["worker"])
        require(host.call(*command, success=False)["code"] == "maintenance_approval")
        plan = host.call(*command, "--iron-compatible", codes["iron"])["plan"]
        require(host.call("maintain", "pilot", plan)["state"] == "paused" and len(self.launches) == 1)
        self.interrupt = True
        interrupted = host.call("maintain", "pilot", plan, "--idle", ID, success=False)
        require(interrupted["code"] == "interrupted" and not self.interrupt)
        pid = self.process.pid
        pending, = host.call("maintain", "status", plan)["agents"]
        require(pending["step"] == "applying" and pending["installation"] == "selected")
        report = host.call("maintain", "resume", plan, "--idle", ID)
        require(self.process.pid == pid and len(self.launches) == 2)
        require(self.launches[0] != self.launches[1] == preview["candidate"])
        self.upgraded_argv = self.argv
        stale = host.call("iron", "verify", ID, "--confirm", before["invocation"], success=False)
        require(stale["code"] == "iron_stale")
        self.confirm(plan, report)
        require(host.call("maintain", "apply", plan)["state"] == "complete" and self.process.pid == pid)
        print("PASS new archive resumed without a second start, stale evidence refused, protected reply verified",
              flush=True)
        # Roll back with neither cache nor release transport available.
        (host.store.root / "tools").rename(host.store.root / "cache-offline")
        with patch.object(dependencies, "stage_pins", side_effect=AssertionError):
            restored = host.call("maintain", "rollback", plan, "--idle", ID)
            require(len(self.launches) == 3 and self.launches[0] == self.launches[2])
            self.confirm(plan, restored, restored=True)
        host.call("stop", ID)
        host.acquire.assert_not_called()
        print("PASS original archive restored offline, signed reply through unchanged Iron route", flush=True)


def trial(root, args, model, route, relay, agent, owner):
    host = DedicatedCliTests()
    buzz = dependencies.PACKAGES[0]
    # Pi never invokes the Goose member. Give the inert fixture its own pins.
    digest = sha256(b"goose").hexdigest()
    goose = {"name": "goose", "version": "v0.0.1", "sha256": digest, "members": {"goose": ("goose", 5)},
             "member_sha256": {"goose": digest}}
    # The staged package lock was checked against these pins. Only the
    # root-owned filesystem stamps are synthetic for this scratch install.
    packages = pi.acceptance_harnesses.PACKAGES
    versions = {"pi": packages["@earendil-works/pi-coding-agent"][0], "pi_acp": packages["pi-acp"][0],
                "node": ".".join(map(str, runtime.node_version()))}
    external = {"versions": versions, "files": sha256(b"synthetic scratch file stamps").hexdigest()}

    def deployed_digest(path, limit):
        value = host.deployment_files[path]
        require(len(value) <= limit)
        return sha256(value).hexdigest()

    try:
        host.setUp()
        host.initial_identity = agent[1]
        write_json(host.config, {**read_json(host.config), "owner": owner[1], "relay_url": relay.url,
                                 "harness": {"kind": "pi", "command": runtime.ADAPTERS["pi"]},
                                 "provider": {"kind": "pi-managed"}})
        host.create()
        for name in ("buzz", "buzz-acp"):
            shutil.copyfile(args.tools / name, host.store.root / "tools/bin" / name)
        with (patch.object(dependencies, "PACKAGES", (buzz, goose)),
              patch.object(maintenance_plan, "external", return_value=external),
              patch.object(maintenance_worker, "file_digest", deployed_digest)):
            source = worker_payload.source
            with (patch.object(account_deployment, "__version__", "0.0.1"),
                  patch.object(worker_payload, "source", lambda name: '__version__ = "0.0.1"\n'
                               if name == "__init__" else source(name))):
                host.call("worker", "upgrade", ID)
            host.call("iron", "connect", ID, "--proxy", route["proxy"], "--destination", route["destination"],
                      "--ca", route["ca"], "--egress-restricted")
            pilot = Pilot(root, args, host, model, route, relay, owner, agent)
            try:
                pilot.exercise()
                return pilot
            finally:
                pilot.stop()
    finally:
        host.doCleanups()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", required=True, action="store_true")
    for field in ("stage", "tools", "node", "archive", "key", "ca"):
        parser.add_argument("--" + field, required=True, type=Path)
    args = parser.parse_args()
    args.iron_operation = "install"
    require(os.getuid() == os.geteuid() != 0 and {name for _, name in socket.if_nameindex()} == {"lo"})
    os.umask(0o077)
    args.stage = args.stage.resolve(strict=True)
    args.node = args.node.absolute()
    for path in (args.stage, args.key):
        require(path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o077)
    pi.acceptance_harnesses.verify(args.stage)
    agent, owner = identity.generate(), identity.generate()
    with (tempfile.TemporaryDirectory(prefix="buzz-maintenance-") as folder,
          patch("buzz_server.pi.package_version", side_effect=lambda *spec: spec[-1]),
          patch.object(runtime, "check_system_tool"),
          patch.object(runtime, "node_version", return_value=runtime.read_node_version(args.node)),
          iron.gateway(Path(folder), args) as (model, route, port, proxy, stop),
          pi.serving(model), pi.serving(TrialRelay(Path(folder), agent[1], owner[1], identity.generate()[1])) as relay):
        rules = (Path(folder) / "iron.yaml").read_bytes()
        pilot = trial(Path(folder), args, model, route, relay, agent, owner)
        require(proxy.poll() is None and rules == (Path(folder) / "iron.yaml").read_bytes())
        bins = args.stage / "node_modules/.bin"
        with patch.dict(runtime.LOGIN, {"pi": (str(bins / "pi"),)}):
            env, work = runtime.harness_context(pilot.store, pilot.store.load(ID), tools=pilot.tools, iron=route)
        env["PATH"] = f"{args.node.parent}:{bins}:/usr/bin:/bin"
        env["PI_OFFLINE"] = "1"
        stop()
        connections = model.connections
        for command in (pilot.upgraded_argv, pilot.argv):
            failed = subprocess.run(command, **pilot.options, timeout=20)
            require(failed.returncode == runtime.STARTUP_EXIT["iron_unavailable"] and model.connections == connections)
        iron.outage(port, route, model, env, work)
        print("PASS closed gateway blocked both archives and proxy 503 caused no direct model connection", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        frames = traceback.extract_tb(error.__traceback__)
        locations = ", ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames if f.filename.endswith(".py"))
        sys.exit(f"FAIL protected worker trial ({type(error).__name__}, {locations}).")
