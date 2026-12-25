#!/usr/bin/python3
"""Require a signed threaded Pi reply on a disposable, loopback-only runner.

Run after acceptance_harnesses.py --install. Pi's real RPC process gets a
synthetic Chat Completions endpoint and a single fixed Buzz CLI tool request.
"""
import argparse
from contextlib import contextmanager, nullcontext
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import uuid
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acceptance_harnesses
from acceptance_codex import serving, watch
from acceptance_reply import TrialRelay, mention, require, stage
from buzz_server import (account_lifecycle, accounts, first_reply, identity, pi_provider_target,
                         runtime, terminal, worker_payload)
from buzz_server.account_commands import Commands
from buzz_server.account_supervisor import AccountSystemd
from buzz_server.storage import Store, atomic, read_json
from fixture_openai import Model as ChatCompletions


MODEL = "fixture-model"
CALL = "call_pi_fixture"
REPLY = "Signed Pi fixture reply"


def fixed_reply(tools, relay, parent, *, code=None):
    # All arguments come from the test or the verified owner event. Nothing
    # in the prompt, model request or tool output is turned into a command.
    require(str(uuid.UUID(relay.channel, version=4)) == relay.channel)
    require(re.fullmatch("[0-9a-f]{64}", parent))
    require(code is None or re.fullmatch("honey-[0-9a-f]{16}", code))
    require(relay.url == f"ws://127.0.0.1:{relay.server_port}" and 0 < relay.server_port < 65536)
    return shlex.join([str(tools / "buzz"), "--relay", relay.url, "messages", "send",
                       "--channel", relay.channel, "--reply-to", parent, "--content", code or REPLY])


def next_chunk(model, body):
    with model.lock:
        model.requests += 1
        require(body["model"] == MODEL and body["stream"] is True)
        last = body["messages"][-1]
        if model.requests == 1:
            require(model.command and last["role"] == "user" and model.token in json.dumps(last["content"]))
            require(model.parent in json.dumps(last["content"]))
            require(any(t.get("type") == "function" and t["function"]["name"] == "bash" for t in body["tools"]))
            arguments = json.dumps({"command": model.command, "timeout": 10})
            call = {"index": 0, "id": CALL, "type": "function", "function": {"name": "bash", "arguments": arguments}}
            return {"role": "assistant", "tool_calls": [call]}, "tool_calls"
        require(model.requests == 2 and last["role"] == "tool" and last["tool_call_id"] == CALL)
        # Only fixed categories may be logged. Never print shell output.
        sample = json.dumps(last["content"]).lower()
        model.diagnostics = [s for s in ("not permitted", "not found", "permission denied", "connection refused",
                                         "private key", "authentication", "event_id", "timed out") if s in sample]
        return {"role": "assistant", "content": "Disposable turn complete."}, "stop"


class Completions(ChatCompletions):
    def do_GET(self):
        self.server.rejected.set()
        self.send_error(404)

    def do_POST(self):
        model = self.server
        try:
            length = int(self.headers.get("Content-Length", "0"))
            require(0 < length <= 8 * 1024 * 1024)
            require(self.path == "/v1/chat/completions" and self.headers.get("Authorization") == "Bearer " + model.key)
            body = json.loads(self.rfile.read(length))
            if model.expect_test:
                require(body == {"model": MODEL, "messages": [{"role": "user", "content": "Reply with OK."}],
                                 "max_tokens": 16, "stream": False})
                model.expect_test = False
                message = {"role": "assistant", "content": "OK"}
                return self.send({"model": MODEL, "choices": [{"message": message, "finish_reason": "stop"}]})
            delta, finish = next_chunk(model, body)
        except (LookupError, ValueError, TypeError, AttributeError):
            model.rejected.set()
            self.send_error(400)
            return
        base = {"id": f"chatcmpl-fixture-{model.requests}", "model": MODEL, "created": 1, "object": "chat.completion.chunk"}
        usage = {"prompt_tokens": 15, "completion_tokens": 10, "total_tokens": 25}
        self.send([{**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                   {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}], "usage": usage}],
                  stream=True)
        if finish == "stop":
            model.completed.set()


class Model(ThreadingHTTPServer):
    def __init__(self, port=0):
        super().__init__(("127.0.0.1", port), Completions)
        self.key = secrets.token_hex(24)
        self.token = secrets.token_hex(16)
        self.command = None
        self.lock = threading.Lock()
        self.expect_test = False
        self.requests = 0
        self.diagnostics = []
        self.rejected = threading.Event()
        self.completed = threading.Event()

    def handle_error(self, *_):
        self.rejected.set()


