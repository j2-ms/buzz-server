"""Operator-controlled, per-installation Desktop approvals. Never export keys."""
import hashlib
import json
import re
import secrets
import sys
import time

from . import account_lifecycle, desktop_service
from .accounts import Bindings, account
from .desktop import denied
from .errors import Error
from .storage import Store, agent_id, fail, read_json, read_private, write_json


def register(commands, parser):
    desktop = commands.add_parser("desktop", help="Pair and manage Buzz Desktops over Tailscale",
                                  description="Opt in on this host. Approved clients can manage and delete only granted dedicated agents.")
    actions = desktop.add_subparsers(dest="desktop_operation", required=True, parser_class=parser)
    for action, help_text in (
        ("enable", "Start a user service on tailscale0 TCP 47638. No device is automatically approved"),
        ("status", "Check the service, pending requests and approved Desktops"),
        ("clients", "List Desktop IDs and grants even without Tailscale or a user manager"),
        ("restart", "Reload the installed CLI after an upgrade without restarting agents"),
        ("disable", "Stop and remove the user service, retaining approvals and agent data"),
        ("serve", "Internal systemd user service entry point"),
    ):
        actions.add_parser(action, help=help_text)
    approve = actions.add_parser("approve", help="Review a five-minute request from Remote agents")
    approve.add_argument("code", metavar="CODE")
    approve.add_argument("--grant", action="append", metavar="ID=ACCOUNT",
                         help="Dedicated binding to approve (repeatable). Omit for guided selection")
    approve.add_argument("--yes", action="store_true",
                         help="Confirm full lifecycle access including deletion for explicit --grant pairs")
    revoke = actions.add_parser("revoke", help="Remove a Desktop or cancel a pending request, even offline")
    revoke.add_argument("client", metavar="CLIENT", help="Desktop ID from desktop status")


def records(store):
    """All access to this file is serialized with agent changes and revocation."""
    path = store.root / "desktop-clients.json"
    if not path.exists() and not path.is_symlink():
        return {}
    clients = json.loads(read_private(path, 524288))
    if not isinstance(clients, dict):
        fail()
    now = int(time.time())
    return {key: value for key, value in clients.items()
            if "code" not in value or now < value["expires"] <= now + 300}


def save(store, clients):
    write_json(store.root / "desktop-clients.json", clients)


def request(store, host, peer, client, key):
    clients = records(store)
    if client in clients:
        denied()
    pending = [item for item in clients.values() if "code" in item]
    if (len(pending) >= 32 or sum(item["peer"] == peer["id"] for item in pending) >= 4
            or len(clients) - len(pending) >= 32):
        raise Error("desktop_busy", "Too many Desktop connections. Check desktop status.")
    code = secrets.token_hex(6)
    if any(item["code"] == code for item in pending):
        denied()
    expires = int(time.time()) + 300
    clients[client] = {"host": host["id"], "peer": peer["id"], "name": peer["name"],
                       "key": key, "code": code, "expires": expires}
    save(store, clients)
    return {"code": code, "expires": expires}


def pending(clients, code):
    for client, item in clients.items():
        if item.get("code") == code:
            return client, item
    raise Error("desktop_expired", "Request missing, expired or already used. Request access again in Remote agents.")


def select(store, values):
    """Pin even future creates to the account resolved at approval time."""
    bindings = Bindings(store)
    grants = {}
    seen = set()
    reserved = {}
    for path in bindings.root.glob("*.json"):
        if "." not in path.stem:
            saved = read_json(path)
            reserved.setdefault(saved["account"], set()).add(path.stem)
    for value in values:
        ident, _, name = value.partition("=")
        agent_id(ident)
        if name in seen or ident in grants or not name or len(grants) >= 32:
            raise Error("desktop_grant", "Use up to 32 distinct agent IDs and dedicated accounts as ID=ACCOUNT.")
        selected = bindings.expected(ident, account(name, diagnose=True))
        if reserved.get(name, set()) - {ident}:
            raise Error("desktop_grant", "That account is reserved by another agent. Choose a separate dedicated account.")
        path = bindings.path(ident)
        if path.exists() or path.is_symlink():
            if selected != bindings.load(ident):
                denied()
        elif store.directory(ident).exists():
            denied()
        seen.add(name)
        grants[ident] = selected
    if not grants:
        raise Error("desktop_grant", "Choose at least one dedicated agent. No access granted.")
    return grants


def snapshot(selected):
    grants = {}
    for ident, binding in selected.items():
        digest = hashlib.sha256(json.dumps(binding.document(), sort_keys=True).encode()).hexdigest()
        grants[ident] = {"account": binding.account, "binding": digest}
    return grants


def pairs(item):
    return [f"{ident}={entry['account']}" for ident, entry in item["grants"].items()]


def grants(store, item):
    if "code" in item:
        raise Error("desktop_pending", "Awaiting approval in the host terminal.")
    selected = select(store, pairs(item))
    if snapshot(selected) != item["grants"]:
        denied()
    return selected


def public(client, item):
    info = {"client": client, "device": item["name"], "peer": item["peer"], "host": item["host"]}
    if "code" in item:
        return {**info, "expires": item["expires"]}
    return {**info, "grants": pairs(item)}


