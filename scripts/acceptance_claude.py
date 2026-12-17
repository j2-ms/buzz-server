#!/usr/bin/python3
"""Disposable Claude Code ACP turn with an authenticated loopback Messages gateway.

Run only in the unprivileged PrivateNetwork=yes acceptance_harnesses unit.
The gateway issues its own temporary credential. No Anthropic login, external
model or shared user settings. With --signed-reply only the worker's
reply tool gets a disposable per-account rule and
the trial requires a real Buzz CLI tool call and signed threaded readback.
"""
import argparse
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
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acceptance_harnesses
from acceptance_codex import serving, watch
from acceptance_reply import TrialRelay, mention, require, stage
from buzz_server import identity, runtime, worker_payload
from buzz_server.storage import Store, atomic


CALL = "toolu_buzz_fixture"
REPLY = "Signed Claude fixture reply"


TOOL = "mcp__buzz_thread__reply"


def block(model, body):
    text = {"type": "text", "text": "Disposable turn complete."}
    result = [part for msg in body["messages"] if isinstance(msg["content"], list)
              for part in msg["content"] if part.get("type") == "tool_result" and part.get("tool_use_id") == CALL]
    tools = {tool.get("name") for tool in body.get("tools", [])}
    with model.lock:
        if result:
            require(len(result) == 1 and model.tool_sent and not model.tool_returned)
            model.tool_returned = True
            # Only fixed categories survive the request, never raw tool output.
            output = json.dumps(result[0].get("content", ""))[:8192].lower()
            model.diagnostics = [token for token in ("permission", "denied", "not permitted",
                                 "not found", "private key", "connection refused", "accepted",
                                 "exit code", "error", "failed", "invalid", "missing", "required",
                                 "refused", "rejected", "rejection", "cancel", "blocked", "not allowed",
                                 "declined", "approved", "approval", "unable", "doesn't", "unrecognized",
                                 "bash", "shell", "environment", "tool", "auth", "validation", "input",
                                 "directory", "path", "sandbox", "operation", "read-only", "filesystem",
                                 "access", "file", "argument", "cli", "buzz", "buzz_private_key",
                                 "credential", "key", "relay", "network", "timed out", "event_id",
                                 "erofs", "system", "available", "command", "execute", "edit",
                                 "plan mode", "mode", "write", "protected", "support", "only allowed")
                                 if token in output]
            model.tool_failed = result[0].get("is_error", False) is not False
            return text
        # Background requests such as a title suggestion cannot qualify a turn.
        if not tools or not any(model.nonce in json.dumps(msg["content"]) for msg in body["messages"]
                                if msg["role"] == "user"):
            model.auxiliary += 1
            return text
        require(not model.received)
        model.received = True
        if not model.signed:
            return text
        parent_present = any(model.parent in json.dumps(msg["content"]) for msg in body["messages"]
                             if msg["role"] == "user")
        print(f"Claude reply advertised={TOOL in tools}, search={'ToolSearch' in tools}, "
              f"parent present={parent_present}", flush=True)
        require(TOOL in tools and re.fullmatch("[0-9a-f]{64}", model.parent) and parent_present)
        model.tool_sent = True
        return {"type": "tool_use", "id": CALL, "name": TOOL,
                "input": {"parent": model.parent, "content": REPLY}}


def response(body, content):
    # https://platform.claude.com/docs/en/build-with-claude/streaming
    message = {"id": "msg_" + secrets.token_hex(12), "type": "message", "role": "assistant",
               "model": body["model"], "content": [], "stop_reason": None, "stop_sequence": None,
               "usage": {"input_tokens": 1, "output_tokens": 1}}
    tool = content["type"] == "tool_use"
    reason = "tool_use" if tool else "end_turn"
    if not body.get("stream"):
        return "application/json", json.dumps({**message, "content": [content], "stop_reason": reason}).encode()
    start = {**content, "input": {}} if tool else {"type": "text", "text": ""}
    delta = ({"type": "input_json_delta", "partial_json": json.dumps(content["input"])} if tool
             else {"type": "text_delta", "text": content["text"]})
    events = [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": start},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": reason, "stop_sequence": None},
         "usage": {"output_tokens": 1}},
        {"type": "message_stop"},
    ]
    return "text/event-stream", "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


