"""Dedicated prompt switches. The caller holds the operator state lock for effects.

Only the operator binding, journal, native unit and trusted manager authorize a
switch. A target report can veto the switch, never select its files or service.
"""
from hashlib import sha256
import json
import os
import re

from . import account_lifecycle as lifecycle, config, recovery_record
from .account_commands import PAYLOAD_MODES
from .account_deployment import digest, slot_for
from .accounts import Bindings
from .errors import Error
from .storage import write_json


def _require(condition, message="The charter target changed. Check agent status and the original plan before continuing."):
    if not condition:
        raise Error("charter_target", message)


def valid(value):
    return bool(isinstance(value, dict) and set(value) == {
        "id", "identity", "account", "uid", "desired", "invocation", "protected", "harness", "revision",
        "fingerprint", "prompt", "credential", "previous", "previous_credential", "charter"}
        and isinstance(value["id"], str) and re.fullmatch(r"[a-z][a-z0-9-]{0,39}", value["id"])
        and isinstance(value["account"], str) and re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", value["account"])
        and digest(value["identity"], 64) and digest(value["fingerprint"], 64)
        and (value["desired"] == "running" and lifecycle.invocation({"InvocationID": value["invocation"]})
             or value["desired"] == "stopped" and value["invocation"] is None)
        and type(value["protected"]) is bool and isinstance(value["harness"], str)
        and type(value["charter"]) is bool and (not value["charter"] or value["prompt"] is not None)
        and value["harness"] in config.HARNESS_NAMES
        and all(type(value[k]) is int and value[k] > 0 for k in ("uid", "revision"))
        and all(value[key] is None and value[stamp] is None
                or digest(value[key], 32) and digest(value[stamp], 64)
                for key, stamp in (("prompt", "credential"), ("previous", "previous_credential"))))


def validate(value):
    _require(valid(value), "Cannot verify the pinned charter target. Keep the private plan and inspect it offline.")
    return value


def _hash(value):
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _file(commands, path, mode):
    info = commands.deployment_file(path, mode)
    # The prompt is root-only. Pin the checked inode and change time without
    # disclosing bytes or using sudo during plan and status.
    return [info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size]


def _credential(manager, prompt):
    if prompt is None:
        return None
    path = manager.commands.deployment_directory(prompt["slot"], prompt=True) / "prompt"
    stamp = _file(manager.commands, path, 0o600)
    _require(stamp[-1] <= 65536, "The selected or retained prompt exceeds the worker credential limit.")
    return _hash([prompt, stamp])


def _same(before, current):
    return all(before[k] == current[k] for k in ("id", "identity", "account", "uid", "fingerprint",
                                                "harness", "revision", "protected"))


def _installed(before, current, revision):
    return (_same(before, current) and current["charter"] and current["prompt"] == revision
            and current["previous"] == before["prompt"]
            and current["previous_credential"] == before["credential"])


def selected(before, current, revision, *, running=False):
    """Installation metadata matches. Use verify for exact bytes and target evidence."""
    return (_installed(before, current, revision) and current["desired"] == ("running" if running else before["desired"])
            and (current["invocation"] is None or current["invocation"] != before["invocation"]))


def reverted(before, current, revision):
    # An explicit stop wins, even if the original plan expected a restart.
    return (_same(before, current) and current["charter"] == before["charter"] and current["prompt"] == before["prompt"]
            and current["credential"] == before["credential"]
            and (current["desired"] == "stopped" or before["desired"] == "running")
            and (current["previous"] == revision
                 or (current["previous"], current["previous_credential"]) ==
                    (before["previous"], before["previous_credential"])))


