"""Operator-only Iron Proxy installation, unit selection and route evidence."""
import hashlib
import io
import os
from pathlib import Path
import platform
import stat
import tarfile
import tempfile
import time

from . import iron_route
from .account_supervisor import AccountSystemd, conflict
from .errors import Error
from .storage import agent_id, private_dir


VERSION = "0.65.0"
ARCHIVE_SIZE = 16889850
ARCHIVE_SHA256 = "85df37d1a916216366e32d519a2771b35025dbceb30314850d1086dc4392962e"


def register(commands, parser):
    iron = commands.add_parser("iron", help="Require Iron Proxy for a dedicated Pi agent or install Iron on its own host")
    operations = iron.add_subparsers(dest="iron_operation", required=True, parser_class=parser)
    install = operations.add_parser("install", help="Install a pinned Iron binary locally on the separate proxy host",
                                    description="Run as the proxy operator. No remote effects, secrets, policy changes or service startup.")
    install.add_argument("--archive", required=True, help=f"Local upstream iron-proxy_{VERSION}_linux_amd64.tar.gz")
    connect = operations.add_parser("connect", help="Require a trusted Iron route on a stopped Pi unit",
                                    description="Install the route on a stopped, upgraded Pi worker. No direct mode. See docs/iron.md.",
                                    epilog="buzz-server iron connect assistant --proxy http://10.0.0.7:8080 "
                                           "--destination api.example.org --ca /etc/iron.crt --egress-restricted")
    connect.add_argument("id", type=agent_id)
    connect.add_argument("--proxy", help="Iron CONNECT listener, http://IP:PORT on your private network")
    connect.add_argument("--destination", help="HTTPS provider hostname for the TLS check, no URL or credentials")
    connect.add_argument("--ca", help="Public Iron CA certificate under /etc")
    connect.add_argument("--egress-restricted", action="store_true", help="Confirm the account cannot connect directly")
    connect.add_argument("--resume", action="store_true", help="Finish an interrupted installation of the selected route")
    verify = operations.add_parser("verify", help="Check the running route and record brokered traffic you observed")
    verify.add_argument("id", type=agent_id)
    verify.add_argument("--confirm", metavar="INVOCATION", help="Confirm a fresh Iron audit match for this running worker")


def binary(archive):
    try:
        fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size != ARCHIVE_SIZE:
                raise ValueError()
            data = stream.read(ARCHIVE_SIZE + 1)
        if hashlib.sha256(data).hexdigest() != ARCHIVE_SHA256:
            raise ValueError()
        # Never extract archive paths. Read only this one regular member.
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as package:
            member = package.getmember("iron-proxy")
            if not member.isfile() or not 0 < member.size <= 128 * 1024 * 1024:
                raise ValueError()
            return package.extractfile(member).read()
    except (OSError, KeyError, EOFError, tarfile.TarError, ValueError):
        raise Error("iron_archive", f"Cannot verify the Iron {VERSION} Linux amd64 archive. Check the release and retry.") from None


def execute(args):
    if args.iron_operation != "install":
        raise Error("dedicated_required", "Select an existing dedicated Pi agent.")
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise Error("unsupported_platform", "Use a Linux amd64 proxy host for this Iron release.")
    payload = binary(args.archive)
    directory = private_dir(private_dir(Path.home() / ".iron-proxy") / VERSION)
    target = directory / "iron-proxy"
    with tempfile.NamedTemporaryFile(dir=directory) as stage:
        stage.write(payload)
        stage.flush()
        os.fchmod(stage.fileno(), 0o700)
        os.fsync(stage.fileno())
        try:
            os.link(stage.name, target)
        except FileExistsError:
            raise Error("iron_installed", "The Iron installation path is occupied. Inspect the existing binary on the proxy host.") from None
    return {"version": VERSION, "binary": str(target), "archive_sha256": ARCHIVE_SHA256, "started": False}


def guard(args, doc):
    if "iron_pending" in doc and not (args.operation == "iron" and args.iron_operation == "connect"):
        raise Error("iron_incomplete", f"Finish the interrupted route change with buzz-server iron connect {doc['id']} --resume.")


def stop_pending(doc, lifecycle):
    """Stop the proven selection without clearing the required pending route."""
    lifecycle.deployment.guard(None)
    lifecycle.commands.authenticate()
    previous = lifecycle.supervisor
    selected = AccountSystemd(lifecycle.commands, worker_slot=previous.worker_slot,
                              prompt_slot=previous.prompt_slot, iron=doc["iron_pending"])
    if selected.replacement_installed():
        # If a reload was interrupted, replace() checks both definitions
        # and requires disabled, empty state before finishing the reload.
        selected.replace(previous)
        selected.stop()
    else:
        previous.stop()
    return {"id": doc["id"], "worker_stopped": True, "iron_pending": True}