def ask(message):
    try:
        return input(message).strip()
    except EOFError:
        raise Error("desktop_cancelled", "No access granted. Run desktop approve again before the request expires.") from None


def choose(store):
    options = []
    with store.lock():
        bindings = Bindings(store)
        for path in sorted(bindings.root.glob("*.agent.json")):
            ident = agent_id(path.name.removesuffix(".agent.json"))
            if account_lifecycle.load(bindings, ident)["phase"] == "ready":
                options.append(f"{ident}={bindings.load(ident).account}")
    if options:
        print("\nDedicated agents on this host")
        for index, option in enumerate(options, 1):
            print(f"  {index}  {option}")
    print("\nEnter numbers or ID=ACCOUNT pairs separated by spaces. For a new agent, use an existing dedicated account.")
    answer = ask("Allow access to (Enter cancels) > ").split()
    return [options[int(part) - 1] if re.fullmatch("[1-9][0-9]{0,5}", part) and int(part) <= len(options)
            else part for part in answer]


def approve(args, store):
    interactive = not args.json and all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr))
    if (not interactive and not args.yes) or (args.yes and not args.grant):
        raise Error("desktop_consent", "Review in a terminal or explicitly supply --grant ID=ACCOUNT and --yes.")
    with store.lock():
        client, item = pending(records(store), args.code)
    host = desktop_service.local()
    if item["host"] != host["id"]:
        denied()
    if not args.yes:
        print(f"\nApprove access to {host['name']} ({host['id']})?\n"
              f"  Tailscale device  {item['name']} ({item['peer']})\n"
              f"  Desktop ID        {client}\n"
              f"  Request code      {item['code']}\n"
              "Match this device, ID and code with Remote agents before continuing.")
    values = args.grant or choose(store)
    with store.lock():
        selected = select(store, values)
    if not args.yes:
        print("\nThis Desktop can create, reconfigure, run and DELETE these agents,\n"
              "including running the harness with the dedicated account’s access.")
        for ident, grant in selected.items():
            print(f"  {ident}  →  {grant.account}")
        if ask(f"Approve on {host['name']}? [y/N] ").lower() not in ("yes", "y"):
            raise Error("desktop_cancelled", "No access granted. Cancel the request in Desktop or let it expire.")
    with store.lock():
        clients = records(store)
        if pending(clients, args.code) != (client, item) or select(store, values) != selected:
            denied()
        if sum("grants" in value for value in clients.values()) >= 32:
            raise Error("desktop_busy", "Revoke an unused Desktop before approving another.")
        item.pop("code")
        item.pop("expires")
        item["grants"] = snapshot(selected)
        clients[client] = item
        save(store, clients)
    return {"approved": public(client, item)}


def execute(args):
    action = args.desktop_operation
    if action == "serve":
        from .desktop_wire import serve
        return serve(args)
    if action == "disable":
        return {"action": action, **desktop_service.manage(args, action)}
    store = Store(args.state_dir)
    if action == "approve":
        return approve(args, store)
    if action == "revoke":
        with store.lock():
            clients = records(store)
            if args.client not in clients:
                raise Error("desktop_unknown", "No matching Desktop. Check the client ID with buzz-server desktop status.")
            item = clients.pop(args.client)
            save(store, clients)
        return {"revoked": public(args.client, item)}
    status = {} if action == "clients" else desktop_service.manage(args, action)
    with store.lock():
        return {"action": action, **status, "clients": [public(k, v) for k, v in records(store).items()]}


def render(data):
    if "approved" in data:
        item = data["approved"]
        return (f"Approved {item['device']} ({item['client']}) for {', '.join(item['grants'])}.\n"
                f"Choose Check approval in Desktop. To revoke, run buzz-server desktop revoke {item['client']}.")
    if "revoked" in data:
        return f"Revoked {data['revoked']['client']}. Other Desktops and agents are unchanged."
    if data["action"] == "disable":
        return "Remote management disabled. Approvals retained for re-enable. Agents are unchanged."
    if data["action"] == "clients":
        return render_clients(data)
    state = "running" if data["active"] else "inactive"
    lines = [f"Remote agents · {state} · {'enabled' if data['enabled'] else 'disabled'}"]
    if data["host"]:
        lines.append(f"{data['host']['name']} ({data['host']['id']}) · {data['host']['ip']} · tailscale0 TCP {data['port']}")
    if data["issue"]:
        lines.append(data["issue"])
    if data["active"]:
        lines.append("Allowed tailnet peers can request access. Only approved Desktops can manage granted agents.")
        lines.append("In Buzz Desktop, open Remote agents and request access. Run the approval command here.")
    elif not data["enabled"]:
        lines.append("Run buzz-server desktop enable to allow pairing.")
    lines.extend(("", render_clients(data), "", "buzz-server desktop status", "buzz-server desktop disable"))
    return "\n".join(lines)


def render_clients(data):
    lines = ["Desktop access"]
    if not data["clients"]:
        lines.append("  No approved Desktops or pending requests.")
    for item in data["clients"]:
        detail = ", ".join(item["grants"]) if "grants" in item else "Awaiting approval"
        lines.append(f"  {item['device']} · {item['client']} · {detail}")
    lines.append("buzz-server desktop revoke CLIENT")
    return "\n".join(lines)