class _Target:
    def __init__(self, store, ident, *, interactive=False, resume=None):
        bindings = Bindings(store)
        if not os.path.lexists(bindings.path(ident)):
            raise Error("dedicated_required", f"Choose a dedicated agent for {ident}. Check buzz-server fleet.")
        binding = bindings.load(ident)
        doc = self.doc = lifecycle.load(bindings, ident)
        _require(doc["phase"] == "ready" and "hold" not in doc and "recovery" not in doc
                 and not any(key.endswith("_pending") for key in doc) and not recovery_record.pending(store, ident),
                 f"Check buzz-server status {ident}. Resolve holds, recovery or unfinished changes first.")
        manager = self.manager = lifecycle.Lifecycle(store, binding, interactive=interactive, doc=doc)
        self.authenticated = False
        supervisor = manager.supervisor
        if supervisor.payload is None:
            raise Error("worker_upgrade_required", f"Run buzz-server worker upgrade {ident} before using shared charters.")
        self.deployment = manager.deployment
        self.record = self.deployment.record
        self.pending = self.record["pending"]
        if self.pending and (not resume or self.pending.get("charter", {}).get("revision") != resume):
            self.deployment.guard(None)
        _require(not os.path.lexists(supervisor.journal))
        if not self.pending:
            _require(not supervisor.root_file(manager.commands.stage_path, exact=False, missing=True))
        worker = self.record["active"]["worker"]
        _require("iron" not in doc or worker.get("iron_supported"))
        files = [_file(manager.commands, supervisor.payload / name, mode) for name, mode in PAYLOAD_MODES.items()]
        policy = {k: v for k, v in doc.items() if k not in {"desired", "reply_observation", "iron_observation"}}
        active, previous = self.record["active"]["prompt"], self.record["previous"]["prompt"]
        self.pin = {"id": ident, "identity": doc["identity"], "account": binding.account, "uid": binding.uid,
                    "protected": "iron" in doc, "harness": doc.get("harness", "goose"), "revision": doc["revision"],
                    "fingerprint": _hash([binding.document(), policy, worker, self.record["previous"]["worker"], files]),
                    "charter": bool(active and "configuration" in active),
                    "prompt": active and active["revision"], "credential": _credential(manager, active),
                    "previous": previous and previous["revision"], "previous_credential": _credential(manager, previous)}

    def observe(self, *, failed=False):
        state = self.manager.supervisor.inspect()
        token = lifecycle.invocation(state)
        if self.doc["desired"] == "running":
            _require(state["UnitFileState"] == "enabled",
                     f"Autostart changed. Check buzz-server status {self.doc['id']} before continuing.")
            if failed and state["ActiveState"] == "failed" and state["MainPID"] == "0":
                return None
            _require(state["ActiveState"] == "active" and state.get("SubState") == "running"
                     and state["Type"] == "notify" and int(state["MainPID"]) > 1 and token,
                     f"Cannot verify the running worker for {self.doc['id']}. Check its service and invocation.")
        else:
            self.manager.supervisor.require_disabled(state)
            _require(state["UnitFileState"] == "disabled")
            token = None
        return validate({**self.pin, "desired": self.doc["desired"], "invocation": token})

    def configuration(self):
        if not self.authenticated:
            self.manager.commands.authenticate()
            self.authenticated = True
        report = self.manager.target("charter-check", {"identity": self.doc["identity"], "revision": self.doc["revision"],
                                     "harness": self.pin["harness"], "sender_policy": self.doc.get("sender_policy")})
        _require(set(report) == {"desired", "configuration"} and digest(report["configuration"], 64)
                 and (report["desired"] == self.doc["desired"]
                      or self.pending and self.doc["desired"] == "stopped" and report["desired"] == "running"),
                 "Cannot verify the target configuration and fallback prompt. Inspect the dedicated account.")
        self.target_desired = report["desired"]
        return report["configuration"]

    def match(self, prompt, text):
        _require(prompt.get("configuration") == self.configuration(),
                 "The dedicated configuration or fallback prompt changed. Inspect it before continuing.")
        with self.deployment.prompt_source(text.encode()) as source:
            _require(self.manager.commands.prompt_matches(prompt["slot"], source),
                     "The installed credential does not match this charter. Inspect the dedicated unit.")

    def begin(self, action, candidate, revision, invocation):
        self.pending = self.record["pending"] = {
            "action": "prompt " + action, "charter": {"revision": revision, "invocation": invocation},
            "desired": self.doc["desired"],
            "next": {**self.record["active"], "prompt": candidate}}
        write_json(self.deployment.path, self.record)

    def finish(self):
        # stop() persists stopped before the unit can be replaced. start()
        # persists running BEFORE asking systemd. On a lost start acknowledgement
        # we may only observe the trusted new invocation, never start it twice.
        selected_unit = self.deployment.supervisor(self.pending["next"])
        installed = selected_unit.replacement_installed()
        token = self.pending["charter"]["invocation"]
        if installed and self.doc["desired"] == "running":
            _require(self.pending["desired"] == "running")
            self.manager.supervisor = selected_unit
            _require(self.observe()["invocation"] != token)
            self.record["previous"]["prompt"] = self.record["active"]["prompt"]
            self.deployment.commit(self.pending)
            return
        if self.doc["desired"] == "running":
            current = self.observe(failed=True)
            _require((current and current["invocation"]) == token)
        if self.doc["desired"] == "stopped":
            # A previous stop may have completed before its target-side update.
            # Already stopped agents need neither disable nor stop a second time.
            previous = self.manager.supervisor
            state = selected_unit.replace(previous) if installed else previous.inspect()
            if not installed and state["ActiveState"] == "active":
                # The process is still the exact worker whose stop we journaled.
                _require(self.pending["desired"] == "running" and token and lifecycle.invocation(state) == token
                         and state["UnitFileState"] in {"enabled", "disabled"} and state.get("SubState") == "running")
                if state["UnitFileState"] == "enabled":
                    previous.control("disable")
                state = previous.control("stop")
            previous.require_disabled(state)
            if self.target_desired != "stopped":
                self.manager.target("desired", {"identity": self.doc["identity"], "desired": "stopped"})
        self.deployment.finish(self.doc, stopped=self.doc["desired"] == "stopped")


