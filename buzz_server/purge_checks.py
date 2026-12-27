"""Operator authority for irreversible removal. Service evidence never comes from a worker."""
from contextlib import contextmanager
import os
from pathlib import Path
import pwd
import re
import subprocess

from . import account_lifecycle, account_process, adoption_record, dependencies, move, purge_target as files, recovery_record
from .account_commands import CLEAN_ENV
from .accounts import Bindings, setup_record, trusted_layout
from .errors import Error
from .storage import Store, private_dir, read_json
from .supervisor import Systemd


UNSAFE = ("I couldn't verify ownership, private files or removal evidence. Keep the data intact. "
          "Check the operator records and the retired account with the host administrator.")
NOT_RETIRED = ("A service, definition or unfinished change may still exist. Check the intended identity "
               "and finish retirement with the ordinary delete command before removing a key.")
TRANSFER = ("A transfer, recovery or adoption is unfinished or its evidence is missing. "
            "Keep all copies offline. Check the original receipts and docs/purge.md.")


def require(value, message=UNSAFE):
    if not value:
        raise Error("purge_refused", message)


def absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def private_file(path):
    private_dir(path.parent, create=False)
    files.regular(path.lstat())


def entries(directory, limit=512):
    private_dir(directory, create=False)
    with os.scandir(directory) as stream:
        for i, entry in enumerate(stream):
            require(i < limit)
            yield entry.name


def machine():
    value = Path("/etc/machine-id").read_bytes()
    require(re.fullmatch(rb"[0-9a-f]{32}\n?", value) and int(value, 16))
    return value.strip().decode()


def user_state(name):
    # Ignore caller-supplied bus addresses. A shell setting must never be
    # able to attest to an absent unit on the user's actual manager.
    fields = "Id,LoadState,ActiveState,SubState,MainPID,ControlGroup,DropInPaths,FragmentPath,UnitFileState,Job"
    run = account_process.run(["/usr/bin/systemctl", "--user", "show", name, "--all", "--property=" + fields],
                              env={**CLEAN_ENV, "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"},
                              cwd="/", umask=0o077, stdin=subprocess.DEVNULL, timeout=15)
    require(run.returncode in (0, 4), NOT_RETIRED)
    lines = run.stdout.decode("utf-8").splitlines()
    state = dict(line.split("=", 1) for line in lines)
    require(len(lines) == len(state), NOT_RETIRED)
    return state


def absent_unit(state, name, locations, target):
    required = {"Id": name, "LoadState": "not-found", "ActiveState": "inactive", "SubState": "dead",
                "MainPID": "0", "ControlGroup": "", "DropInPaths": "", "FragmentPath": ""}
    require(all(state.get(k) == v for k, v in required.items()) and state.get("Job") in ("", "0")
            and state.get("UnitFileState") in ("", "not-found"), NOT_RETIRED)
    for directory in locations:
        require(absent(directory / (name + ".d")), NOT_RETIRED)
        for parent in (directory, directory / (target + ".wants"), directory / (target + ".requires")):
            require(absent(parent / name), NOT_RETIRED)


def protect_references(local_files, owner, *paths):
    """Compare metadata only. A configured reference may use a different path to the same file."""
    if not local_files:
        return
    for path in paths:
        if path is None:
            continue
        try:
            info = os.stat(path)
        except FileNotFoundError:
            continue
        require((info.st_dev, info.st_ino) not in local_files,
                f"{owner} uses a selected file. Keep it intact. Check the shared references in docs/purge.md "
                "before repeating the preview.")


def no_competing_claims(store, bindings, ident, identity, local_files, unit_dir):
    """Check peer claims without reading another agent's key, instructions or work files."""
    if local_files:
        for directory in (*dependencies.SYSTEM_PATH.split(os.pathsep), store.root / "tools/bin"):
            protect_references(local_files, "A shared tool", *(Path(directory) / name for name in dependencies.NAMES))
    if not absent(store.agents):
        for other in entries(store.agents):
            if other == ident:
                continue
            agent = store.directory(other)
            private_dir(agent, create=False)
            if not absent(agent / "definition.json"):
                private_file(agent / "definition.json")
                peer = store.load(other)
                require(peer["identity"] != identity)
                config = peer["config"]
                protect_references(local_files, f"Agent {other}", config["prompt_file"],
                                   config.get("harness", {}).get("command"), config["provider"].get("command"),
                                   config["provider"].get("env_file"), unit_dir / Systemd.name(other))
    if not absent(bindings.root):
        for name in entries(bindings.root, 4096):
            if name.endswith(".agent.json") and name != ident + ".agent.json":
                private_file(bindings.root / name)
                peer = account_lifecycle.load(bindings, name.removesuffix(".agent.json"))
                require(peer["identity"] != identity)
    adoption = store.root / "adoption"
    if not absent(adoption):
        for name in entries(adoption):
            if name.endswith(".json") and name != ident + ".json":
                receipt = adoption_record.Receipt.load(store, name.removesuffix(".json"))
                require(not receipt.reserved or receipt.plan["identity"] != identity, TRANSFER)
                if receipt.reserved:
                    protect_references(local_files, f"The adoption of {receipt.plan['id']}",
                                       receipt.plan["config"]["prompt_file"])


