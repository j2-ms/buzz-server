"""Private, machine-local monitoring settings and an atomic delivery journal."""
from contextlib import contextmanager
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import warnings

from . import fleet, monitor_timer
from .errors import Error
from .monitor_transport import endpoint
from .storage import agent_id, atomic, private_dir, read_private
from .terminal import notice


LIMIT = 160 * 1024
KINDS = ("kuma", "webhook")
UNSAFE = "Check permissions and the private monitor.json file. No settings or deliveries changed."


def machine():
    try:
        value = Path("/etc/machine-id").read_bytes().strip()
        if re.fullmatch(b"[0-9a-f]{32}", value) and value != b"0" * 32:
            return hashlib.sha256(b"buzz-server monitoring\0" + value).hexdigest()
    except OSError:
        pass
    raise Error("monitor_host", "A persistent Linux machine ID is required for host-specific monitoring.")


def alias(value):
    if not isinstance(value, str) or not re.fullmatch("[a-z][a-z0-9_-]{0,31}", value):
        raise Error("usage", "Use public aliases of 1–32 lowercase letters, digits, underscores or hyphens, starting with a letter.")
    return value


def validate(settings):
    if not isinstance(settings, dict) or set(settings) != {"host", "agents", "kuma", "webhook", "machine"}:
        raise Error("monitor_state", UNSAFE)
    alias(settings["host"])
    agents = settings["agents"]
    if not isinstance(agents, dict) or not 1 <= len(agents) <= 24:
        raise Error("usage", "Choose 1–24 agents with --agent ID=ALIAS. Only aliases leave this host.")
    for ident, name in agents.items():
        agent_id(ident)
        alias(name)
    if len(set(agents.values())) != len(agents):
        raise Error("usage", "Choose a different public alias for each agent.")
    for kind in KINDS:
        if settings[kind] is not None:
            endpoint(settings[kind], kind)
    if not any(settings[k] for k in KINDS):
        raise Error("usage", "Choose --kuma or --webhook for a hidden prompt, or supply private URL files.")
    if settings["machine"] != machine():
        raise Error("monitor_host", "Monitoring belongs to another host. Disable the timer and move the copied "
                    "monitor.json aside privately. Run setup with a separate Push monitor here.")


def hidden(label):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise Error("usage", "Use a terminal for hidden URL prompts or supply private URL files.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(label + " URL (hidden): ")
        except (EOFError, OSError, getpass.GetPassWarning):
            raise Error("monitor_endpoint", "Cannot read the URL privately. Use a mode 0600 file instead.") from None


def from_file(path):
    try:
        return read_private(path, 4098).decode("ascii").removesuffix("\n").removesuffix("\r")
    except (UnicodeError, Error):
        raise Error("monitor_endpoint", "Supply one HTTPS URL in a private, operator-owned file (mode 0600).") from None


def wizard(args):
    def ask(label):
        notice(label, kind="question")
        line = sys.stdin.readline()
        if not line:
            raise Error("usage", "Setup cancelled. No monitoring settings changed.")
        return line.strip()

    notice("Choose the names receivers may see. Leave an agent blank to skip it.", kind="heading")
    args.host = alias(ask("Public name for this host?"))
    args.through = args.deadlines = args.id = None
    args.attention = False
    agents = sorted({a["id"] for a in fleet.execute(args)["agents"]})
    if not agents:
        raise Error("not_found", "No managed agents found. Check buzz-server fleet or specify --agent ID=ALIAS.")
    for ident in agents:
        name = ask(f"Public alias for {ident}?")
        if name:
            args.agent.append(ident + "=" + alias(name))
    if not args.agent:
        raise Error("usage", "No agents selected. No monitoring settings changed.")
    args.kuma = ask("Use Uptime Kuma Push? [y/N]").lower() in {"y", "yes"}
    args.webhook = ask("Send incident webhooks? [y/N]").lower() in {"y", "yes"}


def settings(args):
    if (not args.json and sys.stdin.isatty() and sys.stderr.isatty() and not args.host and not args.agent
            and not (args.kuma or args.webhook or args.kuma_file or args.webhook_file)):
        wizard(args)
    agents = {}
    for pair in args.agent:
        ident, _, name = pair.partition("=")
        if ident in agents:
            raise Error("usage", "Choose each local agent only once.")
        agents[agent_id(ident)] = alias(name)
    result = {"host": alias(args.host), "agents": agents, "machine": machine()}
    for kind, title in zip(KINDS, ("Uptime Kuma Push", "Webhook")):
        path = getattr(args, kind + "_file")
        if getattr(args, kind):
            if args.json:
                raise Error("usage", "Use --kuma-file or --webhook-file for noninteractive setup.")
            result[kind] = hidden(title)
        else:
            result[kind] = from_file(path) if path else None
    validate(result)
    return result


@contextmanager
def lock(root):
    # Never block the agent lifecycle or another scheduled collector on network I/O.
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Error("monitor_busy", "A monitoring pass is already in progress. Check monitor status shortly.") from None
        yield
    finally:
        os.close(fd)


def save(root, doc):
    data = (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode()
    if len(data) > LIMIT:
        raise Error("monitor_state", "Monitoring history exceeded its private storage limit.")
    atomic(root / "monitor.json", data)


def load(root):
    def unique(items):
        if len(items) != len(dict(items)):
            raise ValueError()
        return dict(items)

    path = root / "monitor.json"
    if not os.path.lexists(path):
        raise Error("monitor_missing", "No monitoring settings here. Start with buzz-server monitor setup.")
    try:
        if path.lstat().st_nlink != 1:
            raise ValueError()
        doc = json.loads(read_private(path, LIMIT), object_pairs_hook=unique)
        if (not isinstance(doc, dict) or set(doc) != {"version", "settings", "history", "last"}
                or type(doc["version"]) is not int or doc["version"] != 1):
            raise ValueError()
        last = doc["last"]
        if (not isinstance(last, dict) or set(last) != {"scan", "heartbeat", "complete", "failed", "coverage"}
                or last["coverage"] not in (None, "coverage_complete", "coverage_missing", "coverage_partial", "coverage_stale")
                or bool(last["scan"]) != bool(last["coverage"])
                or any(type(last[k]) is not int or not 0 <= last[k] <= 253402300799 for k in ("scan", "heartbeat"))
                or type(last["complete"]) is not bool or type(last["failed"]) is not bool):
            raise ValueError()
    except (OSError, ValueError, RecursionError, Error):
        raise Error("monitor_state", UNSAFE) from None
    validate(doc["settings"])
    return doc


def setup(args):
    approved = settings(args)
    root = private_dir(Path(args.state_dir).absolute())
    with lock(root):
        if os.path.lexists(root / "monitor.json"):
            current = load(root)
            if approved == current["settings"]:
                return current
            if not args.replace:
                raise Error("monitor_configured", "Settings differ. Disable the timer first. Use setup --replace only "
                            "after checking pending alerts. It replaces all endpoints and resets incident history.")
        if monitor_timer.installed(args.unit_dir):
            raise Error("monitor_configured", "Run buzz-server monitor disable before changing monitoring settings.")
        doc = {"version": 1, "settings": approved, "history": {},
               "last": {"scan": 0, "heartbeat": 0, "complete": False, "failed": False, "coverage": None}}
        save(root, doc)
        return doc
