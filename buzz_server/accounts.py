"""Operator-owned authorization for existing dedicated Linux accounts.

Nothing read from the target account is an authority to invoke sudo. Bindings
live beside (and use the same private-file rules as) the operator's own state.
"""
import base64
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import pwd
import re
import stat
import secrets
import time
from typing import NoReturn

from .errors import Error
from .storage import agent_id, private_dir, read_json, write_json


def refused() -> NoReturn:
    raise Error("account_binding", "Dedicated-account authorization is missing, changed or unsafe. No privileged action was authorized; inspect the operator binding and existing account offline.")


def account(name, *, diagnose=False):
    def reject(prerequisite) -> NoReturn:
        if diagnose == "setup":
            login = name if isinstance(name, str) and re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", name) else "the agent"
            raise Error("account_binding", f"{prerequisite}\nAsk the host administrator to confirm the "
                        f"dedicated account for {login} is ready. It needs a separate, unprivileged "
                        "login and a private home. Confirm your sudo access with them too.")
        if diagnose:
            raise Error("account_binding", prerequisite + " Ask the host administrator to check the dedicated account, then rerun doctor. No privileged action was authorized.")
        refused()

    if not isinstance(name, str) or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", name):
        reject("Use a valid Linux account name for --account.")
    try:
        entry = pwd.getpwnam(name)
        reverse = pwd.getpwuid(entry.pw_uid)
    except KeyError:
        if diagnose == "setup":
            reject(f"I couldn't find a matching Linux login for {name}. Check the spelling.")
        reject("The dedicated account must exist and resolve by name and UID.")
    if (type(entry.pw_uid) is not int or entry.pw_uid <= 0 or entry.pw_uid == os.getuid()
            or type(entry.pw_gid) is not int or entry.pw_gid <= 0
            or entry.pw_name != name or reverse.pw_name != name
            or reverse.pw_dir != entry.pw_dir or reverse.pw_gid != entry.pw_gid):
        if diagnose == "setup":
            reject("The agent needs its own login, separate from you and the system administrator.")
        reject("The dedicated account needs a non-root UID distinct from the operator, a non-root GID, and matching name and UID records.")
    home = Path(entry.pw_dir)
    # A deliberately narrow layout makes unit escaping and authority auditable.
    # The administrator supplies the account; this code never repairs its home.
    if (not re.fullmatch(r"/[A-Za-z0-9_./-]+", entry.pw_dir) or home == Path("/")
            or str(home) != entry.pw_dir or ".." in home.parts):
        reject("The dedicated account needs an absolute, normalized home path in the supported format.")
    home_mode = None
    for path in (*reversed(home.parents), home):
        location = "The dedicated account's home" if path == home else "A parent of the dedicated account's home"
        try:
            s = path.lstat()
        except OSError:
            reject(f"{location} ({path}) could not be checked; verify that it exists and can be reached from the operator login.")
        if not stat.S_ISDIR(s.st_mode):
            reject(f"{location} ({path}) must be a real directory, not a symlink or file.")
        if path == home:
            if s.st_uid != entry.pw_uid:
                reject(f"{location} ({path}) must be owned by {name}.")
            home_mode = stat.S_IMODE(s.st_mode)
        elif s.st_uid != 0 or stat.S_IMODE(s.st_mode) & 0o022:
            reject(f"{location} ({path}) must be root-owned and not writable by group or others.")
    if home_mode != 0o700:
        if diagnose == "setup":
            reject(f"Only {name} should have access to its home directory.")
        if diagnose:
            raise Error("account_binding", f"Dedicated account {name}: home {home} has mode {home_mode:04o}; required mode is 0700. Ask the administrator to run chmod 0700 -- {home} on that directory, then rerun buzz-server doctor --account {name}.")
        refused()
    return entry


@dataclass(frozen=True)
class Binding:
    id: str
    account: str
    uid: int
    gid: int
    home: str
    data: str
    service: str

    def document(self):
        return {"version": 1, **self.__dict__}


def binding_for(root, ident, entry):
    agent_id(ident)
    namespace = sha256((str(os.getuid()) + "\0" + str(root)).encode()).hexdigest()[:24]
    service = f"buzz-server-account-{namespace}-{ident}.service"
    data = str(Path(entry.pw_dir) / ".local/share/buzz-server-managed" / namespace / ident)
    return Binding(ident, entry.pw_name, entry.pw_uid, entry.pw_gid, entry.pw_dir, data, service)


