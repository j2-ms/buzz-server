#!/usr/bin/python3
"""Real Iron, Pi and Buzz with a disposable CA and a loopback HTTPS model."""
import argparse
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acceptance_pi as pi
from buzz_server import iron, iron_route, runtime
from buzz_server.errors import Error
from buzz_server.storage import atomic


class Control(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_CONNECT(self):
        self.server.contacted.set()
        self.send_error(503)

    def do_POST(self):
        if self.headers.get("Authorization") == "Bearer " + self.server.placeholder:
            self.server.contacted.set()
        self.send_response(204)
        self.end_headers()


def local_server(port=0):
    server = ThreadingHTTPServer(("127.0.0.1", port), Control)
    server.contacted = threading.Event()
    return server


class TLSModel(pi.Model):
    def __init__(self, root, args):
        super().__init__()
        self.base_url = f"https://localhost:{self.server_port}/v1"
        self.proxy_key = secrets.token_hex(24)
        self.connections = 0
        # The model and proxy share a synthetic trust root on this runner only.
        # A direct TLS connection would also work, making fallback observable.
        def openssl(*argv):
            subprocess.run(["/usr/bin/openssl", *argv], cwd=root, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=True)
        openssl("req", "-new", "-nodes", "-newkey", "rsa:2048", "-subj", "/CN=localhost",
                "-keyout", "model.key", "-out", "model.csr")
        atomic(root / "extensions", b"subjectAltName=DNS:localhost\nextendedKeyUsage=serverAuth\n")
        openssl("x509", "-req", "-days", "1", "-in", "model.csr", "-CA", args.ca,
                "-CAkey", args.key, "-set_serial", "42", "-extfile", "extensions", "-out", "model.pem")
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(root / "model.pem", root / "model.key")

    def get_request(self):
        stream, address = super().get_request()
        self.connections += 1
        stream.settimeout(5)
        return self.context.wrap_socket(stream, server_side=True), address


def plain_http(port, model):
    with pi.serving(local_server()) as server:
        server.placeholder = model.proxy_key
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("POST", f"http://localhost:{server.server_port}/v1/chat/completions",
                               body=b"{}", headers={"Authorization": "Bearer " + model.proxy_key})
            pi.require(connection.getresponse().status == 204 and server.contacted.is_set())
        finally:
            connection.close()


def outage(port, route, model, env, work):
    try:
        iron_route.environment(route, "pi")
    except Error as error:
        pi.require(error.code == "iron_unavailable")
    else:
        raise ValueError()
    # Simulate a failing gateway as well as a closed port. Observe the proxy
    # attempt and count every model TCP connection, even failed TLS handshakes.
    before = model.connections
    with pi.serving(local_server(port)) as failed:
        result = subprocess.run([env["PI_ACP_PI_COMMAND"], "--no-session", "--no-tools",
                                 "--no-extensions", "-p", "Synthetic outage check"],
                                env={k: v for k, v in env.items() if not k.startswith("BUZZ_")}, cwd=work,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=30)
        pi.require(failed.contacted.is_set() and result.returncode != 0)
    pi.require(model.connections == before and model.requests == 2 and not model.rejected.is_set())


@contextmanager
def gateway(root, args):
    with patch.object(Path, "home", return_value=root):
        binary = Path(iron.execute(args)["binary"])
    model = TLSModel(root, args)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    route = iron_route.select(f"http://127.0.0.1:{port}", "localhost", str(args.ca))
    # Only in a loopback-only namespace may Iron dial the local fixture.
    config = {"dns": {"enabled": False}, "metrics": {"listen": "127.0.0.1:0"},
              "proxy": {"http_listen": "127.0.0.1:0", "https_listen": "127.0.0.1:0",
                        "tunnel_listen": f"127.0.0.1:{port}", "upstream_deny_cidrs": []},
              "tls": {"mode": "mitm", "ca_cert": str(args.ca), "ca_key": str(args.key)},
              "transforms": [
                  # Only the model (localhost) receives the credential. The
                  # Buzz relay (127.0.0.1) also uses HTTP for channel discovery.
                  {"name": "allowlist", "config": {"rules": [
                      {"host": "127.0.0.1"},
                      {"host": "localhost", "methods": ["CONNECT"], "ports": [443, model.server_port]},
                      {"host": "localhost", "methods": ["POST"], "paths": ["/v1/chat/completions"]}
                  ]}},
                  {"name": "secrets", "config": {"secrets": [
                      {"source": {"type": "env", "var": "FIXTURE_CREDENTIAL"},
                       "replace": {"proxy_value": model.proxy_key, "match_headers": ["Authorization"]},
                       "rules": [{"host": "localhost", "require_tls": True, "methods": ["POST"],
                                  "paths": ["/v1/chat/completions"]}]}
                  ]}}
              ]}
    atomic(root / "iron.yaml", json.dumps(config).encode())
    env = {"SSL_CERT_FILE": str(args.ca), "FIXTURE_CREDENTIAL": model.key, "PATH": "/usr/bin:/bin"}
    proxy = subprocess.Popen([binary, "--config", root / "iron.yaml"], env=env, cwd=root,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop():
        if proxy.poll() is None:
            proxy.terminate()
            try:
                proxy.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proxy.kill()
                proxy.wait(timeout=5)

    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                iron_route.probe(route["proxy"], iron_route.DENIED, None)
                break
            except ConnectionRefusedError:
                pi.require(time.monotonic() < deadline and proxy.poll() is None)
                time.sleep(0.1)
        yield model, route, port, proxy, stop
    finally:
        stop()
        model.server_close()


def trial(root, args):
    with gateway(root, args) as (model, route, port, proxy, stop):
        def after_reply(server, worker_env, work):
            pi.require(server.requests == 2 and proxy.poll() is None)
            home = Path(worker_env["PI_CODING_AGENT_DIR"])
            pi.require(model.key not in (home / "models.json").read_text() and model.key not in json.dumps(worker_env))
            print("PASS Iron brokered both Pi requests with a disposable credential", flush=True)
            stop()
            outage(port, route, model, worker_env, work)
            print("PASS closed proxy prevented startup and Pi did not fall back on a 503", flush=True)

        print("PASS Iron denied an unlisted CONNECT destination", flush=True)
        plain_http(port, model)
        print("PASS plain HTTP retained only the placeholder", flush=True)
        pi.trial(root, args, model_factory=lambda: model, iron=route, after_reply=after_reply)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    for field in ("stage", "tools", "node", "archive", "key", "ca"):
        parser.add_argument("--" + field, type=Path, required=True)
    args = parser.parse_args()
    args.iron_operation = "install"
    if os.getuid() == 0 or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Run as the disposable unprivileged user with PrivateNetwork=yes.")
    os.umask(0o077)
    for path in (args.stage, args.key):
        pi.require(path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o077)
    # Staged, integrity-checked npm packages stand in for the root-owned
    # system installation. Exercise the production probes and real clients.
    pi.acceptance_harnesses.verify(args.stage)
    with (tempfile.TemporaryDirectory(prefix="buzz-iron-") as root,
          patch("buzz_server.pi.package_version"),
          patch.object(runtime, "node_version", return_value=runtime.read_node_version(args.node))):
        trial(Path(root), args)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        frames = traceback.extract_tb(error.__traceback__)
        locations = ", ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames if f.filename.endswith(".py"))
        sys.exit(f"FAIL isolated Iron trial ({type(error).__name__}, {locations}).")
