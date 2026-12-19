"""The opt-in Desktop listener belongs to the operator's user manager."""
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess

from . import release
from .account_process import run
from .errors import Error
from .runtime import notify_startup
from .storage import Store, private_dir, read_private
from .supervisor import Systemd, cgroup_empty, quote


UNIT = "buzz-remote-agents.service"  # Outside the buzz-server-AGENT namespace.
PORT = 47638
TAILNET = ipaddress.IPv4Network("100.64.0.0/10")
DEVICE = b"tailscale0\0"


def _tailscale(*args):
    # Bounded stdout, no inherited credentials, no terminal or raw diagnostics.
    try:
        result = run(["/usr/bin/tailscale", *args], env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                     cwd="/", umask=0o077, stdin=subprocess.DEVNULL, timeout=5)
        if not result.returncode:
            return json.loads(result.stdout)
    except FileNotFoundError:
        raise Error("tailscale_missing", "Install Tailscale at /usr/bin/tailscale and join your tailnet first.") from None
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        pass
    raise Error("tailscale_unavailable", "Check tailscaled and run tailscale status as the operator.")


def _node(ident, name, ip):
    if (not isinstance(ident, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", ident)
            or not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", name)):
        raise ValueError
    return {"id": ident, "name": name.removesuffix(".").lower(), "ip": ip}


def local():
    status = _tailscale("status", "--json", "--peers=false")
    try:
        if status["BackendState"] == "Running":
            node = status["Self"]
            for ip in node["TailscaleIPs"]:
                if isinstance(ip, str) and ipaddress.ip_address(ip) in TAILNET:
                    return _node(node["ID"], node["DNSName"], ip)
    except (KeyError, TypeError, ValueError):
        pass
    raise Error("tailscale_offline", "Run tailscale status. Join your tailnet with a Tailscale IPv4 address first.")


def peer(address, host):
    """Identify the actual TCP peer. Neither labels nor user identity convey access."""
    ip, port = address
    try:
        if ip != host["ip"] and ipaddress.IPv4Address(ip) in TAILNET:
            node = _tailscale("whois", "--json", f"{ip}:{port}")["Node"]
            # A subnet route advertised by a peer is not the peer itself.
            if (node["StableID"] != host["id"] and isinstance(node["Addresses"], list)
                    and f"{ip}/32" in node["Addresses"]):
                # Don't authorize against a cached identity during the
                # interval before the listener notices a network change.
                if local() != host:
                    raise Error("desktop_host", "The host's Tailscale identity changed. Reconnect.")
                return _node(node["StableID"], node["Name"], ip)
    except (KeyError, TypeError, ValueError):
        pass
    raise Error("desktop_denied", "Tailscale could not verify a remote device for this connection.")


def listener(host):
    # An IP-only bind would accept local connections and packets arriving
    # over other interfaces. Never fall back when the device bind fails.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, DEVICE)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host["ip"], PORT))
        sock.listen(16)
        return sock
    except (AttributeError, OSError):
        sock.close()
        raise Error("desktop_bind", f"Check the tailscale0 interface and whether TCP port {PORT} is in use.") from None


def current(sock, host):
    # An interface can be recreated with the same name and address but a
    # different interface index. Restart to bind the new interface.
    try:
        return sock.getsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, 16) == DEVICE and local() == host
    except (Error, OSError):
        return False


def ready():
    if not os.environ.get("NOTIFY_SOCKET"):
        raise Error("desktop_manager", "Start Desktop management with buzz-server desktop enable.")
    notify_startup("listening", ready=True)


class DesktopUnit(Systemd):
    """Share the user manager's fragment, drop-in, reload and verified stop checks."""
    @staticmethod
    def name(ident):
        return UNIT

    def content(self, ident):
        prefix = release.location()
        if not prefix:
            raise Error("not_installed", "Install a Buzz Server release and use its launcher to manage Desktop access.")
        argv = (prefix / "bin/buzz-server", "--json", "--state-dir", self.store.root,
                "--unit-dir", self.unit_dir, "desktop", "serve")
        if any("\r" in str(part) or "\n" in str(part) for part in argv):
            raise Error("installation_binding", "Use installation and data paths without line breaks.")
        command = " ".join(quote(part) for part in argv)
        # Dedicated operations still use the fixed, noninteractive sudo
        # boundary. NoNewPrivileges would prevent existing authorization.
        return ("[Unit]\nDescription=Buzz Server remote agents over Tailscale\nStartLimitIntervalSec=0\n"
                "[Service]\nType=notify\nNotifyAccess=main\nTimeoutStartSec=15\n"
                f"ExecStart=:{command}\nUMask=0077\nKillMode=control-group\nTimeoutStopSec=10\n"
                "Restart=always\nRestartSec=10\nStandardOutput=null\nStandardError=null\n"
                "[Install]\nWantedBy=default.target\n").encode()

    def read_owned(self, ident):
        private_dir(self.unit_dir, allow_readable=True)
        saved = read_private(self.unit_dir / UNIT)
        if saved != self.content(ident):
            raise Error("unit_conflict", f"Check {UNIT} for changes or a different Buzz Server installation.")
        return saved

    def inspect(self, ident, missing=False):
        state = super().inspect(ident, missing)
        if state["LoadState"] == "not-found":
            if (state.get("ActiveState") not in {"inactive", "failed"} or state.get("MainPID") != "0"
                    or state.get("FragmentPath") != "" or state.get("DropInPaths") != ""
                    or "ControlGroup" not in state or not cgroup_empty(state["ControlGroup"])):
                raise Error("unit_conflict", f"Check systemctl --user status {UNIT} before proceeding.")
        else:
            self.read_owned(ident)
        return state


def manage(args, action):
    store = Store(args.state_dir)
    # Serialize changes without blocking request handlers or agent recovery.
    fd = os.open(store.root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return _manage(DesktopUnit(store, args.unit_dir), action)
    finally:
        os.close(fd)


def _manage(unit, action):
    result = {"enabled": False, "active": False, "host": None, "port": PORT, "issue": None}
    state = unit.inspect("desktop", missing=True)
    missing = state["LoadState"] == "not-found"
    if missing:
        path = unit.unit_dir / UNIT
        if path.exists() or path.is_symlink():
            raise Error("unit_conflict", f"Check {UNIT} and run systemctl --user daemon-reload before retrying.")
    if action == "disable":
        if not missing:
            unit.stop("desktop")
            unit.remove("desktop")
        return result
    if action == "restart" and state.get("UnitFileState") != "enabled":
        raise Error("desktop_disabled", "Enable management first with buzz-server desktop enable.")
    try:
        result["host"] = local()
    except Error as error:
        if action != "status":
            raise
        result["issue"] = str(error)
    if action == "enable":
        if missing:
            with listener(result["host"]):
                pass  # Check the interface and port before installing anything.
            unit.install("desktop", new=True)
        unit.set_enabled("desktop", True)
    if action in {"enable", "restart"}:
        try:
            unit.call("start" if action == "enable" else "restart", UNIT)
        except Error:
            raise Error("desktop_start", "Startup was not confirmed. Check buzz-server desktop status. "
                        "Use buzz-server desktop disable to stop retries.") from None
        state = unit.inspect("desktop")
    result["enabled"] = state.get("UnitFileState") == "enabled"
    result["active"] = state["ActiveState"] == "active" and state["MainPID"] != "0"
    if action != "status" and not (result["enabled"] and result["active"]):
        raise Error("desktop_start", f"Check systemctl --user status {UNIT} and buzz-server desktop status.")
    return result
