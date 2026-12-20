"""Independent HTTPS Push monitor, incident receiver and existing checker."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import secrets
import ssl
import subprocess
import tempfile
from threading import Event, Thread
import time
from urllib.parse import parse_qs, urlsplit


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # Never log request paths.

    def accepted(self):
        body = b'{"ok":true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        server = self.server
        url = urlsplit(self.path)
        query = parse_qs(url.query, strict_parsing=True)
        name = server.routes.get(url.path)
        if (name is None or set(query) != {"status", "msg"} or len(query["msg"]) != 1
                or query["status"] not in (["up"], ["down"])):
            self.send_error(400)
            return
        if server.redirect and name == "new":
            server.redirects += 1
            self.send_response(302)
            self.send_header("Location", server.old_path)
            self.end_headers()
            return
        server.pings[name].append((query["status"][0], query["msg"][0]))
        server.last[name] = time.monotonic()
        server.missing[name].clear()
        self.accepted()

    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        if (self.path != self.server.hook or not 0 < size <= 8192
                or self.headers.get_content_type() != "application/json"):
            self.send_error(400)
            return
        self.server.events.append(json.loads(self.rfile.read(size)))
        self.accepted()


class Receiver(HTTPServer):
    """No access to the sender's state, schedule, wall clock or exit code."""

    def __init__(self, cert, key):
        self.cert = cert
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(cert, key)
        self.tokens = [secrets.token_hex(16) for _ in range(3)]
        old, new, hook = self.tokens
        self.routes = {"/api/push/" + old: "old", "/api/push/" + new: "new"}
        self.old_path = f"/api/push/{old}?status=up&msg=legacy"
        self.hook = "/hooks/" + hook
        self.connections = 0
        self.redirect = False
        self.redirects = 0
        self.events = []
        self.last = {}
        self.pings = {"old": [], "new": []}
        self.missing = {"old": Event(), "new": Event()}
        super().__init__(("127.0.0.1", 0), Handler)

    def get_request(self):
        sock, address = super().get_request()
        self.connections += 1
        sock.settimeout(2)
        return self.context.wrap_socket(sock, server_side=True), address

    def handle_error(self, request, client_address):
        # Tracebacks for malformed requests can include private URL fields.
        pass

    def service_actions(self):
        # Accelerated expiry keeps the test independent of the production interval.
        for name, when in self.last.items():
            if time.monotonic() - when > 1.5:
                self.missing[name].set()

    @contextmanager
    def existing_checker(self):
        ready, stop = Event(), Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            old = pool.submit(legacy_checker, self.server_address, self.old_path, self.cert, ready, stop)
            try:
                if not ready.wait(3):
                    raise AssertionError("No heartbeat from existing checker")
                yield
                if old.done() or self.missing["old"].is_set():
                    raise AssertionError("Existing monitor lost coverage")
            finally:
                stop.set()
            old.result(timeout=3)


def legacy_checker(address, path, cert, ready, stop):
    """An existing schedule with only its own URL and the test trust anchor."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=cert)
    while not stop.is_set():
        with closing(HTTPSConnection(*address, context=context, timeout=2)) as connection:
            connection.request("GET", path)
            response = connection.getresponse()
            if response.status != 200 or json.loads(response.read()) != {"ok": True}:
                raise ValueError("Legacy heartbeat rejected")
        ready.set()
        stop.wait(0.1)


@contextmanager
def monitoring(root):
    with tempfile.TemporaryDirectory(dir=root) as scratch:
        directory = Path(scratch)
        cert, key = directory / "receiver.pem", directory / "receiver.key"
        subprocess.run(["/usr/bin/openssl", "req", "-x509", "-newkey", "ec", "-nodes", "-days", "1",
                        "-pkeyopt", "ec_paramgen_curve:prime256v1", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=IP:127.0.0.1", "-addext", "basicConstraints=critical,CA:FALSE",
                        "-keyout", key, "-out", cert], check=True, timeout=5, env={"PATH": "/usr/bin:/bin"},
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with Receiver(cert, key) as receiver:
            base = f"https://127.0.0.1:{receiver.server_port}"
            receiver.kuma_file, receiver.hook_file = directory / "kuma", directory / "hook"
            receiver.kuma_file.write_text(base + "/api/push/" + receiver.tokens[1] + "?status=up&msg=OK&ping=\n")
            receiver.hook_file.write_text(base + receiver.hook + "\n")
            receiver.kuma_file.chmod(0o600)
            receiver.hook_file.chmod(0o600)
            serving = Thread(target=receiver.serve_forever, args=(0.03,), daemon=True)
            serving.start()
            try:
                yield receiver
            finally:
                receiver.shutdown()
                serving.join(3)