def prepare(root, tools, packages, node, relay, agent, owner, model, *, iron=None):
    bins = packages / "node_modules/.bin"
    store = Store(root / "state")
    directory = store.directory("trial")
    atomic(directory / "identity.key", agent[0].encode())
    atomic(directory / "user-prompt.txt", b"Reply to the fixture owner in the same thread using Buzz.")
    definition = {"relay_url": relay.url, "owner": owner[1], "prompt_file": str(directory / "user-prompt.txt"),
                  "profile": {"name": "Fixture agent", "avatar": "", "about": ""},
                  "provider": {"kind": "pi-managed"},
                  "harness": {"kind": "pi", "command": runtime.ADAPTERS["pi"]}}
    # Use the staged npm binaries instead of the system paths. Keep production
    # environment generation, bridge arguments and sender policy intact.
    with (patch.dict(runtime.ADAPTERS, {"pi": str(bins / "pi-acp")}),
          patch.dict(runtime.LOGIN, {"pi": (str(bins / "pi"),)}),
          patch.object(runtime, "node_version", side_effect=lambda: runtime.read_node_version(node)),
          patch.object(runtime, "check_system_tool")):
        cmd, env, work = runtime.prepare(store, {"id": "trial", "identity": agent[1], "config": definition},
                                         tools=tools, iron=iron)
    env["PATH"] = f"{tools}:{node.parent}:{bins}:/usr/bin:/bin"
    env["RUST_LOG"] = "buzz_acp=info,pool::prompt=info"
    require(env["PI_OFFLINE"] == "1")
    if iron is not None:
        write_models_json(Path(env["PI_CODING_AGENT_DIR"]), model)
    else:
        # This disposable UID stands in for the service account. Use the
        # exact connection tested and saved by the guide for the real turn.
        expected = {"identity": agent[1], "revision": 1}
        store.save({"id": "trial", "version": 1, "desired": "stopped", "config": definition, **expected})
        fd = os.open(directory, pi_provider_target.DIRECTORY)
        try:
            with pi_provider_target.folder(fd, "home/.pi/agent") as home:
                state, token = pi_provider_target.connect_agent(fd, "trial", home, {"operation": "inspect", **expected}).split()
                require(state == "empty")
                model.expect_test = True
                connection = [f"http://127.0.0.1:{model.server_port}/v1", MODEL, model.key]
                request = {"operation": "test", "token": token, "connection": connection, **expected}
                result, stamp = pi_provider_target.connect_agent(fd, "trial", home, request).split()
                require(result == "answered" and re.fullmatch("[0-9a-f]{64}", stamp) and stamp != token)
                inspect = {"operation": "inspect", **expected}
                require(pi_provider_target.connect_agent(fd, "trial", home, inspect) == f"saved {stamp}")
                require(not model.expect_test and model.key not in json.dumps([cmd, env]))
        finally:
            os.close(fd)
        print("PASS direct model check and private Pi settings from the guide", flush=True)
    return cmd, env, work


def write_models_json(home, model):
    # https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/models.md
    provider = {"baseUrl": getattr(model, "base_url", f"http://127.0.0.1:{model.server_port}/v1"),
                "api": "openai-completions", "apiKey": getattr(model, "proxy_key", model.key),
                "models": [{"id": MODEL}]}
    settings = {"defaultProvider": "fixture", "defaultModel": MODEL, "retry": {"enabled": False}}
    atomic(home / "models.json", json.dumps({"providers": {"fixture": provider}}).encode())
    atomic(home / "settings.json", json.dumps(settings).encode())


def read_reply(relay, owner, agent_key, parent, *, code=None):
    reply, = relay.readback(owner, {"kinds": [9], "authors": [agent_key]})
    require(reply["kind"] == 9 and reply["pubkey"] == agent_key and reply["content"] == (code or REPLY))
    require([t for t in reply["tags"] if t[0] == "h"] == [["h", relay.channel]])
    require([t for t in reply["tags"] if t[0] == "e"] == [["e", parent, "", "reply"]])
    return reply