def recoveries(store, binding, identity):
    """Check the current pointer and orphaned preparations from interrupted moves."""
    path = recovery_record.current_path(store, binding.id)
    if absent(path.parent):
        return {}
    private_file(path)
    current = recovery_record.Receipt.load(store, binding.id)
    require(current.step in recovery_record.FINAL, TRANSFER)
    destinations = {}
    seen = set()
    for attempt in entries(path.parent, 64):
        if attempt == "current.json":
            continue
        require(re.fullmatch("[a-f0-9]{32}", attempt), TRANSFER)
        receipt = recovery_record.Receipt.attempt_receipt(store, binding.id, attempt)
        seen.add(attempt)
        record = receipt.record
        require(receipt.step in recovery_record.FINAL and type(record["version"]) is int
                and record["account"] == binding.account and record["host"] == move.destination_id(binding)
                and receipt.backup["identity"] == identity, TRANSFER)
        if receipt.step == "complete":
            proof = recovery_record.load_file(receipt.folder / "complete.json")
            require(isinstance(proof, dict) and type(proof.get("version")) is int
                    and proof == {k: record[k] for k in ("version", "attempt", "backup", "role", "host", "reply")}, TRANSFER)
        elif receipt.step == "retired":
            recovery_record.check_completion(receipt, recovery_record.load_file(receipt.folder / "accepted.json"))
        if not receipt.source:
            destinations[attempt] = files.fingerprint({"version": 1, "attempt": attempt, **receipt.backup["data"]})
    require(current.record["attempt"] in seen and len(destinations) <= 1, TRANSFER)
    return destinations


def transfers(store, bindings, binding, doc):
    ident, identity = binding.id, doc["identity"]
    adoption = None
    if not adoption_record.released(store, ident):
        receipt = adoption_record.Receipt.load(store, ident)
        require(receipt.step in {"complete", "returned"} and receipt.plan["identity"] == identity
                and receipt.plan["account"] == binding.account and receipt.plan["host"] == move.destination_id(binding),
                TRANSFER)
        adoption = receipt.attempt
    destinations = recoveries(store, binding, identity)
    require(not (destinations and adoption) and (not destinations and not adoption or doc.get("harness") == "pi"), TRANSFER)
    stage = bindings.root / (ident + ".recovery-stage")
    if not absent(stage):
        private_file(stage)
        prior = read_json(stage)
        require(prior.get("step") == "configured" and prior.get("attempt") in (destinations.keys() | {adoption}) - {None},
                TRANSFER)
    path = store.root / "moves" / (ident + ".json")
    moved = not absent(path)
    if moved:
        private_file(path)
        note = read_json(path)
        require(set(note) == {"version", "id", "host", "identity", "ticket", "released"}
                and type(note["version"]) is int and note["version"] == 1 and note["id"] == ident
                and note["host"] == move.destination_id(binding) and note["identity"] == identity
                and re.fullmatch("[0-9a-f]{64}", note["ticket"]) and note["released"] is True, TRANSFER)
    return adoption, destinations, moved