def snapshot(store, ident):
    """No sudo or target access. Check worker, unit, enablement and invocation."""
    return _Target(store, ident).observe()


def selection(store, ident, revision):
    """Retain independent installation evidence when readiness is uncertain.

    Only for reports. Never use this partial observation to approve effects.
    """
    target = _Target(store, ident, resume=revision)
    supervisor = target.manager.supervisor
    pin = target.pin
    if target.pending:
        candidate = target.pending["next"]
        selected_unit = target.deployment.supervisor(candidate)
        if selected_unit.replacement_installed():
            supervisor = selected_unit
            prompt = candidate["prompt"]
            pin = {**pin, "prompt": prompt and prompt["revision"], "credential": _credential(target.manager, prompt)}
    state = supervisor.inspect()
    return pin, state["ActiveState"]


def query_manager(store, ident, identity, *, interactive=False):
    target = _Target(store, ident, interactive=interactive)
    current = target.observe()
    _require(current["identity"] == identity and current["invocation"])
    return target.manager


def verify(store, before, text, revision, *, interactive=False, running=False):
    target = _Target(store, before["id"], interactive=interactive)
    current = target.observe()
    _require(selected(before, current, revision, running=running))
    target.match(target.record["active"]["prompt"], text)
    _require(current == snapshot(store, before["id"]))
    return current


def apply(store, before, text, revision, *, interactive=False, authorize=None):
    _require(digest(revision, 32) and revision not in (before["prompt"], before["previous"])
             and config.text(text, 65536) and len(text.encode()) <= 65536)
    target = _Target(store, before["id"], interactive=interactive, resume=revision)
    if target.pending:
        _require(target.pending["action"] == "prompt activate" and target.pending["desired"] == before["desired"]
                 and target.pending["charter"]["invocation"] == before["invocation"]
                 and target.pin == {k: before[k] for k in target.pin})
        candidate = target.pending["next"]["prompt"]
    else:
        current = target.observe()
        if selected(before, current, revision):
            return verify(store, before, text, revision, interactive=interactive)
        _require(before == current)
        configuration = target.configuration()
        record = target.record
        slot = slot_for(record["active"]["prompt"], record["previous"]["prompt"])
        with target.deployment.prompt_source(text.encode()) as stage:
            target.manager.commands.stage_deployment(slot, {"prompt": stage}, prompt=True)
        candidate = {"slot": slot, "revision": revision, "configuration": configuration}
    target.match(candidate, text)
    if authorize:
        authorize()
    if not target.pending:
        _require(snapshot(store, before["id"]) == before)
        target.begin("activate", candidate, revision, before["invocation"])
    target.finish()
    return verify(store, before, text, revision)


def _restored(store, target, before, text, revision):
    current = target.observe()
    _require(reverted(before, current, revision))
    if current["previous"] == revision:
        # Also on a lost acknowledgement, verify the configuration we fell
        # back to and the exact displaced charter in the retained slot.
        target.match(target.record["previous"]["prompt"], text)
        _require(snapshot(store, before["id"]) == current)
    return current


def rollback(store, before, text, revision, *, interactive=False):
    target = _Target(store, before["id"], interactive=interactive, resume=revision)
    if target.pending and target.pending["action"] == "prompt activate":
        _require(target.pin == {k: before[k] for k in target.pin})
        target.match(target.pending["next"]["prompt"], text)
        if (target.doc["desired"] == target.pending["desired"] == before["desired"]
                and not target.deployment.supervisor(target.pending["next"]).replacement_installed()
                and not target.manager.supervisor.root_file(target.manager.commands.stage_path, exact=False, missing=True)):
            _require(target.observe() == before)
            target.record["pending"] = None
            write_json(target.deployment.path, target.record)
            return before
        # Never start an interrupted rollout just to undo it. Stop and settle
        # whichever of the two journaled definitions is actually installed.
        target.deployment.stop_pending(target.doc)
        target = _Target(store, before["id"], interactive=interactive)
    if not target.pending and not _installed(before, target.pin, revision):
        return _restored(store, target, before, text, revision)
    _require(_installed(before, target.pin, revision)
             and (target.doc["desired"] == "stopped" or before["desired"] == "running"))
    target.match(target.record["active"]["prompt"], text)
    if not target.pending:
        current = target.observe(failed=True)
        previous = target.record["previous"]["prompt"]
        target.begin("rollback" if previous else "clear", previous, revision, current and current["invocation"])
    _require(target.pending["action"] == ("prompt rollback" if before["prompt"] else "prompt clear")
             and (target.pending["desired"] == "stopped" or before["desired"] == "running"))
    target.finish()
    current = _restored(store, _Target(store, before["id"]), before, text, revision)
    _require(not current["invocation"] or current["invocation"] != target.pending["charter"]["invocation"])
    return current
