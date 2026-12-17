#!/usr/bin/python3
"""One offline Codex turn, inside the isolated acceptance_harnesses runner.

A signed owner mention traverses buzz-acp -> codex-acp -> Codex app-server
-> loopback Responses API. The default verifies a text turn only. Use
--signed-reply to also require a signed reply from the scoped Buzz thread MCP tool.
No host credentials, login or external model traffic.

In https://github.com/j2-ms/buzz-server/actions/runs/50119943128 the pinned
Codex returned "not permitted" from exec_command and completed the turn
without a reply. Keep the same sandbox and require actual relay readback
for --signed-reply, even when the adapter reports end_turn.
"""
import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acceptance_harnesses
from acceptance_reply import TrialRelay, mention, require, stage
from buzz_server import identity, runtime, worker_payload
from buzz_server.storage import Store, atomic


SEARCH = "search_buzz_fixture"
CALL = "call_buzz_fixture"
NAMESPACE = "mcp__buzz_thread"
REPLY = "Signed Codex fixture reply"


def has_reply(tools):
    return any(tool.get("type") == "namespace" and tool.get("name") == NAMESPACE
               and any(child.get("name") == "reply" for child in tool["tools"]) for tool in tools)


def call_reply(model):
    require(re.fullmatch("[0-9a-f]{64}", model.parent))
    model.tool = NAMESPACE + "/reply"
    return {"type": "function_call", "call_id": CALL, "namespace": NAMESPACE, "name": "reply",
            "arguments": json.dumps({"parent": model.parent, "content": REPLY})}


def completion():
    return {"type": "message", "role": "assistant", "id": "msg_fixture",
            "content": [{"type": "output_text", "text": "Disposable turn complete."}]}


def next_item(model, body):
    with model.lock:
        model.requests += 1
        if model.requests == 1:
            require(any(model.token in json.dumps(item) for item in body["input"] if item.get("role") == "user"))
            if not model.signed_reply:
                return completion()
            require(any(model.parent in json.dumps(item) for item in body["input"] if item.get("role") == "user"))
            # Codex defers MCP tools when the Responses model supports tool search.
            # https://github.com/openai/codex/blob/rust-v0.160.1/codex-rs/core/tests/suite/rmcp_client.rs#L1081-L1110
            if has_reply(body["tools"]):
                return call_reply(model)
            require(any(tool.get("type") == "tool_search" for tool in body["tools"]))
            model.searched = True
            model.tool = "tool_search"
            return {"type": "tool_search_call", "call_id": SEARCH, "execution": "client",
                    "arguments": {"query": "buzz_thread reply"}}
        require(model.signed_reply)
        if model.searched and model.requests == 2:
            tools, = [item["tools"] for item in body["input"] if item.get("type") == "tool_search_output"
                      and item.get("call_id") == SEARCH]
            require(has_reply(tools))
            return call_reply(model)
        require(model.requests == 2 + model.searched)
        output, = [item["output"] for item in body["input"] if item.get("type") == "function_call_output"
                   and item.get("call_id") == CALL]
        # Retain only static diagnostics. Output can contain private material.
        sample = json.dumps(output).lower()
        model.diagnostics = [token for token in ("permission denied", "denied", "not permitted", "not found",
                             "private key", "connection refused", "authentication", "invalid", "timeout",
                             "error", "failed", "rejected", "accepted", "sent", "mcp", "cancelled",
                             "approval", "transport", "completed", "unconfirmed", "tool call", "closed") if token in sample]
        return completion()