def trusted_layout(root):
    """A private file is insufficient if another UID can replace an ancestor."""
    try:
        protected = False
        for path in reversed((root, *root.parents)):
            s = path.lstat()
            sticky_system_parent = s.st_uid == 0 and bool(s.st_mode & stat.S_ISVTX)
            if (not stat.S_ISDIR(s.st_mode) or s.st_uid not in {0, os.getuid()}
                    or stat.S_IMODE(s.st_mode) & 0o022 and not protected and not sticky_system_parent):
                refused()
            # A private operator ancestor prevents other users/groups from
            # reaching writable descendants owned by the trusted operator.
            if s.st_uid == os.getuid() and not stat.S_IMODE(s.st_mode) & 0o077:
                protected = True
    except OSError:
        refused()


class Bindings:
    def __init__(self, store):
        self.store = store
        self.root = store.root / "accounts"
        if store.create_dirs or os.path.lexists(self.root):
            private_dir(self.root, create=store.create_dirs)

    def path(self, ident):
        return self.root / (agent_id(ident) + ".json")

    def trusted_layout(self):
        # Root's fixed install tool reads a source under this operator path.
        trusted_layout(self.root)

    def expected(self, ident, entry):
        return binding_for(self.store.root, ident, entry)

    def reserve(self, ident, name, *, expected=None, setup_attempt=None, move_ticket=None):
        self.trusted_layout()
        path = self.path(ident)
        if setup_attempt is None:
            guard_creation(self.store, ident, move_ticket=move_ticket)
        else:
            guard_purge(self.store.root, ident)
            guard_move(self.store, ident)
            note = setup_record(self.store, ident)
            if (not note or note["phase"] != "creating" or note["attempt"] != setup_attempt
                    or expected is None or note["binding"] != expected.document()):
                refused()
        # Retained bindings deliberately reserve deleted IDs too.
        if path.exists() or path.is_symlink() or self.store.directory(ident).exists():
            raise Error("already_exists", "This ID has managed or retained data. Choose another ID.")
        binding = self.expected(ident, account(name))
        if expected is not None and binding != expected:
            refused()
        write_json(path, binding.document())
        return binding

    def load(self, ident):
        self.trusted_layout()
        saved = read_json(self.path(ident))
        if (not isinstance(saved, dict) or set(saved) != {"version", "id", "account", "uid", "gid", "home", "data", "service"}
                or type(saved["version"]) is not int or saved["version"] != 1
                or type(saved["uid"]) is not int or type(saved["gid"]) is not int
                or saved["id"] != ident):
            refused()
        expected = self.expected(ident, account(saved["account"]))
        if saved != expected.document():
            refused()
        return expected

    def revalidate(self, binding):
        if self.load(binding.id) != binding:
            refused()


def setup_path(store, ident):
    return store.root / "setup" / (agent_id(ident) + ".json")


def file_label(filename):
    """A short basename for humans. No directory, control characters or shell syntax."""
    if isinstance(filename, str) and re.fullmatch(r"[\w][\w .-]{0,47}", filename):
        return filename


def setup_origin(origin):
    if origin["file"]:
        return f"file '{origin['name']}'" if origin["name"] else "a private file"
    return "a private line"


def setup_summary(ident, phase):
    """Only describe the last confirmed setup step."""
    if phase == "creating":
        return f"{ident} · Approved setup paused. Keep the same ID."
    step = ("Confirm community admission if required." if phase == "admit"
            else "Choose how to connect a model when you're ready.")
    return f"{ident} is saved and stopped. {step}"


def continuation(ident, phase):
    """Plain error text also used in v1 responses."""
    return f"{setup_summary(ident, phase)}\n  buzz-server setup {ident}"


