"""Attended, offline cutover for a single legacy Linux Desktop Goose instance.

The operator authenticates both directions of the backup channel. No secret
transport, relay client, Desktop invocation or unit changes happen here.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile

from . import __version__, account_lifecycle, config, identity
from .account_commands import Commands
from .account_supervisor import AccountSystemd
from .accounts import Bindings, account, binding_for, guard_creation
from .errors import Error
from .storage import Store, agent_id, atomic, private_dir, read_json, read_private, write_json


REGISTRY = "managed-agents.json"
FENCE = ".buzz-server-move"
CONFLICT = "The destination has conflicting or unverifiable state. Use a fresh ID and a clean dedicated account."
OFFLINE = "Verify an exclusively mounted offline source and rollback access before cutover. See docs/move.md."
UNSUPPORTED = "Expected one unlinked local Desktop 0.5.30 Goose agent with an existing inline identity. See docs/move.md."
NO_PROOF = "Destination retirement is unverified. Keep the original Desktop agent fenced."
STALE = "The preview or selected inputs changed. Obtain a fresh destination check and preview again."


def require(condition, message):
    if not condition:
        raise Error("move_refused", message)


def add_commands(commands, parser):
    command = commands.add_parser("move", help="Preview or fence an offline Desktop Goose agent (see docs/move.md)")
    ops = command.add_subparsers(dest="move_operation", required=True, parser_class=parser)
    dest = ops.add_parser("destination", help="Check a clean destination without reserving it")
    dest.add_argument("id", type=agent_id)
    dest.add_argument("--account", required=True)
    dest.add_argument("--challenge", type=Path, required=True, help="Private one-use rollback challenge file")
    dest.add_argument("--check-as-account", required=True, action="store_true",
                      help="Use existing operator sudo to check target vacancy as that account")
    accept = ops.add_parser("accept", help="Restore from a fenced operator backup after private target staging")
    accept.add_argument("id", type=agent_id)
    accept.add_argument("--account", required=True)
    accept.add_argument("--backup", type=Path, required=True)
    accept.add_argument("--challenge", type=Path, required=True)
    release = ops.add_parser("release", help="Verify dedicated deletion before returning to Desktop")
    release.add_argument("id", type=agent_id)
    release.add_argument("--ticket", required=True, type=Path)
    release.add_argument("--challenge", type=Path, required=True)
    for op, purpose in (("preview", "Check portability without changing the source"),
                        ("fence", "Take the registry offline and stage two private backups"),
                        ("rollback", "Restore the offline registry after verified destination removal")):
        sub = ops.add_parser(op, help=purpose)
        sub.add_argument("--home", type=Path, required=True, help="Desktop user's Linux home on the source volume")
        sub.add_argument("--offline", action="store_true", required=op != "preview",
                         help="Confirm exclusive access to the original powered-off system volume and rollback authority")
        if op == "rollback":
            sub.add_argument("--receipt", type=Path, required=True, help="Authenticated destination release result")
        else:
            sub.add_argument("--destination", type=Path, required=True, help="Authenticated destination check result")
            sub.add_argument("--owner-file", type=Path, required=True, help="Original principal's public key")
            sub.add_argument("--work-file", type=Path, required=True, help="One private recovery-note.txt")
            if op == "fence":
                sub.add_argument("--approve", required=True, help="Token returned by an eligible offline preview")


def absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "Duplicate fields in private move input.")
    return obj


def load(raw):
    try:
        return json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise Error("move_refused", "Malformed private move input.") from None


def private(path, limit=131072):
    require(path.resolve(strict=True) == path.absolute() and path.lstat().st_nlink == 1,
            "Use private regular files without links.")
    return read_private(path, limit)


def response(path):
    doc = load(private(path))
    require(isinstance(doc, dict) and doc.get("schema_version") == 1 and doc.get("operation") == "move"
            and doc.get("ok") is True and isinstance(doc.get("data"), dict), "Expected a successful move JSON response.")
    return doc["data"]


def fingerprint(*parts):
    hasher = sha256()
    for part in parts:
        hasher.update(len(part).to_bytes(8, "big"))
        hasher.update(part)
    return hasher.hexdigest()


def destination_id(binding):
    # Correlation only. The authenticated backup channel establishes provenance.
    return fingerprint(Path("/etc/machine-id").read_bytes(), json.dumps(binding.document(), sort_keys=True).encode())


class Vacancy:
    """Recheck an unreserved candidate for the two read-only Commands below."""

    def __init__(self, state, *, move_ticket=None):
        self.store = Store(state, create=False, allow_missing=True)
        self.root = self.store.root / "accounts"
        self.move_ticket = move_ticket

    def revalidate(self, binding):
        require(binding == binding_for(self.store.root, binding.id, account(binding.account)), CONFLICT)
        for parent in (self.store.root, self.root, self.store.agents):
            if not absent(parent):
                info = parent.lstat()
                require(parent.resolve() == parent and stat.S_ISDIR(info.st_mode)
                        and info.st_uid == os.getuid() and not info.st_mode & 0o077, CONFLICT)
        # Setup approval can reserve the ID before its binding is written.
        guard_creation(self.store, binding.id, move_ticket=self.move_ticket)
        require(absent(self.store.directory(binding.id)), CONFLICT)
        for suffix in (".json", ".unit", *account_lifecycle.RECORD_SUFFIXES):
            require(absent(self.root / (binding.id + suffix)), CONFLICT)


# Runs only as the pre-existing non-root target. Report a single marker.
CHECK_TARGET = """
import hashlib, os, pathlib, stat, sys
uid, gid, home, data, staged = sys.argv[1:]
if not (os.getuid() == os.geteuid() == int(uid) != 0 and os.getgid() == os.getegid() == int(gid)):
    sys.exit(1)