class Responses(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        model = self.server
        try:
            length = int(self.headers.get("Content-Length", "0"))
            require(0 < length <= 8 * 1024 * 1024)
            body = json.loads(self.rfile.read(length))
            require(self.path == "/v1/responses" and not self.headers.get("Authorization"))
            require(body.get("stream") is True and body.get("model") == "gpt-5.5")
            item = next_item(model, body)
        except (LookupError, ValueError, TypeError, AttributeError):
            model.rejected.set()
            self.send_error(400)
            return
        response_id = f"resp_fixture_{model.requests}"
        # Match the pinned Codex Responses fixture.
        # https://github.com/openai/codex/blob/rust-v0.160.1/codex-rs/core/tests/common/responses.rs
        events = [
            {"type": "response.created", "response": {"id": response_id}},
            {"type": "response.output_item.done", "item": item},
            {"type": "response.completed", "response": {"id": response_id,
                "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}},
        ]
        data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Model(ThreadingHTTPServer):
    def __init__(self, signed_reply):
        super().__init__(("127.0.0.1", 0), Responses)
        self.signed_reply = signed_reply
        self.token = secrets.token_hex(16)
        self.parent = None
        self.searched = False
        self.tool = "none"
        self.diagnostics = []
        self.lock = threading.Lock()
        self.requests = 0
        self.rejected = threading.Event()

    def handle_error(self, *_):
        self.rejected.set()


@contextmanager
def serving(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=5)


def prepare(root, tools, packages, node, relay, agent, owner, model):
    bins = packages / "node_modules/.bin"
    store = Store(root / "state")
    directory = store.directory("trial")
    atomic(directory / "identity.key", agent[0].encode())
    prompt = (b"Reply to the fixture owner in the same thread using Buzz." if model.signed_reply
              else b"Disposable text-only trial. Do not use tools.")
    atomic(directory / "user-prompt.txt", prompt)
    definition = {"relay_url": relay.url, "owner": owner[1], "prompt_file": str(directory / "user-prompt.txt"),
                  "profile": {"name": "Fixture agent", "avatar": "", "about": ""},
                  "provider": {"kind": "codex-managed"},
                  "harness": {"kind": "codex", "command": runtime.ADAPTERS["codex"]}}
    # Store the production command before substituting verified test paths for launch.
    doc = {"id": "trial", "identity": agent[1], "config": definition,
           "version": 1, "revision": 1, "desired": "running"}
    store.save(doc)
    atomic(tools / "worker.pyz", worker_payload.build())
    # Redirect the fixed entry points to the exact packages checked by
    # acceptance_harnesses.verify. No host tools or settings are selected.
    with (patch.dict(runtime.ADAPTERS, {"codex": str(bins / "codex-acp")}),
          patch.dict(runtime.LOGIN, {"codex": (str(bins / "codex"),)}),
          patch.object(runtime, "check_system_tool")):
        cmd, env, work = runtime.prepare(store, doc, tools=tools)
    env["PATH"] = f"{tools}:{node.parent}:{bins}:/usr/bin:/bin"
    env["RUST_LOG"] = "buzz_acp=info,pool::prompt=info"
    server = json.loads(env["CODEX_CONFIG"])["mcp_servers"]["buzz_thread"]
    settings = f"""model = "gpt-5.5"
model_provider = "fixture"
check_for_update_on_startup = false
# The disposable operator approves only the scoped tool on this loopback relay.
[mcp_servers.buzz_thread]
command = {json.dumps(server["command"])}
args = {json.dumps(server["args"])}
[mcp_servers.buzz_thread.tools.reply]
approval_mode = "approve"
[model_providers.fixture]
name = "Disposable"
base_url = "http://127.0.0.1:{model.server_port}/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0
"""
    atomic(Path(env["CODEX_HOME"]) / "config.toml", settings.encode())
    return cmd, env, work


def watch(stream, finished, flags):
    # Keep only fixed outcomes. Do not expose any subprocess data on failure.
    categories = (b"session_prompt error", b"authentication required", b"session/new",
                  b"agent failed to spawn", b"invalid params", b"connection refused", b"no such file")
    with stream:
        while line := stream.readline(8192):
            for label in categories:
                if label in line.lower():
                    flags.add(label.decode())
            if b"turn complete for " in line and b": end_turn" in line:
                flags.add("end_turn")
                finished.set()
    finished.set()


def trial(root, args):
    tools = root / "tools"
    stage(args.tools, tools)
    (tools / "goose").unlink()
    agent, owner, outsider = identity.generate(), identity.generate(), identity.generate()
    with (serving(TrialRelay(root, agent[1], owner[1], outsider[1])) as relay,
          serving(Model(args.signed_reply)) as model):
        cmd, env, work = prepare(root, tools, args.stage.resolve(), args.node, relay, agent, owner, model)
        print("PASS verified tools, isolated Codex home and loopback model", flush=True)
        bridge = subprocess.Popen(cmd, env=env, cwd=work, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        finished = threading.Event()
        flags = set()
        monitor = threading.Thread(target=watch, args=(bridge.stderr, finished, flags), daemon=True)
        monitor.start()
        try:
            require(relay.ready.wait(15) and bridge.poll() is None)
            event = mention(tools, relay, owner, agent[1], "Disposable Codex trial " + model.token)
            if model.signed_reply:
                model.parent = event["id"]
            relay.deliver(event)
            print("PASS verified and delivered a signed owner mention", flush=True)
            require(finished.wait(40) and "end_turn" in flags and bridge.poll() is None)
            require(not model.rejected.is_set())
            if not model.signed_reply:
                require(model.requests == 1)
                print("PASS pinned Codex text turn via buzz-acp (signed reply unverified)", flush=True)
                return
            require(model.requests == 2 + model.searched and model.tool == NAMESPACE + "/reply")
            reply, = relay.readback(owner, {"kinds": [9], "authors": [agent[1]]})
            require(reply["kind"] == 9 and reply["pubkey"] == agent[1] and reply["content"] == REPLY)
            require([t for t in reply["tags"] if t[0] == "h"] == [["h", relay.channel]])
            require([t for t in reply["tags"] if t[0] == "e"] == [["e", event["id"], "", "reply"]])
            print("PASS verified signed Codex reply under same agent, channel and parent", flush=True)
        finally:
            if bridge.poll() is None:
                bridge.terminate()
                try:
                    bridge.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    bridge.kill()
                    bridge.wait(timeout=5)
            monitor.join(timeout=2)
            print(f"Codex requests={model.requests}, rejected={model.rejected.is_set()}, "
                  f"searched={model.searched}, tool={model.tool}, result={','.join(model.diagnostics) or 'none'}, "
                  f"observations={','.join(sorted(flags)) or 'none'}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", required=True, action="store_true")
    parser.add_argument("--signed-reply", action="store_true", help="Require scoped MCP tool execution and signed reply")
    parser.add_argument("--stage", required=True, type=Path)
    parser.add_argument("--tools", required=True, type=Path)
    parser.add_argument("--node", required=True, type=Path)
    args = parser.parse_args()
    if os.getuid() == 0 or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Run as the disposable unprivileged user with PrivateNetwork=yes.")
    os.umask(0o077)
    require(args.stage.stat().st_uid == os.getuid() and not args.stage.stat().st_mode & 0o077)
    acceptance_harnesses.verify(args.stage)
    with tempfile.TemporaryDirectory(prefix="buzz-codex-") as scratch:
        trial(Path(scratch), args)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"FAIL isolated Codex turn ({type(error).__name__}).")