def setup_hints(store, binding, doc, *, revision=None):
    """Advisory, for human inspection only. Never echo private setup fields."""
    if doc.get("harness") != "pi":
        return {}
    try:
        note = setup_record(store, binding.id)
        if not note:
            return {}
        if note["binding"] != binding.document() or note["identity"] != doc["identity"]:
            return {"setup_pending": "unknown"}
        hints = {}
        if (doc["desired"] == "stopped" and note["phase"] in ("admit", "connect")
                and note["revision"] == doc["revision"] and not {"hold", "iron", "recovery"}.intersection(doc)
                and not any(key.endswith("_pending") for key in doc)):
            hints["setup_pending"] = note["phase"]
        if revision and note.get("origin", {}).get("snapshot") == revision:
            hints["setup_origin"] = note["origin"]
        return hints
    except (Error, OSError):
        return {"setup_pending": "unknown"}


def pending_approval(store, ident, note):
    """An interrupted setup is only recognizable while its records agree."""
    from . import account_lifecycle
    if (not note or note["phase"] not in ("creating", "connect") or "attempt" not in note or "worker" not in note
            or os.path.lexists(store.directory(ident))):
        return False
    bindings = Bindings(store)
    bound = os.path.lexists(bindings.path(ident))
    binding = bindings.load(ident) if bound else bindings.expected(ident, account(note["binding"]["account"]))
    if note["binding"] != binding.document():
        return False
    if not os.path.lexists(account_lifecycle.manifest_path(bindings, ident)):
        return note["phase"] == "creating"
    doc = account_lifecycle.load(bindings, ident)
    return (bound and doc["phase"] == "creating" and doc.get("creation_id") == note["attempt"]
            and doc.get("harness") == "pi" and doc["revision"] == note["revision"] == 1
            and doc["desired"] == "stopped" and note["identity"] in (None, doc["identity"]))


def setup_record(store, ident):
    """The operator's approved choices, never an authority for a service action.

    Keep the private instructions only through publication. A lost terminal
    before the first target acknowledgement must reuse the same creation ID.
    """
    from .account_deployment import valid_worker
    path = setup_path(store, ident)
    if not os.path.lexists(path.parent):
        return None
    private_dir(path.parent, create=False)
    if not os.path.lexists(path):
        return None
    record = read_json(path)
    try:
        keys = {"version", "binding", "phase", "identity", "revision", "tested"}
        if (not isinstance(record, dict) or path.lstat().st_nlink != 1
                or type(record["version"]) is not int or record["version"] != 1
                or record["phase"] not in {"creating", "connect", "admit", "done"}
                or type(record["revision"]) is not int or record["revision"] < 1
                or type(record["tested"]) is not int or record["tested"] < 0
                or record["binding"]["id"] != ident or not isinstance(record["binding"]["account"], str)):
            refused()
        if "attempt" in record:
            keys.update(("attempt", "name", "owner", "relay"))
            if not re.fullmatch("[0-9a-f]{32}", record["attempt"]):
                refused()
            # Older completed receipts still identify the approved name, owner
            # and relay. A creating manifest always requires the original pin,
            # even if setup reached "connect" before the final ready write.
            if record["phase"] == "creating" or "worker" in record:
                keys.update(("worker", "origin"))
                worker = record["worker"]
                if (not isinstance(worker, dict) or "slot" in worker or "maintenance" in worker
                        or not valid_worker({"slot": 0, **worker})):
                    refused()
            setup_config(record)
        if "origin" in record:
            keys.add("origin")
            origin = record["origin"]
            if (not isinstance(origin, dict) or set(origin) != {"file", "name", "snapshot"}
                    or type(origin["file"]) is not bool
                    or origin["name"] is not None and (not origin["file"] or file_label(origin["name"]) is None)
                    or (origin["snapshot"] is not None if record["phase"] == "creating"
                        else not re.fullmatch("[0-9a-f]{32}", origin["snapshot"]))):
                refused()
        if record["phase"] == "admit":
            keys.add("stamp")
            if not re.fullmatch("[0-9a-f]{64}", record["stamp"]):
                refused()
        elif record["tested"] != 0:
            refused()
        if record["phase"] == "creating":
            keys.add("instructions")
            if "attempt" not in record or record["identity"] is not None or record["revision"] != 1:
                refused()
            instructions(record)
        elif not re.fullmatch("[0-9a-f]{64}", record["identity"]):
            refused()
        if set(record) != keys:
            refused()
    except (KeyError, TypeError, ValueError, UnicodeError):
        refused()
    return record


