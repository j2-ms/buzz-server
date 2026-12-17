"""Exercise an interrupted and a successful move with synthetic local authority."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acceptance_reply import TrialRelay, exercise, identity, require, stage
from buzz_server import account_lifecycle, move
from buzz_server.errors import Error
from buzz_server.storage import Store, atomic, read_json, write_json
from test_account_cli import DedicatedCliTests
from test_account_target import TargetFileTests
from test_move import MoveTests


def trial(root, tools, *, interrupt):
    # The registry is synthetic. NSS, offline volume custody, transport and
    # system-unit effects are simulated. Run actual unprivileged target file
    # operations against the synthetic home and the actual bridge on loopback.
    source = MoveTests()
    operator = DedicatedCliTests()
    target = TargetFileTests()
    try:
        source.setUp()
        operator.setUp()
        target.setUp()
        owner, outsider = identity.generate(), identity.generate()
        with TrialRelay(root, source.pub, owner[1], outsider[1]) as relay:
            serving = threading.Thread(target=relay.serve_forever, daemon=True)
            serving.start()
            try:
                scenario(source, operator, target, tools, relay, owner, outsider, interrupt)
            finally:
                relay.shutdown()
                serving.join(timeout=5)
    finally:
        target.doCleanups()
        operator.doCleanups()
        source.doCleanups()


def scenario(source, operator, target, tools, relay, owner, outsider, interrupt):
    source.record.update(relay_url=relay.url, respond_to="owner-only", respond_to_allowlist=[])
    write_json(source.registry, [source.record])
    atomic(source.owner, owner[1].encode())
    original = source.registry.read_bytes()
    challenge = ["--challenge", str(source.challenge)]
    backup = source.fence / "operator"
    store = Store(target.data / "state")
    directory = store.directory("assistant")

    def check(commands, digest=None):
        require(commands.binding.id == "assistant")
        if digest is not None:
            require(digest == hashlib.sha256((directory / "work/recovery-note.txt").read_bytes()).digest())
        else:
            require(not directory.exists())

    def dispatch(lifecycle, operation, request=None, *, stdin=None, terminal=False):
        require(lifecycle.binding.id == "assistant" and not terminal)
        if operation == "install":
            return target.invoke("install", raw=target.bundle)
        if operation == "apply" and request["identity"] is None:
            # The real target script must reject the staged key, just as
            # Commands translates a nonzero target exit to a fixed error.
            target.invoke(operation, request, success=False)
            raise Error("account_command_failed", "Synthetic target refusal.")
        return target.invoke(operation, request)

    with (patch.object(move, "account", return_value=operator.entry),
          patch.object(move, "check_target", check),
          patch.object(account_lifecycle.Lifecycle, "target", dispatch)):
        def call(*args, **kwargs):
            return operator.call("move", *args, **kwargs)

        def save(path, data):
            write_json(path, {"operation": "move", "schema_version": 1, "ok": True, "data": data})

        save(source.plan, call("destination", "assistant", "--account", "fixture", "--check-as-account", *challenge))
        approval = source.invoke("preview", *source.common, "--offline")["data"]["approval"]
        require(source.registry.read_bytes() == original)
        start = time.monotonic()
        source.invoke("fence", *source.common, "--offline", "--approve", approval)
        require(not source.registry.exists())
        for name in ("identity.key", "work/recovery-note.txt"):
            atomic(directory / name, (source.fence / "target" / name).read_bytes())
        if interrupt:
            definition = {"relay_url": relay.url, "owner": outsider[1], "prompt": "Synthetic",
                          "profile": {"name": "Wrong create", "about": "", "avatar": ""}}
            request = {"protocol": 1, "action": "create", "id": "assistant", "definition": definition}
            with (patch.dict(os.environ, SSH_ORIGINAL_COMMAND="buzz-server-desktop-v1"),
                  patch("sys.stdin", io.TextIOWrapper(io.BytesIO(json.dumps(request).encode())))):
                refused = operator.call("desktop", "--grant", "assistant=fixture", success=False)
            require(refused["code"] == "account_command_failed")
            require(not (directory / "definition.json").exists() and not (directory / "user-prompt.txt").exists())
            print("PASS premature Desktop create refused before recovery", flush=True)
        status = call("accept", "assistant", "--account", "fixture", "--backup", str(backup), *challenge)
        require(status["provider_setup_required"] and status["desired"] == "stopped")
        doc = store.load("assistant")
        require(doc["identity"] == source.pub and doc["desired"] == "stopped")
        require(doc["config"]["owner"] == owner[1] and doc["config"]["relay_url"] == relay.url)
        require(doc["config"]["profile"]["name"] == source.record["name"])
        require(Path(doc["config"]["prompt_file"]).read_text() == source.record["system_prompt"])
        require((directory / "work/recovery-note.txt").read_bytes() == source.work.read_bytes())
        require(not (directory / "home/.config/goose/secrets.yaml").exists())
        release = ["release", "assistant", "--ticket", str(backup / "ticket.json"), *challenge]
        require(call(*release, success=False)["code"] == "move_refused")
        if interrupt:
            # Simulate cancellation of fresh sign-in. Rollback requires the
            # deleted binding and journal plus an empty manager and cgroup.
            operator.call("stop", "assistant")
            require(operator.call("delete", "assistant")["worker_stopped"])
            receipt = source.root / "receipt"
            save(receipt, call(*release))
            source.invoke("rollback", "--offline", "--home", source.home, "--receipt", receipt)
            require(source.registry.read_bytes() == original and not (directory / "definition.json").exists())
            print(f"PASS fenced rollback after simulated authorization cancellation ({time.monotonic()-start:.1f}s)")
        else:
            # The deterministic adapter needs no provider authorization.
            operator.call("start", "assistant")
            require(not source.registry.exists())
            key = (directory / "identity.key").read_text()
            events = exercise(source.root, tools, relay, (key, source.pub), owner, outsider, restored=(store, store.load("assistant")))
            require(events[-1]["pubkey"] == source.pub and not source.registry.exists())
            print(f"PASS signed reply from restored key ({time.monotonic()-start:.1f}s synthetic cutover)")
            operator.call("stop", "assistant")
            operator.call("delete", "assistant")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("--tools", type=Path, required=True)
    args = parser.parse_args()
    require(os.getuid() != 0)
    os.umask(0o077)
    try:
        with tempfile.TemporaryDirectory(prefix="buzz-cutover-") as temp:
            root = Path(temp)
            stage(args.tools, root / "bin")
            for interrupt in (True, False):
                trial(root, root / "bin", interrupt=interrupt)
    except Exception as error:
        import traceback
        lines = [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(error.__traceback__)]
        sys.exit(f"Move acceptance failed ({type(error).__name__}, {', '.join(lines)}).")