def connect(args, doc, lifecycle):
    previous = lifecycle.supervisor
    if doc["desired"] != "stopped":
        raise Error("stop_required", f"Run buzz-server stop {doc['id']} before changing the route.")
    if (previous.worker_slot is None or not lifecycle.deployment.record
            or not lifecycle.deployment.record["active"]["worker"].get("iron_supported")):
        raise Error("worker_upgrade_required", f"Run buzz-server worker upgrade {doc['id']} to install an Iron-capable worker.")
    pending = doc.get("iron_pending")
    if args.resume:
        if pending is None or args.proxy or args.destination or args.ca or args.egress_restricted:
            raise Error("usage", "Use --resume alone, only for an interrupted Iron connection.")
        route = pending
    else:
        if not args.egress_restricted:
            raise Error("iron_egress", "Block direct egress for the service account first. Confirm with --egress-restricted. See docs/iron.md.")
        route = iron_route.select(args.proxy, args.destination, args.ca)
        if pending and pending != route:
            raise Error("iron_incomplete", f"Run buzz-server iron connect {doc['id']} --resume before changing the route.")
    lifecycle.deployment.validate(previous)
    if not pending:
        state = previous.inspect()
        previous.require_disabled(state)
        if route == doc.get("iron"):
            return state
        if previous.root_file(lifecycle.commands.stage_path, exact=False, missing=True):
            conflict()
    selected = AccountSystemd(lifecycle.commands, worker_slot=previous.worker_slot,
                              prompt_slot=previous.prompt_slot, iron=route)
    lifecycle.commands.authenticate()
    if not pending:
        doc["iron_pending"] = route
        lifecycle.save(doc)
    state = selected.replace(previous)
    selected.require_disabled(state)
    doc["iron"] = doc.pop("iron_pending")
    doc.pop("iron_observation", None)
    lifecycle.save(doc)
    lifecycle.supervisor = selected
    return state


def report(doc, state):
    from .account_lifecycle import invocation
    observation = doc.get("iron_observation")
    running = ("iron" in doc and state["ActiveState"] == "active" and state["Type"] == "notify"
               and int(state["MainPID"]) > 1)
    token = invocation(state) if running else None
    current = bool(token and observation and observation["invocation"] == token
                   and observation["revision"] == doc["revision"])
    return {"configured": "iron" in doc, "running": running, "verified": current,
            "invocation": token, "verified_at": observation["observed_at"] if observation else None,
            "verification": "operator_confirmed" if current else "historical" if observation else "unknown"}


def manage(args, doc, lifecycle):
    if doc.get("harness") != "pi":
        raise Error("iron_harness", "Iron requires a dedicated Pi agent. Existing harness choices are preserved.")
    if args.iron_operation == "connect":
        state = connect(args, doc, lifecycle)
    else:
        if "iron" not in doc:
            raise Error("iron_required", f"Use buzz-server iron connect {doc['id']} --help to set up this route.")
        state = lifecycle.supervisor.inspect()
        if args.confirm is not None:
            token = report(doc, state)["invocation"]
            if not token or args.confirm != token:
                raise Error("iron_stale", f"Check the currently running worker with buzz-server iron verify {doc['id']} before confirming.")
            doc["iron_observation"] = {"observed_at": int(time.time()), "invocation": token, "revision": doc["revision"]}
            lifecycle.save(doc)
    return {"id": doc["id"], "iron": report(doc, state), "service_state": state["ActiveState"]}


def describe(status):
    if not status["configured"]:
        return []
    worker = "worker running" if status["running"] else "worker readiness unconfirmed"
    evidence = {"unknown": "traffic unverified", "historical": "earlier traffic confirmation only",
                "operator_confirmed": "operator confirmed brokered traffic"}[status["verification"]]
    if status["verified_at"] is not None:
        evidence += time.strftime(" (%Y-%m-%d %H:%M UTC)", time.gmtime(status["verified_at"]))
    return [f"Iron required, {worker}, {evidence}."]


def render(data):
    if "binary" in data:
        return (f"Installed Iron {VERSION} at ~/.iron-proxy/{VERSION}/iron-proxy. No service started.\n"
                "Configure trust, traffic rules and credentials on this proxy host. See docs/iron.md.")
    ident, route = data["id"], data["iron"]
    lines = [f"{ident}  " + describe(route)[0]]
    if token := route["invocation"]:
        if not route["verified"]:
            lines.extend(["Match a fresh Pi request to an Iron audit entry showing credential injection.",
                          f"Once confirmed, run buzz-server iron verify {ident} --confirm {token}"])
    elif data["service_state"] == "inactive":
        lines.append(f"After checking network policy, run buzz-server start {ident}.")
    else:
        lines.append(f"Check worker readiness with buzz-server status {ident}.")
    return "\n".join(lines)