def setup_config(record):
    from . import config
    binding = record["binding"]
    if (not isinstance(record["name"], str) or not record["name"].isprintable()
            or not isinstance(record["relay"], str) or not record["relay"].isprintable()):
        refused()
    result = config.validate({
        "profile": {"name": record["name"], "about": "", "avatar": ""},
        "owner": record["owner"], "relay_url": record["relay"],
        "prompt_file": str(Path(binding["data"]) / "state/agents" / binding["id"] / "user-prompt.txt"),
        "provider": {"kind": "pi-managed"}, "harness": {"kind": "pi", "command": config.ADAPTERS["pi"]},
    })
    config.validate_relay_transport(result["relay_url"])
    return result


def instructions(record):
    from . import config
    raw = base64.b64decode(record["instructions"], validate=True)
    value = raw.decode("utf-8")
    if len(raw) > 65536 or not value.strip() or not config.text(value, 65536):
        raise Error("invalid_config", "Use non-empty, private UTF-8 instructions up to 64 KiB.")
    return value


def check_setup_worker(record):
    """Return the exact worker bytes that match the approved build and tool pins."""
    from . import worker_payload
    from .account_deployment import worker_metadata
    if "worker" not in record:
        refused()
    payload = worker_payload.build()
    if record["worker"] != worker_metadata(payload):
        raise Error("setup_build_changed",
                    f"Use the same CLI build you began with (version {record['worker']['version']}) "
                    f"to finish creating this agent. Then run\n  buzz-server setup {record['binding']['id']}")
    return payload


def approve_setup(bindings, binding, name, owner, relay, prompt, filename=None):
    """Under the state lock, immediately after the operator reviewed the plan."""
    from . import adoption, worker_payload
    from .account_deployment import worker_metadata
    # A removal may have reserved this ID while setup was collecting answers.
    guard_purge(bindings.store.root, binding.id)
    guard_move(bindings.store, binding.id)
    if (bindings.expected(binding.id, account(binding.account)) != binding
            or os.path.lexists(bindings.path(binding.id))
            or os.path.lexists(bindings.store.directory(binding.id))):
        refused()
    bindings.trusted_layout()
    adoption.unshared(bindings, binding, None)
    record = {"version": 1, "binding": binding.document(), "attempt": secrets.token_hex(16),
              "phase": "creating", "name": name, "owner": owner, "relay": relay,
              "worker": worker_metadata(worker_payload.build()),
              "origin": {"file": filename is not None, "name": file_label(filename), "snapshot": None},
              "instructions": base64.b64encode(prompt.encode("utf-8")).decode("ascii"),
              "identity": None, "revision": 1, "tested": 0}
    setup_config(record)
    instructions(record)
    write_json(setup_path(bindings.store, binding.id), record, create_only=True)
    return record


def guard_purge(root, ident):
    # Both pending and completed removals permanently reserve the retired ID.
    # An operator can lose an acknowledgement or an empty agent directory.
    records = root / "purges"
    try:
        records.lstat()
    except FileNotFoundError:
        return
    try:
        private_dir(records, create=False)
        (records / (agent_id(ident) + ".json")).lstat()
    except FileNotFoundError:
        return
    raise Error("already_exists", f"{ident} has a local removal record. Choose another ID.")


def guard_move(store, ident, ticket=None):
    """A move can lose its acknowledgement before the first binding exists."""
    folder = store.root / "moves"
    path = folder / (agent_id(ident) + ".json")
    try:
        folder.lstat()
        private_dir(folder, create=False)
        path.lstat()
    except FileNotFoundError:
        return
    if ticket is not None:
        note = read_json(path)
        if (isinstance(note, dict) and note.get("ticket") == ticket and note.get("id") == ident
                and note.get("released") is False):
            return
    raise Error("move_refused", f"{ident} is reserved by a move. Check the original ticket and "
                "resume that move if it is incomplete. Use a different ID for a new agent.")


def guard_creation(store, ident, *, move_ticket=None):
    """An ordinary create must never claim a half-published guided identity."""
    guard_purge(store.root, ident)
    guard_move(store, ident, move_ticket)
    record = setup_record(store, ident)
    if (record or os.path.lexists(store.root / "accounts" / (ident + ".setup-stage"))):
        if record and record["phase"] in ("creating", "connect"):
            if pending_approval(store, ident, record):
                raise Error("account_incomplete", continuation(ident, "creating"))
            raise Error("account_incomplete", f"{ident} has a saved setup. Check its state before retrying.\n"
                        f"  buzz-server fleet {ident}")
        raise Error("already_exists", f"{ident} already has a dedicated setup. Check\n  buzz-server fleet {ident}")