home, data = pathlib.Path(home), pathlib.Path(data)
path = home
namespace = data.parent
root = data / "state" / "agents" / data.name
end = root / "work" if staged else data
for part in end.relative_to(home).parts:
    path = path / part
    try:
        info = path.lstat()
    except FileNotFoundError:
        if staged:
            sys.exit(1)
        print("vacant")
        break
    mask = 0o022 if path in (home / ".local", home / ".local/share") else 0o077
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & mask:
        sys.exit(1)
    if path in (namespace.parent, namespace) and any(
        p != (namespace if path == namespace.parent else data) for p in path.iterdir()
    ):
        sys.exit(1)
else:
    if staged:
        fd = os.open(end / "recovery-note.txt", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 1048576):
                sys.exit(1)
            digest = hashlib.sha256(stream.read(1048577)).digest()
        if digest == sys.stdin.buffer.read(33):
            print("staged")
"""


def check_target(commands, work_digest=None):
    binding = commands.binding
    argv = ["probe", binding.uid, binding.gid, binding.home, binding.data, work_digest is not None]
    program = "import sys\nsys.argv = " + repr(argv) + "\n" + CHECK_TARGET
    expected = b"vacant\n" if work_digest is None else b"staged\n"
    require(commands.target(program, input=work_digest) == expected, CONFLICT)


def challenge(path):
    value = private(path, 32)
    require(len(value) == 32, "Provide a fresh 32-byte random challenge for this move.")
    return sha256(b"buzz-server-move-v1\0" + value).digest()


def check_transfer(bindings, binding, identity=None):
    """Desktop-only checks. Adoption and recovery use Vacancy during their own retries."""
    from . import adoption_record, recovery
    bindings.revalidate(binding)
    store = bindings.store
    require(not adoption_record.pending(store, binding.id),
            f"This ID is reserved. Check buzz-server adopt status {binding.id} before moving.")
    recovery.ensure_free(store, binding.id)
    adoption_record.require_available(Bindings(store), binding, identity)
    if identity is None:
        require(absent(store.root / "moves" / (binding.id + ".json")), CONFLICT)


def destination(args):
    state = Path(args.state_dir).absolute()
    binding = binding_for(state, args.id, account(args.account, diagnose=True))
    check = Vacancy(state)
    commands = Commands(check, binding)
    supervisor = AccountSystemd(commands)
    check_transfer(check, binding)
    require(absent(commands.unit_path) and absent(commands.stage_path)
            and supervisor.inspect(missing=True).get("LoadState") == "not-found", CONFLICT)
    check_target(commands)
    check_transfer(check, binding)
    return {"destination": destination_id(binding), "id": binding.id, "account": binding.account,
            "version": __version__, "vacant": True, "reserved": False,
            "commitment": sha256(challenge(args.challenge)).hexdigest()}


def read_agent(raw, owner):
    records = load(raw)
    require(isinstance(records, list) and len(records) == 1 and isinstance(records[0], dict), UNSUPPORTED)
    record = records[0]
    require(record.get("runtime_pid") is None, "A source runtime or turn may still be active. Finish the turn and stop cleanly.")
    require(record.get("backend", {"type": "local"}) == {"type": "local"}
            and record.get("acp_command") in ("buzz-acp", "/usr/bin/buzz-acp", "/usr/local/bin/buzz-acp")
            and record.get("mcp_command") == "" and type(record.get("turn_timeout_seconds")) is int
            and all(isinstance(record.get(k), str) for k in ("name", "created_at", "updated_at"))
            and record.get("agent_command") in ("goose", "/usr/bin/goose", "/usr/local/bin/goose")
            and record.get("runtime", "goose") == "goose"
            and record.get("agent_args") in ([], ["acp"])
            and record.get("session_policy", "channel") == "channel"
            and record.get("respond_to", "owner-only") in ("owner-only", "allowlist", "anyone")
            and not any(record.get(k) for k in ("persona_id", "team_id", "provider_policy_pending", "auth_tag",
                                                "agent_command_override", "env_vars", "relay_mesh", "persona_team_dir",
                                                "source_team", "catalog_source", "backend_agent_id", "provider_binary_path",
                                                "persona_pack_path", "team_catalog_source", "is_builtin", "shared"))
            and isinstance(record.get("private_key_nsec"), str), UNSUPPORTED)
    key = identity.decode_key(record["private_key_nsec"], "nsec")
    require(key and identity.public(key) == record.get("pubkey"), UNSUPPORTED)
    prompt = record.get("system_prompt")
    require(config.text(prompt, 65536, True) and len(prompt.encode()) <= 65536, UNSUPPORTED)
    candidate = config.validate({
        "owner": owner, "relay_url": record.get("relay_url"),
        "profile": {"name": record.get("display_name") or record.get("name"),
                    "about": record.get("description") or "", "avatar": record.get("avatar_url") or ""},
        "harness": {"kind": "goose", "command": "/usr/bin/goose"},
        "provider": {"kind": "goose-managed"}, "prompt_file": "/REPLACE-WITH-PRIVATE-PROMPT-PATH",
        "sender_policy": {"mode": record.get("respond_to", "owner-only"),
                          "allowlist": record.get("respond_to_allowlist", [])},
    })
    config.validate_relay_transport(candidate["relay_url"])
    return candidate, prompt.encode(), key.encode(), record["pubkey"]


def offline(home):
    # Reject the active recovery OS's own home or a second path to its root.
    # The operator must verify physical exclusion (no other VM or snapshot).
    root = home.absolute().parent.parent
    if (home.parent.name != "home" or not root.is_mount()
            or root.stat().st_dev in {Path("/").stat().st_dev, Path.home().stat().st_dev}
            or home.stat().st_dev != root.stat().st_dev):
        return False
    machine = root / "etc/machine-id"
    if machine.resolve() != machine or not machine.is_file() or machine.stat().st_size > 64:
        return False
    source = machine.read_bytes().strip()
    return bool(re.fullmatch(b"[a-f0-9]{32}", source) and source != Path("/etc/machine-id").read_bytes().strip())


def sync(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def source(args):
    agents = args.home.absolute() / ".local/share/xyz.block.buzz.app/agents"
    require(agents.resolve(strict=True) == agents and agents.stat().st_uid == os.getuid()
            and not agents.stat().st_mode & 0o022, OFFLINE)
    registry = agents / REGISTRY
    fence = agents / FENCE
    receipts = agents / "agent-pids"
    require(absent(receipts) or (not receipts.is_symlink() and not any(receipts.iterdir())),
            "The source may still have an active turn. Verify a clean Desktop shutdown first.")
    isolated = args.offline and offline(args.home) and agents.stat().st_dev == args.home.stat().st_dev
    if args.move_operation == "rollback":
        require(isolated and absent(registry), OFFLINE)
        return rollback(registry, fence, response(args.receipt))
    require(absent(fence), "An existing move requires inspection. Keep the source offline.")
    destination = response(args.destination)
    require(destination.get("vacant") is True and destination.get("reserved") is False
            and re.fullmatch("[0-9a-f]{64}", destination.get("commitment", ""))
            and destination.get("version") == __version__ and re.fullmatch("[0-9a-f]{64}", destination.get("destination", ""))
            and re.fullmatch("[a-z_][a-z0-9_-]{0,31}", destination.get("account", "")), CONFLICT)
    ident = agent_id(destination.get("id"))
    owner = identity.operator_public_key(private(args.owner_file, 128).decode("ascii").strip())
    require(owner is not None, "Provide the original Desktop operator's public key.")
    raw = private(registry)
    candidate, prompt, key, pubkey = read_agent(raw, owner)
    require(args.work_file.name == "recovery-note.txt", "Only recovery-note.txt is supported.")
    work = private(args.work_file, 1048576)
    approval = fingerprint(raw, owner.encode(), work, json.dumps(destination, sort_keys=True).encode())
    if args.move_operation == "preview":
        return {"id": ident, "account": destination["account"], "compatible": True, "ready_for_fence": isolated,
                "approval": approval if isolated else None, "stop_and_rollback": "operator_confirmed" if isolated else "unverified",
                "moves": ["identity", "profile", "relay", "principal", "sender_policy", "prompt", "work/recovery-note.txt"],
                "excluded": ["memory", "sessions", "other_work", "environment", "provider_credentials", "runtime_tuning"],
                "required": ["fresh_goose_provider_and_model_setup", "signed_reply_readback"]}
    require(isolated, OFFLINE)
    require(args.approve == approval, STALE)
    fence.mkdir(mode=0o700)
    registry.rename(fence / REGISTRY)
    sync(fence)
    sync(agents)
    require(absent(registry) and private(fence / REGISTRY) == raw, STALE)
    # Only after durable retirement can either backup be produced.
    operator = fence / "operator"
    target = fence / "target"
    operator.mkdir(mode=0o700)
    target.mkdir(mode=0o700)
    ticket = {"destination": destination["destination"], "id": ident, "identity": pubkey,
              "commitment": destination["commitment"], "nonce": secrets.token_hex(32), "source": sha256(raw).hexdigest()}
    write_json(operator / "config.json", candidate)
    atomic(operator / "prompt.txt", prompt)
    ticket["work"] = sha256(work).hexdigest()
    ticket["configuration"] = fingerprint(private(operator / "config.json"), prompt)
    write_json(operator / "ticket.json", ticket)
    atomic(target / "identity.key", key)
    atomic(target / "work/recovery-note.txt", work)
    atomic(target / "files.sha256", (f"{sha256(key).hexdigest()}  identity.key\n"
                                      f"{sha256(work).hexdigest()}  work/recovery-note.txt\n").encode())
    sync(target)
    sync(fence)
    require(absent(registry), OFFLINE)
    return {"id": ident, "source_fenced": True, "staged": True, "destination_started": False}


def note_transfer(store, ticket, raw, *, released):
    """Under the operator lock, retain a destination interlock without the reusable challenge."""
    ident = agent_id(ticket["id"])
    path = private_dir(store.root / "moves") / (ident + ".json")
    sync(store.root)
    note = {"version": 1, "id": ident, "host": ticket["destination"],
            "identity": ticket["identity"], "ticket": sha256(raw).hexdigest(), "released": released}
    exists = not absent(path)
    if exists:
        saved = read_json(path)
        require(isinstance(saved, dict) and type(saved.get("version")) is int and type(saved.get("released")) is bool
                and (saved == note or released and saved == {**note, "released": False}), CONFLICT)
        if saved == note:
            return
    write_json(path, note, create_only=not exists)


def accept(args):
    from . import cli
    folder = args.backup.absolute()
    ticket_raw = private(folder / "ticket.json")
    ticket = load(ticket_raw)
    planned = binding_for(Path(args.state_dir).absolute(), args.id, account(args.account))
    prompt = folder / "prompt.txt"
    raw = private(folder / "config.json")
    require(isinstance(ticket, dict) and ticket.get("id") == args.id
            and ticket.get("destination") == destination_id(planned)
            and ticket.get("commitment") == sha256(challenge(args.challenge)).hexdigest()
            and ticket.get("configuration") == fingerprint(raw, private(prompt, 65536))
            and re.fullmatch("[a-f0-9]{64}", ticket.get("identity", "")), STALE)
    require(re.fullmatch("[0-9a-f]{64}", ticket.get("work", "")), STALE)
    ticket_digest = sha256(ticket_raw).hexdigest()
    pending = Vacancy(Path(args.state_dir), move_ticket=ticket_digest)
    bindings = pending if absent(pending.root / (args.id + ".json")) else Bindings(pending.store)

    def eligible():
        check_transfer(bindings, planned, ticket["identity"])
        if bindings is pending:
            return
        # An interrupted restore has an existing authority record.
        guard_creation(bindings.store, args.id, move_ticket=ticket_digest)
        if absent(account_lifecycle.manifest_path(bindings, args.id)):
            # Reservation precedes the first manifest write. A bare binding
            # may resume only if no unit or lifecycle effects have begun.
            require(absent(bindings.store.directory(args.id)), CONFLICT)
            for suffix in (".unit", *account_lifecycle.RECORD_SUFFIXES):
                require(absent(bindings.root / (args.id + suffix)), CONFLICT)
            probe = Commands(bindings, planned, interactive=not args.json)
            require(absent(probe.unit_path) and absent(probe.stage_path)
                    and AccountSystemd(probe).inspect(missing=True).get("LoadState") == "not-found", CONFLICT)
        else:
            doc = account_lifecycle.load(bindings, args.id)
            # An ordinary create can reserve an ID without accepting the staged key.
            require(doc["phase"] == "creating" and doc.get("harness", "goose") == "goose"
                    and doc["identity"] in (None, ticket["identity"]), CONFLICT)

    eligible()
    commands = Commands(bindings, planned, interactive=not args.json)
    commands.authenticate()
    check_target(commands, bytes.fromhex(ticket["work"]))
    definition = config.validate(load(raw))
    require(definition["harness"]["kind"] == "goose", UNSUPPORTED)
    definition["prompt_file"] = str(prompt)
    # Record intent before publication. A lost create acknowledgement must
    # never make a transferred identity look like an ordinary retirement.
    store = Store(args.state_dir)
    with store.lock():
        eligible()
        note_transfer(store, ticket, ticket_raw, released=False)
    # Use the existing dedicated restore path, including its lock, ID conflicts,
    # expected-key check, explicit operator authorization and stopped state.
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        path = Path(scratch) / "restore.json"
        write_json(path, definition)
        options = ["--state-dir", args.state_dir, "--unit-dir", args.unit_dir,
                   "create", args.id, "--account", args.account, "--config", str(path),
                   "--expect-identity", ticket["identity"]]
        create = cli.parser().parse_args((["--json"] if args.json else []) + options)
        # Only this verified ticket may resume through the ordinary creation
        # lock. There is no user-facing flag for bypassing a reservation.
        create._move_ticket = ticket_digest
        created = cli.execute(create)
    require(created["identity"] == ticket["identity"] and created["desired"] == "stopped", STALE)
    return {"id": args.id, "identity_preserved": True, "desired": "stopped", "provider_setup_required": True}


def release(args):
    raw = private(args.ticket)
    ticket = load(raw)
    require(isinstance(ticket, dict) and ticket.get("id") == args.id, NO_PROOF)
    store = Store(args.state_dir)
    with store.lock():
        bindings = Bindings(store)
        binding = bindings.load(args.id)
        doc = account_lifecycle.load(bindings, args.id)
        require(ticket.get("destination") == destination_id(binding) and doc["phase"] == "deleted"
                and doc["desired"] == "stopped" and doc["identity"] == ticket.get("identity")
                and account_lifecycle.Lifecycle(store, binding).supervisor.detached(), NO_PROOF)
        value = challenge(args.challenge)
        require(sha256(value).hexdigest() == ticket.get("commitment"), NO_PROOF)
        note_transfer(store, ticket, raw, released=True)
        return {"retired": True, "ticket": sha256(raw).hexdigest(), "opening": value.hex()}


def rollback(registry, fence, receipt):
    ticket = private(fence / "operator/ticket.json")
    original = fence / REGISTRY
    data = load(ticket)
    require(receipt.get("retired") is True and receipt.get("ticket") == sha256(ticket).hexdigest()
            and re.fullmatch("[0-9a-f]{64}", receipt.get("opening", ""))
            and sha256(bytes.fromhex(receipt["opening"])).hexdigest() == data["commitment"]
            and data["source"] == sha256(private(original)).hexdigest(), NO_PROOF)
    # link refuses a concurrent replacement, even an empty newly created store.
    registry.hardlink_to(original)
    sync(registry.parent)
    original.unlink()
    sync(fence)
    return {"source_restored": True, "source_started": False}


def execute(args):
    if args.move_operation == "destination":
        return destination(args)
    if args.move_operation == "accept":
        return accept(args)
    if args.move_operation == "release":
        return release(args)
    return source(args)
