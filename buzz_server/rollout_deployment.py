"""Shared rollout interlocks and interrupted dedicated service switches.

The caller holds the operator store lock for effects. Only the operator
binding, journal, native unit and trusted manager authorize a switch.
The target account may veto it, never select its files or service.
"""
from hashlib import sha256
import json
import os
import re

from . import account_lifecycle as lifecycle, adoption_record, config, recovery_record, resource_limits
from .account_deployment import digest
from .accounts import Bindings
from .errors import Error
from .storage import write_json


def valid_pin(value, fields):
    return bool(isinstance(value, dict) and set(value) == fields | {
        "id", "identity", "account", "uid", "desired", "invocation", "protected",
        "harness", "revision", "fingerprint", "prompt", "credential"}
        and isinstance(value["id"], str) and re.fullmatch(r"[a-z][a-z0-9-]{0,39}", value["id"])
        and isinstance(value["account"], str) and re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", value["account"])
        and digest(value["identity"], 64) and digest(value["fingerprint"], 64)
        and (value["desired"] == "running" and lifecycle.invocation({"InvocationID": value["invocation"]})
             or value["desired"] == "stopped" and value["invocation"] is None)
        and type(value["protected"]) is bool and isinstance(value["harness"], str)
        and value["harness"] in config.HARNESS_NAMES
        and all(type(value[k]) is int and value[k] > 0 for k in ("uid", "revision"))
        and (value["prompt"] is None and value["credential"] is None
             or digest(value["prompt"], 32) and digest(value["credential"], 64)))


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def file_stamp(commands, path, mode):
    info = commands.deployment_file(path, mode)
    # The prompt is root-only. Pin the checked inode and change time without
    # disclosing bytes or using sudo during plan and status.
    return [info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size]


