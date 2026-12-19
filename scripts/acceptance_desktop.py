"""Two disposable CLI fixtures. Node supplies the real plugin and loopback sockets."""
import argparse
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from buzz_server import desktop_service, desktop_wire
from test_account_cli import DedicatedCliTests


def reply(value):
    print(json.dumps(value), flush=True)


def fixture(name):
    host = dict(id="n" + name, name=name + ".test", ip="100.64.0.1" if name == "studio" else "100.64.0.2")
    device = dict(id="nDesktop", name="desktop.test", ip="100.64.0.3")
    cli = DedicatedCliTests()
    cli.setUp()
    try:
        cli.initial_identity = ("ab" if name == "studio" else "cd") * 32
        args = SimpleNamespace(state_dir=cli.store.root, unit_dir=cli.units)
        with (socket.socket() as server, patch.object(desktop_service, "local", return_value=host),
              patch.object(desktop_service, "peer", return_value=device)):
            server.bind(("127.0.0.1", 0))
            server.listen()
            reply(server.getsockname()[1])
            while True:
                ready, _, _ = select.select([server, sys.stdin], [], [], 20)
                if server in ready:
                    sock, address = server.accept()
                    with sock:
                        desktop_wire.handle(args, sock, host, address)
                elif sys.stdin in ready:
                    line = sys.stdin.readline()
                    if not line:
                        return
                    cmd, *values = json.loads(line)
                    if cmd == "approve":
                        reply(cli.call("desktop", "approve", *values, "--grant", "assistant=fixture", "--yes"))
                    elif cmd == "revoke":
                        reply(cli.call("desktop", "revoke", *values))
                    elif cmd == "list":
                        reply(cli.call("list"))
                    else:
                        raise AssertionError("Unexpected operator operation")
                else:
                    raise TimeoutError("Loopback fixture idle")
    finally:
        cli.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("--fixture", choices=("studio", "spare"))
    options = parser.parse_args()
    if not os.getuid():
        raise SystemExit("Run as an unprivileged test user.")
    if options.fixture:
        fixture(options.fixture)
    else:
        subprocess.run(["node", str(ROOT / "tests/desktop-loopback.mjs"), sys.executable], check=True, timeout=80)
