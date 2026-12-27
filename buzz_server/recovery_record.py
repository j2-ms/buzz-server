"""Private operator backup and per-host recovery journal. No agent keys or routes travel here."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
import time

from . import __version__, config, move, resource_limits
from .account_deployment import digest, read_prompt
from .errors import Error
from .storage import agent_id, atomic, private_dir, write_json


INVALID = "Cannot verify this recovery record. Keep both copies offline and inspect the private backups."
MISMATCH = "The backup or selection changed. Repeat the preview or rehearsal before continuing."
FINAL = {"complete", "returned", "retired"}
STEPS = {
    "stopping": "Preview matched",
    "holding": "Source stopped and disabled",
    "copying": "Source held and service absent",
    "saved": "Both backups verified, source held",
    "reserving": "Destination rehearsal passed",
    "restoring": "Destination reserved",
    "installing": "Private data restored",
    "restored": "Identity, configuration and restored state checked, service stopped",
    "starting": "Exclusion confirmed and stopped state checked",
    "trial": "Trial worker ready, autostart off",
    "enabling": "Signed reply and required routing verified",
    "complete": "Signed reply verified, autostart enabled",
    "retiring": "Operator accepted completion on the other host",
    "retired": "Retired on this host, service absent and restart blocked",
    "excluding": "Destination withdrawal requested",
    "excluded": "Destination held and service absent",
    "rolling_back": "Destination exclusion checked",
    "rolled_back": "Source restored and stopped",
    "returning": "Operator confirmed backup remains offline",
    "returned": "Service restored stopped, backup retained offline",
}
SOURCE = {"stopping", "holding", "copying", "saved", "rolling_back", "rolled_back", "returning", "returned"}
DESTINATION = {"reserving", "restoring", "installing", "restored", "excluding", "excluded"}


def require(condition, message=INVALID):
    if not condition:
        raise Error("recovery_refused", message)


def encode(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def code(value):
    return sha256(encode(value)).hexdigest()


def load_file(path):
    try:
        return move.load(move.private(path.absolute(), 524288))
    except (ValueError, TypeError, RecursionError, OSError, Error):
        raise Error("recovery_refused", INVALID) from None


def plan(args, binding, doc):
    candidate = config.validate(load_file(args.config))
    config.validate_relay_transport(candidate["relay_url"])
    require(candidate["harness"]["kind"] == "pi", "Supply the original Pi configuration. Recovery never changes harness.")
    require(config.matches_senders(doc, candidate), "Check the operator-approved sender policy and owner.")
    require(config.bridge_options(candidate) == config.bridge_options(doc), "Check the session and memory settings.")
    config.preserve_options(candidate, {})
    prompt = read_prompt(candidate["prompt_file"]).decode()
    snapshot = read_prompt(args.approved_prompt).decode() if args.approved_prompt else None
    # Never use the source operator's file path on another host.
    candidate["prompt_file"] = "/user-prompt.txt"
    return {"version": 1, "cli": __version__, "id": binding.id, "source": move.destination_id(binding),
            "identity": doc["identity"], "revision": doc["revision"], "iron_required": "iron" in doc,
            **({"limits": doc["limits"]} if "limits" in doc else {}),
            "config": candidate, "prompt": prompt, "snapshot": snapshot}


def validate(backup, ident, *, receiving=False):
    require(isinstance(backup, dict) and set(backup) - {"limits"} == {
        "version", "cli", "id", "source", "identity", "revision", "iron_required", "config",
        "prompt", "snapshot", "data", "attempt"})
    require("limits" not in backup or backup["limits"] and resource_limits.valid(backup["limits"]))
    require(type(backup["version"]) is int and backup["version"] == 1 and backup["id"] == agent_id(ident)
            and digest(backup["source"], 64) and digest(backup["identity"], 64)
            and digest(backup["attempt"], 32) and type(backup["iron_required"]) is bool
            and type(backup["revision"]) is int and backup["revision"] > 0)
    require(isinstance(backup["cli"], str))
    if receiving:
        require(backup["cli"] == __version__, "Use the same Buzz Server release on both hosts.")
    candidate = config.validate(backup["config"])
    config.validate_relay_transport(candidate["relay_url"])
    require(candidate["prompt_file"] == "/user-prompt.txt" and candidate["harness"]["kind"] == "pi")
    for field in ("prompt", "snapshot"):
        text = backup[field]
        if field != "snapshot" or text is not None:
            require(config.text(text, 65536, True) and len(text.encode()) <= 65536)
    data = backup["data"]
    require(isinstance(data, dict) and set(data) == {"digest", "bytes", "files", "sessions"}
            and digest(data["digest"], 64) and all(type(data[f]) is int for f in ("bytes", "files", "sessions"))
            and 64 <= data["bytes"] <= 64 * 1024 * 1024 and 0 <= data["sessions"] < data["files"] <= 2048)
    require(len(encode(backup)) <= 524288)
    return backup


def current_path(store, ident):
    return store.root / "recovery" / agent_id(ident) / "current.json"


def check_completion(receipt, proof):
    """Recheck the same peer completion evidence before any irreversible local operation."""
    record = receipt.record
    require(isinstance(proof, dict) and type(proof.get("version")) is int
            and digest(proof.get("host"), 64) and digest(proof.get("reply"), 64)
            and proof["host"] != record["host"]
            and (receipt.source or proof["host"] == receipt.backup["source"])
            and proof == {"version": 1, "attempt": record["attempt"], "backup": record["backup"],
                          "role": "destination" if receipt.source else "source",
                          "host": proof["host"], "reply": proof["reply"]},
            "The completion receipt does not match this move. Keep this copy offline.")


def pending(store, ident):
    path = current_path(store, ident)
    if not os.path.lexists(path):
        return False
    current = load_file(path)
    require(isinstance(current, dict) and digest(current.get("attempt"), 32))
    # Finished receipts are history. Routine lifecycle calls must not depend
    # on reading a private backup, including after a later CLI upgrade.
    record = load_file(path.parent / current["attempt"] / "receipt.json")
    require(isinstance(record, dict) and record.get("id") == ident and record.get("attempt") == current["attempt"]
            and isinstance(record.get("step"), str) and record["step"] in STEPS)
    return record["step"] not in FINAL


class Receipt:
    """The active pointer is private. Older attempts keep their own last verified step."""

    def __init__(self, store, backup, record):
        self.backup = backup
        self.record = record
        self.current = current_path(store, backup["id"])
        self.folder = self.current.parent / backup["attempt"]

    @property
    def step(self):
        return self.record["step"]

    @property
    def source(self):
        return self.record["role"] == "source"

    @classmethod
    def new(cls, store, binding, backup, *, source, route=None):
        validate(backup, binding.id)
        record = {"version": 1, "id": binding.id, "attempt": backup["attempt"], "backup": code(backup),
                  "role": "source" if source else "destination", "host": move.destination_id(binding),
                  "account": binding.account, "created_at": int(time.time()), "trial": None, "reply": None}
        receipt = cls(store, backup, record)
        private_dir(receipt.current.parent.parent)
        private_dir(receipt.current.parent)
        destination = receipt.folder
        first = "stopping" if source else "reserving"
        if os.path.lexists(destination):
            # Lost the pointer write. Only a completely prepared, pre-effect
            # attempt with the identical inputs may be attached on retry.
            private_dir(destination, create=False)
            old = load_file(destination / "receipt.json")
            require(isinstance(old, dict) and old.get("step") == first
                    and all(old.get(k) == v for k, v in record.items() if k != "created_at")
                    and code(load_file(destination / "plan.json")) == record["backup"]
                    and (source or route == load_file(destination / "local-route.json")))
            receipt.record = old
        else:
            receipt.folder = Path(tempfile.mkdtemp(prefix=".prepare-", dir=receipt.current.parent))
            if not source:
                write_json(receipt.folder / "local-route.json", route)
            atomic(receipt.folder / "plan.json", encode(backup))
            receipt.mark(first)
            receipt.folder.rename(destination)
            receipt.folder = destination
        write_json(receipt.current, {"attempt": backup["attempt"]})
        return receipt

    @classmethod
    def load(cls, store, ident):
        path = current_path(store, ident)
        if not os.path.lexists(path):
            raise Error("recovery_missing", f"No recovery receipt for {ident}. Begin with buzz-server recover preview or rehearse.")
        private_dir(path.parent.parent, create=False)
        private_dir(path.parent, create=False)
        current = load_file(path)
        require(isinstance(current, dict) and digest(current.get("attempt"), 32))
        return cls.attempt_receipt(store, ident, current["attempt"])

    @classmethod
    def attempt_receipt(cls, store, ident, attempt):
        """Validate a specific recorded attempt without moving the active pointer."""
        require(digest(attempt, 32))
        folder = private_dir(current_path(store, ident).parent / attempt, create=False)
        record = load_file(folder / "receipt.json")
        backup = validate(load_file(folder / "plan.json"), ident)
        require(isinstance(record, dict) and set(record) == {"version", "id", "attempt", "backup", "host", "account",
                "role", "step", "created_at", "updated_at", "trial", "reply", "last_verified", "next"}
                and record["version"] == 1 and record["id"] == ident
                and record["attempt"] == attempt == backup["attempt"] and record["backup"] == code(backup)
                and record["role"] in ("source", "destination") and digest(record["host"], 64)
                and isinstance(record["account"], str) and re.fullmatch("[a-z_][a-z0-9_-]{0,31}", record["account"])
                and type(record["created_at"]) is int and type(record["updated_at"]) is int
                and isinstance(record["step"], str) and record["step"] in STEPS)
        receipt = cls(store, backup, record)
        require(record["step"] not in (DESTINATION if receipt.source else SOURCE))
        if receipt.source:
            require(record["host"] == backup["source"])
        trial = record["trial"]
        if trial is not None:
            require(isinstance(trial, dict) and set(trial) == {"invocation", "challenge", "since"}
                    and digest(trial["invocation"], 32) and digest(trial["challenge"], 24)
                    and type(trial["since"]) is int and trial["since"] > 0)
        require(record["reply"] is None or digest(record["reply"], 64))
        if receipt.step in {"trial", "enabling", "complete"}:
            require(trial is not None and (receipt.step == "trial" or record["reply"] is not None))
        return receipt

    def mark(self, step, **fields):
        from .recovery_cli import report
        self.record.update(fields, step=step, updated_at=int(time.time()))
        self.record.update(last_verified=STEPS[step], next=report(self.backup, receipt=self)["next"])
        write_json(self.folder / "receipt.json", self.record)
