#!/usr/bin/python3
"""Synthetic ACP adapter; no inference, login, tools or external connection.

Uses the same `goose acp` invocation boundary as the supported harness.
"""
import json
import os
from pathlib import Path
import sys
import uuid


def file_id(path):
    info = Path(path).stat()
    return [info.st_dev, info.st_ino]


def check_closed(pid, forbidden):
    """Compare open files by identity, regardless of descriptor renumbering."""
    for path in Path(f"/proc/{pid}/fd").iterdir():
        try:
            identity = file_id(path)
        except FileNotFoundError:
            # Includes our own, already closed directory listing descriptor.
            continue
        if identity in forbidden:
            raise AssertionError("A worker file reached a child process")


def serve(source, sink, on_prompt=None):
    for line in source:
        request = json.loads(line)
        method = request.get("method")
        if "id" not in request:
            continue
        if method == "initialize":
            result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": False},
                      "agentInfo": {"name": "buzz-synthetic-acp", "version": "1"}, "authMethods": []}
            # Marker contains no config or environment values.
            if os.environ.get("HOME"):
                Path(os.environ["HOME"], "fixture-acp-initialized").touch(mode=0o600)
                forbidden = Path(os.environ["HOME"], "observe-fds")
                if forbidden.exists():
                    check_closed("self", json.loads(forbidden.read_text()))
                assert not any(key in os.environ for key in ("GOOSE_PROVIDER", "GOOSE_MODEL", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"))
                assert os.environ.get("GOOSE_DISABLE_KEYRING") == "1"
                Path(os.environ["HOME"], "fixture-managed-acp-initialized").touch(mode=0o600)
        elif method == "session/new":
            result = {"sessionId": str(uuid.uuid4()), "models": {"currentModelId": "fixture-model", "availableModels": [{"modelId": "fixture-model", "name": "Synthetic"}]}}
        elif method == "session/prompt":
            home = Path.home()
            if (home / "observe-core").exists():
                marker = (home / "observe-core").read_text()
                params = request["params"]
                text = "\n".join(block.get("text", "") for block in params["prompt"])
                with (home / "observations").open("a") as output:
                    output.write(json.dumps([params["sessionId"], marker in text]) + "\n")
            if on_prompt:
                on_prompt(request["params"]["prompt"])
            result = {"stopReason": "end_turn"}
        else:
            result = {}
        sink.write(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}) + "\n")
        sink.flush()


if __name__ == "__main__":
    if sys.argv[1:] in (["acp", "--help"], ["configure", "--help"]):
        print(f"Usage: goose {sys.argv[1]} (synthetic fixture)")
        sys.exit(0)
    if sys.argv[1:] != ["acp"]:
        sys.exit(1)
    serve(sys.stdin, sys.stdout)
