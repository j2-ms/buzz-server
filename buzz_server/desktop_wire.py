"""One authenticated Desktop request per tailnet TCP connection."""
import contextlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import signal
import sys
import time

from . import desktop, desktop_access as access, desktop_service as service, release
from .errors import Error
from .storage import Store


# Leave time to report contention inside Desktop's 15-second handshake.
LOCK_WAIT = 1


def error_code(error):
    return "desktop_busy" if error.code in ("state_busy", "release_busy") else error.code


def receive(stream, limit):
    line = stream.readline(limit + 1)
    if not line.endswith(b"\n") or len(line) > limit:
        desktop.invalid()
    value = json.loads(line.decode())
    if not isinstance(value, dict):
        desktop.invalid()
    return value


def send(sock, frame):
    raw = json.dumps(frame, separators=(",", ":")).encode()
    if len(raw) > 2000000:
        desktop.invalid()
    sock.sendall(raw + b"\n")


def mac(key, message):
    return hmac.digest(bytes.fromhex(key), message.encode(), "sha256").hex()


def fixed(value, length):
    return isinstance(value, str) and len(value) == length and re.fullmatch("[0-9a-f]+", value)


def hello(store, host, peer, value):
    if type(value.get("v")) is not int or value["v"] != 1:
        raise Error("desktop_incompatible", "Check Desktop versions.")
    if value.get("host") != host["id"]:
        raise Error("desktop_host", "Host identity changed.")
    client = value.get("client")
    if (set(value) - {"key"} != {"v", "host", "client", "nonce"}
            or not fixed(client, 16) or not fixed(value["nonce"], 32)):
        desktop.invalid()
    with store.lock(wait=LOCK_WAIT):
        if "key" in value:
            if not fixed(value["key"], 64):
                desktop.invalid()
            return access.request(store, host, peer, client, value["key"])
        item = access.records(store).get(client)
        if not item or item["host"] != host["id"] or item["peer"] != peer["id"]:
            desktop.denied()
        return item


def execute(args, store, host, client, item, body):
    prefix = release.location()
    guard = release.locked(prefix, shared=True, wait=LOCK_WAIT) if prefix else contextlib.nullcontext()
    with guard, store.lock(wait=LOCK_WAIT):
        # Network reads and lock acquisition have a shared deadline. Once
        # admitted, use the lifecycle's own subprocess deadlines and cleanup.
        signal.alarm(0)
        if prefix:
            release.binding(release.manifest(prefix), args.state_dir, args.unit_dir)
            if (prefix / "active/app.pyz").resolve() != Path(sys.argv[0]).absolute():
                raise Error("desktop_restart", "Run buzz-server desktop restart after a CLI upgrade.")
        # Check again after the challenge, serialized with approval, revocation
        # and the entire lifecycle operation. No lock held over network I/O.
        clients = access.records(store)
        if clients.get(client) != item:
            desktop.denied()
        if json.loads(body) == {"protocol": 1, "action": "cancel"}:
            if "code" not in item:
                desktop.denied()
            del clients[client]
            access.save(store, clients)
            return {"cancelled": True}
        grants = access.grants(store, item)
        request = desktop.parse(body.encode())
        data = desktop.dispatch(store, grants, request)
        if request["action"] == "probe":
            data.update(peer=host["id"], name=host["name"])
        return data


def session(args, sock, host, peer):
    store = Store(args.state_dir)
    with sock.makefile("rb") as stream:
        start = receive(stream, 1024)
        item = hello(store, host, peer, start)
        if "key" in start:
            send(sock, item)
            return
        challenge = secrets.token_hex(32)
        key = item["key"]
        send(sock, {"challenge": challenge, "mac": mac(key, f"hello:{start['nonce']}:{challenge}")})
        frame = receive(stream, 270336)
        body = frame.get("body")
        if (set(frame) != {"body", "mac"} or not isinstance(body, str) or len(body.encode()) > 131072
                or not fixed(frame["mac"], 64)
                or not hmac.compare_digest(frame["mac"], mac(key, f"request:{challenge}:{body}"))):
            desktop.denied()
    result = {"schema_version": 1, "operation": "desktop"}
    try:
        result.update(ok=True, data=execute(args, store, host, start["client"], item, body))
    except Error as error:
        result.update(ok=False, error={"code": error_code(error)})
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, RecursionError):
        result.update(ok=False, error={"code": "local_failure"})
    response = json.dumps(result, separators=(",", ":"))
    send(sock, {"body": response, "mac": mac(key, f"response:{challenge}:{response}")})


def handle(args, sock, host, address):
    sock.settimeout(10)
    try:
        session(args, sock, host, service.peer(address, host))
    except Error as error:
        code = error_code(error)
        send(sock, {"error": code if code.startswith("desktop_") else "desktop_denied"})
    except (ValueError, TypeError, KeyError, RecursionError):
        send(sock, {"error": "desktop_request"})


def expired(*_):
    raise TimeoutError("Desktop handshake timed out")


def serve(args):
    if not args.json or not release.location() or not os.environ.get("NOTIFY_SOCKET"):
        raise Error("desktop_manager", "Start Desktop management with buzz-server desktop enable.")
    host = service.local()
    with service.listener(host) as listener:
        listener.settimeout(1)
        service.ready()
        check = time.monotonic() + 30
        children = set()
        while True:
            if time.monotonic() >= check:
                if not service.current(listener, host):
                    raise Error("desktop_host", "Reconnecting to Tailscale.")
                check = time.monotonic() + 30
            children = {pid for pid in children if not os.waitpid(pid, os.WNOHANG)[0]}
            try:
                sock, address = listener.accept()
            except TimeoutError:
                continue
            # Lifecycle helpers use process signals. Keep each client in a
            # separate, bounded process in the service's own control group.
            with sock:
                if len(children) >= 8:
                    continue
                pid = os.fork()
                if pid:
                    children.add(pid)
                    continue
                try:
                    listener.close()
                    signal.signal(signal.SIGALRM, expired)
                    signal.alarm(30)
                    handle(args, sock, host, address)
                finally:
                    os._exit(0)
