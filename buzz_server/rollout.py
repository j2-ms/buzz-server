"""Serial, pilot-first local rollouts. Call under the operator lifecycle lock.

An immutable plan binds approval, membership, order and before-images. Persist
intent before every effect. An adapter must reconcile an interrupted switch
against the actual installation before it can return a verified observation.
No operation here starts a service or assumes that retrying a start is safe.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import time

from . import move
from .account_deployment import digest
from .errors import Error
from .storage import agent_id, atomic, private_dir


MAX_PLAN = 12 * 1024 * 1024
INVALID = "Cannot verify the private rollout. Check the plan ID, host, operator and original state directory."


def require(condition):
    if not condition:
        raise Error("rollout_record", INVALID)


def plan_id(value):
    if not digest(value, 20):
        raise Error("usage", "Use the complete 20-character plan ID from the preview or status.")
    return value


def directory(store, kind):
    """Keep charter receipts in place and isolate other maintenance histories."""
    require(kind in {"charter", "worker", "renew"})
    base = store.root / "rollouts"
    return base if kind == "charter" else base / kind


def encode(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()


def host(store):
    machine = Path("/etc/machine-id").read_bytes().strip()
    require(digest(machine.decode("ascii"), 32) and machine != b"0" * 32)
    return sha256(encode([machine.decode(), str(store.root), os.getuid()])).hexdigest()


def freeze(store, kind, inputs, before, order):
    """The first member of the reviewed change set is always the pilot."""
    return {"version": 1, "kind": kind, "host": host(store), "nonce": secrets.token_hex(16),
            "inputs": inputs, "before": before, "order": order, "created": int(time.time())}


def _load(path, limit):
    raw = move.private(path, limit)
    value = move.load(raw)
    require(isinstance(value, dict) and encode(value) == raw)
    return value


class Rollout:
    def __init__(self, folder, plan, entries):
        self.folder = folder
        self.id = folder.name
        self.plan = plan
        self.order = plan["order"]
        self.pilot = self.order[0]
        self.entries = entries
        self.reverse_requested = False

    @classmethod
    def create(cls, store, plan):
        raw = encode(plan)
        require(len(raw) <= MAX_PLAN)
        private_dir(store.root / "rollouts")
        folder = private_dir(directory(store, plan["kind"])) / sha256(raw).hexdigest()[:20]
        folder.mkdir(mode=0o700)
        atomic(folder / "plan.json", raw)
        journal = cls(folder, plan, {ident: {"step": "untouched", "result": None, "failure": None}
                                     for ident in plan["order"]})
        journal.save()
        return journal

    @classmethod
    def load(cls, store, code, kind, validate):
        folder = directory(store, kind) / plan_id(code)
        try:
            private_dir(store.root / "rollouts", create=False)
            private_dir(folder.parent, create=False)
            private_dir(folder, create=False)
            plan = _load(folder / "plan.json", MAX_PLAN)
            require(sha256(encode(plan)).hexdigest()[:20] == code and set(plan) == {
                "version", "kind", "host", "nonce", "inputs", "before", "order", "created"})
            require(type(plan["version"]) is int and plan["version"] == 1 and plan["kind"] == kind
                    and digest(plan["nonce"], 32) and plan["host"] == host(store)
                    and type(plan["created"]) is int and plan["created"] > 0)
            order = plan["order"]
            require(isinstance(order, list) and order and len(order) == len(set(order))
                    and isinstance(plan["before"], dict) and all(agent_id(i) in plan["before"] for i in order))
            receipt = _load(folder / "receipt.json", 1024 * 1024)
            fields = {"plan", "entries", "checksum"}
            if kind == "worker":
                fields.add("rollback")
                require(type(receipt["rollback"]) is bool)
            require(set(receipt) == fields and receipt["plan"] == code)
            checksum = receipt.pop("checksum")
            require(sha256(encode(receipt)).hexdigest() == checksum)
            entries = receipt["entries"]
            require(isinstance(entries, dict) and set(entries) == set(order))
            journal = cls(folder, plan, entries)
            journal.reverse_requested = receipt.get("rollback", False)
            journal._check_steps()
            validate(journal)
            return journal
        except (Error, KeyError, IndexError, TypeError, OSError, ValueError, RecursionError):
            raise Error("rollout_record", INVALID) from None

    def _check_steps(self):
        # A verified prefix, at most one switch, an optional reverted suffix
        # of that prefix and the rest untouched. Never skip a failed member.
        allowed = {"installed", "applying", "reverting", "reverted", "untouched"}
        for ident in self.order:
            entry = self.entries[ident]
            require(isinstance(entry, dict) and set(entry) == {"step", "result", "failure"})
            step = entry["step"]
            require(step in allowed and (entry["failure"] is None or
                    step in {"applying", "reverting"} and isinstance(entry["failure"], str)
                    and entry["failure"].isascii() and entry["failure"].replace("_", "").isalnum()
                    and len(entry["failure"]) <= 64))
            require((entry["result"] is not None) == (step in {"installed", "reverted"}))
            if step == "applying" or step == "untouched":
                allowed = {"untouched"}
            elif step in {"reverting", "reverted"}:
                allowed = {"reverted", "untouched"}

    def save(self):
        receipt = {"plan": self.id, "entries": self.entries}
        if self.plan["kind"] == "worker":
            receipt["rollback"] = self.reverse_requested
        receipt["checksum"] = sha256(encode(receipt)).hexdigest()
        raw = encode(receipt)
        require(len(raw) <= 1024 * 1024)
        atomic(self.folder / "receipt.json", raw)

    def _switch(self, ident, effect, *, reverse=False):
        entry = self.entries[ident]
        entry.update(step="reverting" if reverse else "applying", failure=None, result=None)
        self.save()
        try:
            result = effect(ident)
        except Error as error:
            entry["failure"] = error.code
            self.save()
            raise Error(error.code, f"{ident} · {error} Rollout stopped. Check plan {self.id} before continuing.") from None
        entry.update(step="reverted" if reverse else "installed", result=result)
        self.save()

    @property
    def reversing(self):
        return self.reverse_requested or any(e["step"] in {"reverting", "reverted"} for e in self.entries.values())

    def advance(self, *, pilot_only, recheck, gate, install, ready=None):
        """Pause cleanly before recording intent if per-target consent or evidence is missing."""
        if self.reversing:
            raise Error("rollout_closed", "Rollback has begun. Finish rollback or prepare a new plan.")
        if not pilot_only and self.entries[self.pilot]["step"] != "installed":
            raise Error("pilot_required", f"Pilot {self.pilot} first. No other agent was changed.")
        recheck()
        if pilot_only:
            if self.entries[self.pilot]["step"] != "installed" and (ready is None or ready(self.pilot)):
                self._switch(self.pilot, install)
            return
        for ident in self.order[1:]:
            if self.entries[ident]["step"] == "installed":
                continue
            if ready is not None and not ready(ident):
                break
            gate(self.pilot)
            self._switch(ident, install)

    def rollback(self, restore, *, ready=None):
        if self.plan["kind"] == "worker" and not self.reverse_requested:
            # Remember the direction even if the first agent isn't idle.
            self.reverse_requested = True
            self.save()
        for ident in reversed(self.order):
            if self.entries[ident]["step"] not in {"untouched", "reverted"}:
                if ready is not None and not ready(ident):
                    break
                self._switch(ident, restore, reverse=True)