class Authority:
    def __init__(self, args, store, fd, lock):
        self.store, self.fd, self.ident = store, fd, args.id
        self.lock = lock
        self.bindings = bindings = Bindings(store)
        if not absent(store.agents):
            private_dir(store.agents, create=False)
        self.unit_dir = Path(args.unit_dir).absolute()
        self.manager = None
        self.identity = None
        self.binding = None
        self.local_files = None
        same = not absent(store.directory(self.ident))
        require(same == absent(bindings.path(self.ident)))
        if same:
            self.account = pwd.getpwuid(os.getuid()).pw_name
            self.uid = os.getuid()
            require(pwd.getpwnam(self.account).pw_uid == self.uid)
            self.service = Systemd.name(self.ident)
        else:
            self.binding = binding = bindings.load(self.ident)
            self.account, self.uid, self.service = binding.account, binding.uid, binding.service
            self.doc = account_lifecycle.load(bindings, self.ident)
            self.identity = self.doc["identity"]
            self.manager = account_lifecycle.Lifecycle(store, binding, doc=self.doc, interactive=not args.json)
            unit = self.manager.supervisor
            unit.PROPERTIES = (*unit.PROPERTIES, "Job")
        require(self.account.isprintable() and len(self.account) <= 64)
        self.host = os.uname().nodename
        require(self.host.isprintable() and len(self.host) <= 255)
        self.location = files.fingerprint([machine(), self.host, self.account, self.uid, str(store.root),
                                           files.inode(fd), lock, os.getuid(), self.service,
                                           self.binding.document() if self.binding else str(self.unit_dir)])
        self.recheck()

    def anchored(self):
        require(os.path.samestat(os.fstat(self.fd), self.store.root.lstat()))
        with files.opened(self.fd, ".lock") as lock:
            require(files.inode(lock) == self.lock)

    def recheck(self):
        self.anchored()
        bindings, store, ident = self.bindings, self.store, self.ident
        # A missing record below an unsafe parent is never evidence of
        # vacancy, even if a path lookup would return ENOENT.
        for name in ("accounts", "agents", "adoption", "recovery", "moves", "purges"):
            with files.folder(self.fd, (name,), optional=True):
                pass
        require(absent(bindings.root / (ident + ".setup-stage")), NOT_RETIRED)
        setup = setup_record(store, ident)
        if not self.binding:
            require(not setup and absent(bindings.path(ident)) and absent(store.directory(ident) / "definition.json")
                    and all(absent(bindings.root / (ident + suffix)) for suffix in
                            (*account_lifecycle.RECORD_SUFFIXES, ".unit", ".recovery-stage")), NOT_RETIRED)
            require(adoption_record.released(store, ident) and absent(recovery_record.current_path(store, ident).parent)
                    and absent(store.root / "moves" / (ident + ".json")), TRANSFER)
            paths = (self.unit_dir, Path(f"/run/user/{self.uid}/systemd/user"))
            absent_unit(user_state(self.service), self.service, paths, "default.target")
            return
        require(absent(store.directory(ident)))
        bindings.revalidate(self.binding)
        doc = account_lifecycle.load(bindings, ident)
        require(doc == self.doc and doc["phase"] == "deleted" and doc["desired"] == "stopped"
                and not {"hold", "adoption_abandoned", "adoption_pending", "recovery", "retired",
                         "limits_pending", "iron_pending"}.intersection(doc), NOT_RETIRED)
        for suffix in (".json", ".agent.json", ".unit-operation.json"):
            private_file(bindings.root / (ident + suffix))
        require(not setup or setup["phase"] != "creating" and setup["binding"] == self.binding.document()
                and setup["identity"] == self.identity, NOT_RETIRED)
        deployment = self.manager.deployment
        if absent(deployment.path):
            require(deployment.record is None, NOT_RETIRED)
        else:
            private_file(deployment.path)
            require(deployment.load() == deployment.record, NOT_RETIRED)
        deployment.guard(None)
        unit = self.manager.supervisor
        require(unit.detached(), NOT_RETIRED)
        paths = (unit.commands.unit_path.parent, Path("/run/systemd/system"))
        absent_unit(unit.inspect(missing=True), self.service, paths, "multi-user.target")
        self.transfer = transfers(store, bindings, self.binding, doc)

    def confirm(self, sample, identity):
        require(identity and (not self.identity or identity == self.identity))
        no_competing_claims(self.store, self.bindings, self.ident, identity, self.local_files, self.unit_dir)
        if self.binding:
            adoption, destinations, moved = self.transfer
            require(sample["adoption"] == adoption and (sample["recovery"] in destinations.values()
                    if destinations else sample["recovery"] is None), TRANSFER)
            # An older Desktop move left no operator receipt and its editable
            # recovery note may be gone. Require affirmative evidence instead.
            if self.doc.get("harness", "goose") == "goose":
                require(moved or sample["creation"],
                        "I couldn't verify a locally created Goose key or a released move. Keep the key intact. "
                        "For a Desktop move, check the original ticket and move release in docs/purge.md.")


@contextmanager
def authorized(args):
    require(os.getuid() == os.geteuid() != 0)
    store = Store(args.state_dir, create=False)
    trusted_layout(store.root)
    require(".." not in store.root.parts)
    fd = os.open(store.root, files.FOLDER)
    try:
        with files.locked(fd, exclusive=args.purge_operation == "remove") as lock:
            yield Authority(args, store, fd, lock)
    finally:
        os.close(fd)