class Messages(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        model = self.server
        path = urlsplit(self.path).path
        if path not in {"/v1/messages", "/v1/messages/count_tokens"}:
            self.send_error(404)
            return
        if not secrets.compare_digest(self.headers.get("Authorization", ""), "Bearer " + model.credential):
            model.unauthorized.set()
            self.send_error(401)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            require(0 < length <= 8 * 1024 * 1024)
            body = json.loads(self.rfile.read(length))
            if path.endswith("/count_tokens"):
                mime, data = "application/json", b'{"input_tokens":1}'
            else:
                mime, data = response(body, block(model, body))
        except (LookupError, ValueError, TypeError, AttributeError):
            model.rejected.set()
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Gateway(ThreadingHTTPServer):
    def __init__(self, signed):
        super().__init__(("127.0.0.1", 0), Messages)
        self.credential = secrets.token_hex(32)
        self.nonce = secrets.token_hex(16)
        self.signed = signed
        self.parent = None
        self.lock = threading.Lock()
        self.received = self.tool_sent = self.tool_returned = self.tool_failed = False
        self.auxiliary = 0
        self.diagnostics = []
        self.rejected = threading.Event()
        self.unauthorized = threading.Event()

    def handle_error(self, *_):
        self.rejected.set()


def prepare(root, tools, args, relay, agent, owner, model):
    modules = args.stage.resolve() / "node_modules"
    bins = modules / ".bin"
    cli = modules / "@anthropic-ai/claude-agent-sdk-linux-x64/claude"
    store = Store(root / "state")
    directory = store.directory("trial")
    atomic(directory / "identity.key", agent[0].encode())
    prompt = (b"Reply to the fixture owner in the same thread using Buzz." if model.signed
              else b"Disposable text-only trial. Do not use tools.")
    atomic(directory / "user-prompt.txt", prompt)
    definition = {"relay_url": relay.url, "owner": owner[1], "prompt_file": str(directory / "user-prompt.txt"),
                  "profile": {"name": "Fixture agent", "avatar": "", "about": ""},
                  "provider": {"kind": "claude-code-managed"},
                  "harness": {"kind": "claude-code", "command": runtime.ADAPTERS["claude-code"]}}
    doc = {"id": "trial", "identity": agent[1], "config": definition,
           "version": 1, "revision": 1, "desired": "running"}
    store.save(doc)
    atomic(tools / "worker.pyz", worker_payload.build())
    # The upstream scratch packages are verified in main, as in the ACP smoke test.
    with (patch.dict(runtime.ADAPTERS, {"claude-code": str(bins / "claude-agent-acp")}),
          patch.dict(runtime.LOGIN, {"claude-code": (str(cli),)}), patch.object(runtime, "check_system_tool")):
        cmd, env, work = runtime.prepare(store, doc, tools=tools)
    # https://code.claude.com/docs/en/llm-gateway
    env.update(PATH=f"{tools}:{args.node.parent}:{bins}:/usr/bin:/bin", RUST_LOG="buzz_acp=info,pool::prompt=info",
               ANTHROPIC_BASE_URL=f"http://127.0.0.1:{model.server_port}", ANTHROPIC_AUTH_TOKEN=model.credential)
    if model.signed:
        # The synthetic gateway implements tool use but not deferred tool search.
        env["ENABLE_TOOL_SEARCH"] = "false"
        # Exercise native user-scope setup with synthetic login settings.
        setup = {k: v for k, v in env.items() if k != "BUZZ_PRIVATE_KEY"}
        subprocess.run([cli, "mcp", "add", "--scope", "user", "buzz_thread", "--", "/usr/bin/python3", "-I",
                        str(tools / "worker.pyz"), "--reply-tool", str(store.root), doc["id"]],
                       cwd=work, env=setup, timeout=20, check=True, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        settings = {"permissions": {"allow": [TOOL]}}
        atomic(Path(env["CLAUDE_CONFIG_DIR"]) / "settings.json", json.dumps(settings).encode())
        print("PASS Claude user-scoped reply tool registered", flush=True)
    return cmd, env, work


def trial(root, args):
    tools = root / "tools"
    stage(args.tools, tools)
    (tools / "goose").unlink()
    agent, owner, outsider = identity.generate(), identity.generate(), identity.generate()
    with (serving(TrialRelay(root, agent[1], owner[1], outsider[1])) as relay,
          serving(Gateway(args.signed_reply)) as model):
        cmd, env, work = prepare(root, tools, args, relay, agent, owner, model)
        bridge = subprocess.Popen(cmd, env=env, cwd=work, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        finished = threading.Event()
        flags = set()
        monitor = threading.Thread(target=watch, args=(bridge.stderr, finished, flags), daemon=True)
        monitor.start()
        try:
            require(relay.ready.wait(15) and bridge.poll() is None)
            event = mention(tools, relay, owner, agent[1], "Disposable Claude trial " + model.nonce)
            model.parent = event["id"]
            relay.deliver(event)
            print("PASS delivered verified signed owner mention to Claude bridge", flush=True)
            require(finished.wait(50) and "end_turn" in flags and bridge.poll() is None)
            require(model.received and not model.unauthorized.is_set() and not model.rejected.is_set())
            if not model.signed:
                print("PASS Claude Code text turn using loopback gateway (signed reply unverified)", flush=True)
                return
            replies = relay.readback(owner, {"kinds": [9], "authors": [agent[1]]})
            print(f"Claude signed relay readback count={len(replies)}", flush=True)
            require(model.tool_sent and model.tool_returned and not model.tool_failed)
            reply, = replies
            require(reply["kind"] == 9 and reply["pubkey"] == agent[1] and reply["content"] == REPLY)
            require([t for t in reply["tags"] if t[0] == "h"] == [["h", relay.channel]])
            require([t for t in reply["tags"] if t[0] == "e"] == [["e", event["id"], "", "reply"]])
            print("PASS verified signed Claude Code reply under the original agent, channel and parent", flush=True)
        finally:
            if bridge.poll() is None:
                bridge.terminate()
                try:
                    bridge.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    bridge.kill()
                    bridge.wait(timeout=5)
            monitor.join(timeout=2)
            print(f"Claude gateway received={model.received}, auxiliary={model.auxiliary}, "
                  f"unauthorized={model.unauthorized.is_set()}, rejected={model.rejected.is_set()}, "
                  f"tool_sent={model.tool_sent}, returned={model.tool_returned}, failed={model.tool_failed}, "
                  f"result={','.join(model.diagnostics) or 'none'}, observations={','.join(sorted(flags)) or 'none'}",
                  flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", required=True, action="store_true")
    parser.add_argument("--signed-reply", action="store_true", help="Require signed threaded readback via the worker reply tool")
    parser.add_argument("--stage", required=True, type=Path)
    parser.add_argument("--tools", required=True, type=Path)
    parser.add_argument("--node", required=True, type=Path)
    args = parser.parse_args()
    if os.getuid() == 0 or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Run as the disposable unprivileged user with PrivateNetwork=yes.")
    os.umask(0o077)
    require(args.stage.stat().st_uid == os.getuid() and not args.stage.stat().st_mode & 0o077)
    acceptance_harnesses.verify(args.stage)
    with tempfile.TemporaryDirectory(prefix="buzz-claude-") as scratch:
        trial(Path(scratch), args)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"FAIL isolated Claude Code turn ({type(error).__name__}).")