@contextmanager
def guided_thread(host, bridge, agent_key, owner_key):
    """Drop the terminal after the handoff and resume against the same signed thread."""
    # Substitute NSS, sudo, manager and keystrokes. Use the real connection,
    # key, CLI state, worker archive, query subprocess and relay transport.
    binding = host.binding
    entry = SimpleNamespace(pw_name=binding.account, pw_uid=binding.uid, pw_gid=binding.gid, pw_dir=binding.home)
    store = Store(host.home / "operator")
    target = Store(host.data / "state")
    target.save({**target.load("trial"), "desired": "running"})
    atomic(host.data / "worker.pyz", worker_payload.build())
    state = {"ActiveState": "active", "MainPID": str(bridge.pid), "Type": "notify",
             "InvocationID": secrets.token_hex(16), "UnitFileState": "enabled"}
    with (patch.object(accounts, "account", return_value=entry),
          patch.object(AccountSystemd, "inspect", return_value=state),
          patch.object(Commands, "startup_status", return_value=b""),
          patch.object(Commands, "authenticate") as auth,
          patch.object(Commands, "target", side_effect=host.target) as query,
          patch.object(terminal, "interactive", return_value=True),
          patch.object(terminal, "say") as output,
          patch.object(terminal, "ask", side_effect=[KeyboardInterrupt, "check", "later"])):
        require(accounts.Bindings(store).reserve("trial", binding.account) == binding)
        manager = account_lifecycle.Lifecycle(store, binding)
        doc = {"version": 1, "id": "trial", "phase": "ready", "identity": agent_key,
               "harness": "pi", "desired": "running", "revision": 1}
        manager.save(doc)
        try:
            first_reply.guide(store, "trial", owner=owner_key, name="Fixture agent")
            raise ValueError()
        except KeyboardInterrupt:
            pass
        require(not auth.called and not query.called and not manager.view(doc)["buzz_response_verified"])
        check = read_json(first_reply._path(store, "trial"))["pending"]
        require(any(call.args and check["code"] in call.args[0] for call in output.call_args_list))
        yield check["code"]
        require(bridge.poll() is None)
        result = first_reply.guide(store, "trial")
        require(result["outcome"] == "signed_reply" and result["buzz_response_verified"])
        require(auth.call_count == 1 and query.call_count == 2 and manager.view(doc)["buzz_response_verified"])
        state["InvocationID"] = secrets.token_hex(16)
        require(not manager.view(doc)["buzz_response_verified"])
        print("PASS interrupted reply guide, verified signed thread and stale result after a worker change", flush=True)


def trial(root, args, *, model_factory=Model, iron=None, after_reply=None):
    tools = root / "tools"
    stage(args.tools, tools)
    (tools / "goose").unlink()
    agent, owner, outsider = identity.generate(), identity.generate(), identity.generate()
    host = None
    if iron is None:
        from acceptance_recovery import Host
        host = Host(root / "dedicated")
    with serving(TrialRelay(root, agent[1], owner[1], outsider[1])) as relay, serving(model_factory()) as model:
        cmd, env, work = prepare(host.data if host else root, tools, args.stage.resolve(), args.node,
                                 relay, agent, owner, model, iron=iron)
        print("PASS verified tools, isolated Pi home and loopback model", flush=True)
        bridge = subprocess.Popen(cmd, env=env, cwd=work, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        finished = threading.Event()
        flags = set()
        monitor = threading.Thread(target=watch, args=(bridge.stderr, finished, flags), daemon=True)
        monitor.start()
        try:
            require(relay.ready.wait(15) and bridge.poll() is None)
            with (guided_thread(host, bridge, agent[1], owner[1]) if host else nullcontext()) as code:
                model.token = code or model.token
                text = first_reply.request(code) if code else "Disposable Pi trial " + model.token
                event = mention(tools, relay, owner, agent[1], text)
                model.parent = event["id"]
                model.command = fixed_reply(tools, relay, model.parent, code=code)
                relay.deliver(event)
                print("PASS verified and delivered a signed owner mention", flush=True)
                require(finished.wait(45) and "end_turn" in flags and bridge.poll() is None)
                require(model.requests == 2 and not model.rejected.is_set())
                read_reply(relay, owner, agent[1], event["id"], code=code)
                print("PASS verified signed Pi reply under same agent, channel and parent", flush=True)
            if after_reply:
                after_reply(model, env, work)
        finally:
            if bridge.poll() is None:
                bridge.terminate()
                try:
                    bridge.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    bridge.kill()
                    bridge.wait(timeout=5)
            monitor.join(timeout=2)
            print(f"Pi requests={model.requests}, rejected={model.rejected.is_set()}, "
                  f"result={','.join(model.diagnostics) or 'none'}, "
                  f"observations={','.join(sorted(flags)) or 'none'}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", required=True, action="store_true")
    parser.add_argument("--stage", required=True, type=Path)
    parser.add_argument("--tools", required=True, type=Path)
    parser.add_argument("--node", required=True, type=Path)
    args = parser.parse_args()
    if os.getuid() == 0 or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Run as the disposable unprivileged user with PrivateNetwork=yes.")
    os.umask(0o077)
    require(args.stage.stat().st_uid == os.getuid() and not args.stage.stat().st_mode & 0o077)
    acceptance_harnesses.verify(args.stage)
    with tempfile.TemporaryDirectory(prefix="buzz-pi-") as scratch:
        trial(Path(scratch), args)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"FAIL isolated Pi turn ({type(error).__name__}).")