class Target:
    """The adapter provides field, kind, marker_key and its pin validator."""

    def __init__(self, store, ident, *, interactive=False, resume=None):
        bindings = Bindings(store)
        if not os.path.lexists(bindings.path(ident)):
            raise Error("dedicated_required", f"Choose a dedicated agent for {ident}. Check buzz-server fleet.")
        binding = bindings.load(ident)
        doc = self.doc = lifecycle.load(bindings, ident)
        self.require(doc["phase"] == "ready" and "hold" not in doc and "recovery" not in doc
                     and not any(key.endswith("_pending") for key in doc) and not recovery_record.pending(store, ident)
                     and not adoption_record.pending(store, ident),
                     f"Check buzz-server status {ident}. Resolve holds, adoption, recovery or unfinished changes first.")
        manager = self.manager = lifecycle.Lifecycle(store, binding, interactive=interactive, doc=doc)
        self.authenticated = False
        supervisor = manager.supervisor
        if supervisor.payload is None:
            raise Error("worker_upgrade_required", f"Run buzz-server worker upgrade {ident} before using rollouts.")
        self.deployment = manager.deployment
        self.record = self.deployment.record
        self.pending = self.record["pending"]
        if self.pending and (not resume or self.pending.get(self.kind, {}).get(self.marker_key) != resume):
            self.deployment.guard(None)
        self.require(not os.path.lexists(supervisor.journal))
        if not self.pending:
            self.require(not supervisor.root_file(manager.commands.stage_path, exact=False, missing=True))
        worker = self.record["active"]["worker"]
        self.require("iron" not in doc or worker.get("iron_supported"))
        self.policy = {k: v for k, v in doc.items() if k not in {"desired", "reply_observation", "iron_observation"}}
        active = self.record["active"]["prompt"]
        self.pin = {"id": ident, "identity": doc["identity"], "account": binding.account, "uid": binding.uid,
                    "protected": "iron" in doc, "harness": doc.get("harness", "goose"), "revision": doc["revision"],
                    "prompt": active and active["revision"], "credential": self.credential(active)}

    def credential(self, prompt):
        if prompt is None:
            return None
        commands = self.manager.commands
        path = commands.deployment_directory(prompt["slot"], prompt=True) / "prompt"
        stamp = file_stamp(commands, path, 0o600)
        self.require(stamp[-1] <= 65536, "The selected or retained prompt exceeds the worker credential limit.")
        return fingerprint([prompt, stamp])

    def observe(self, *, failed=False):
        state = self.manager.supervisor.inspect()
        token = lifecycle.invocation(state)
        if self.doc["desired"] == "running":
            self.require(state["UnitFileState"] == "enabled",
                         f"Autostart changed. Check buzz-server status {self.doc['id']} before continuing.")
            if failed and state["ActiveState"] == "failed" and state["MainPID"] == "0":
                return None
            self.require(state["ActiveState"] == "active" and state.get("SubState") == "running"
                         and state["Type"] == "notify" and int(state["MainPID"]) > 1 and token,
                         f"Cannot verify the running worker for {self.doc['id']}. Check its service and invocation.")
            # A lost acknowledgement can resume here without another start.
            # Verify the active budget before accepting that invocation.
            if "limits" in self.doc:
                resource_limits.require_active(self.manager.supervisor, state)
        else:
            self.manager.supervisor.require_disabled(state)
            self.require(state["UnitFileState"] == "disabled")
            token = None
        return self.validate({**self.pin, "desired": self.doc["desired"], "invocation": token})

    def configuration(self):
        if not self.authenticated:
            self.manager.commands.authenticate()
            self.authenticated = True
        request = {"identity": self.doc["identity"], "revision": self.doc["revision"],
                   "harness": self.pin["harness"], "sender_policy": self.doc.get("sender_policy")}
        if "selected_owner" in self.doc:
            request["owner"] = self.doc["selected_owner"]
        report = self.manager.target("charter-check", request)
        self.require(set(report) == {"desired", "configuration"} and digest(report["configuration"], 64)
                     and (report["desired"] == self.doc["desired"]
                          or self.pending and self.doc["desired"] == "stopped" and report["desired"] == "running"),
                     "Cannot verify the target configuration and fallback prompt. Inspect the dedicated account.")
        self.target_desired = report["desired"]
        return report["configuration"]

    def begin(self, action, candidate, key, invocation):
        self.pending = self.record["pending"] = {
            "action": self.field + " " + action, self.kind: {self.marker_key: key, "invocation": invocation},
            "desired": self.doc["desired"],
            "next": {**self.record["active"], self.field: candidate}}
        write_json(self.deployment.path, self.record)

    def finish(self):
        # stop() persists stopped before the unit can be replaced. start()
        # persists running BEFORE asking systemd. On a lost start acknowledgement
        # we may only observe the trusted new invocation, never start it twice.
        selected_unit = self.deployment.checked_selection(self.doc, self.pending["next"])
        installed = selected_unit.replacement_installed()
        token = self.pending[self.kind]["invocation"]
        if installed and self.doc["desired"] == "running":
            self.require(self.pending["desired"] == "running")
            self.manager.supervisor = selected_unit
            self.require(self.observe()["invocation"] != token)
            self.record["previous"][self.field] = self.record["active"][self.field]
            self.deployment.commit(self.pending)
            return
        if self.doc["desired"] == "running":
            current = self.observe(failed=True)
            self.require((current and current["invocation"]) == token)
        if self.doc["desired"] == "stopped":
            # A previous stop may have completed before its target-side update.
            # Already stopped agents need neither disable nor stop a second time.
            previous = self.manager.supervisor
            state = selected_unit.replace(previous) if installed else previous.inspect()
            if not installed and state["ActiveState"] == "active":
                # The process is still the exact worker whose stop we journaled.
                self.require(self.pending["desired"] == "running" and token and lifecycle.invocation(state) == token
                             and state["UnitFileState"] in {"enabled", "disabled"} and state.get("SubState") == "running")
                if state["UnitFileState"] == "enabled":
                    previous.control("disable")
                state = previous.control("stop")
            previous.require_disabled(state)
            if self.target_desired != "stopped":
                self.manager.target("desired", {"identity": self.doc["identity"], "desired": "stopped"})
        self.deployment.finish(self.doc, stopped=self.doc["desired"] == "stopped", selected=selected_unit)

    def cancel(self, before):
        if (self.doc["desired"] == self.pending["desired"] == before["desired"]
                and not self.deployment.supervisor(self.pending["next"]).replacement_installed()
                and not self.manager.supervisor.root_file(self.manager.commands.stage_path, exact=False, missing=True)):
            self.require(self.observe() == before)
            self.record["pending"] = None
            write_json(self.deployment.path, self.record)
            return
        # Never start an interrupted rollout just to undo it. Stop and settle
        # whichever of the two journaled definitions is actually installed.
        self.deployment.stop_pending(self.doc)