def setup_creation(bindings, binding, record, *, reserve):
    """Under the state lock, reserve once or recheck the existing creation."""
    from . import account_lifecycle as lifecycle, adoption, pi
    ident = binding.id
    if (record["phase"] not in ("creating", "connect") or "attempt" not in record
            or record["binding"] != binding.document()
            or os.path.lexists(bindings.store.directory(ident))):
        refused()
    if setup_record(bindings.store, ident) != record:
        raise Error("setup_changed", f"{ident} changed during setup. Check\n  buzz-server status {ident}")
    pi.preflight()
    adoption.unshared(bindings, binding, record["identity"])
    manifest = lifecycle.manifest_path(bindings, ident)
    path = bindings.path(ident)
    if (not reserve or record["phase"] == "connect") and (not os.path.lexists(path) or not os.path.lexists(manifest)):
        refused()
    if not os.path.lexists(path):
        if os.path.lexists(manifest):
            refused()
        bindings.reserve(ident, binding.account, expected=binding, setup_attempt=record["attempt"])
    bindings.revalidate(binding)
    if not os.path.lexists(manifest):
        write_json(manifest, {"version": 1, "id": ident, "harness": "pi", "identity": None, "revision": 1,
                              "desired": "stopped", "phase": "creating", "creation_id": record["attempt"]},
                   create_only=True)
    doc = lifecycle.load(bindings, ident)
    manager = lifecycle.Lifecycle(bindings.store, binding, doc=doc, interactive=reserve)
    if (doc["phase"] != "creating" or doc.get("creation_id") != record["attempt"]
            or doc.get("harness") != "pi" or doc["revision"] != 1 or doc["desired"] != "stopped"):
        refused()
    return manager, doc


def publish_setup(bindings, binding, record, expected, files):
    """Recheck after downloads and sudo validation, then commit without prompts."""
    from . import recovery_deployment
    ident = binding.id
    check_setup_worker(record)
    manager, doc = setup_creation(bindings, binding, record, reserve=False)
    if (doc, manager.deployment.record) != expected:
        raise Error("setup_changed", f"{ident} changed during preparation. Check\n  buzz-server status {ident}")
    if record["phase"] == "creating":
        recovery_deployment.create_pi(manager, doc, setup_config(record), instructions(record), record["worker"], files)
        # Remove the private input before allowing any ordinary management.
        # Until the ready write, the manifest still proves the creation attempt.
        record.pop("instructions")
        record["origin"]["snapshot"] = manager.deployment.report(False)["prompt_revision"]
        record.update(phase="connect", identity=doc["identity"])
        write_json(setup_path(bindings.store, ident), record)
    if record["identity"] != doc["identity"]:
        refused()
    recovery_deployment.finish_pi(manager, doc, record)


def note_setup(store, doc, phase, *, token=None):
    """Keep an admission receipt even for a previously configured Pi agent.

    The stamp describes file metadata, never the credential or its digest.
    Missing or damaged advisory state must never prevent a stop.
    """
    try:
        record = setup_record(store, doc["id"])
        if (record is None or record["identity"] != doc["identity"] or record["revision"] != doc["revision"]):
            if phase != "admit":
                return
            binding = Bindings(store).load(doc["id"]).document()
            keep = (record and "origin" in record and record["identity"] == doc["identity"]
                    and record["binding"] == binding)
            record = {"version": 1, "binding": binding, "identity": doc["identity"], "revision": doc["revision"],
                      **({"origin": record["origin"]} if keep else {})}
        if phase == "admit":
            if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{64}", token):
                refused()
            record["stamp"] = token
        else:
            record.pop("stamp", None)
        record.update(phase=phase, tested=int(time.time()) if phase == "admit" else 0)
        write_json(setup_path(store, doc["id"]), record)
        return record
    except (OSError, ValueError, Error):
        if phase == "admit":
            raise Error("setup_progress", "The model answered and the connection was saved. "
                        "I couldn't save the test result. Check private state and available space.") from None
        return
