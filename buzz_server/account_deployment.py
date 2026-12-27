"""Operator-side selection of dedicated worker payloads and approved prompts."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import secrets
import tempfile

from . import __version__, config, dependencies, worker_payload
from .account_commands import Commands, PAYLOAD_MODES
from .account_supervisor import AccountSystemd, conflict
from .errors import Error
from .storage import read_json, read_private, write_json


SUFFIX = ".deployment.json"
SLOTS = (0, 1, 2)
ACTIONS = {"worker upgrade", "worker rollback", "prompt activate", "prompt rollback", "prompt clear"}


def valid_slot(slot):
    return type(slot) is int and slot in SLOTS


def digest(value, size):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]+", value) is not None and len(value) == size


def valid_worker(value):
    if not isinstance(value, dict):
        return False
    if set(value) == {"legacy"}:
        return value["legacy"] in ("exec", "notify")
    if "maintenance" in value:
        receipt = value["maintenance"]
        if (not isinstance(receipt, dict) or set(receipt) != {"plan", "configuration"}
                or not digest(receipt["plan"], 20) or not digest(receipt["configuration"], 64)):
            return False
    if (set(value) - {"bridge_options_supported", "sender_policy_supported", "selected_senders_supported",
                      "enrollment_supported", "owner_lifetime_supported",
                      "full_ownership_supported", "iron_supported", "maintenance"} != {"slot", "version", "sha256", "tools"}
            or value.get("bridge_options_supported", True) is not True
            or value.get("iron_supported", True) is not True
            or value.get("enrollment_supported", True) is not True
            or value.get("full_ownership_supported", True) is not True
            or value.get("owner_lifetime_supported", True) is not True
            or value.get("selected_senders_supported", True) is not True
            or value.get("sender_policy_supported", True) is not True or not valid_slot(value["slot"])
            or not isinstance(value["version"], str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value["version"])
            or not digest(value["sha256"], 64) or not isinstance(value["tools"], dict)
            or set(value["tools"]) != {"buzz", "goose"}):
        return False
    return all(isinstance(pin, dict) and set(pin) == {"version", "sha256"}
               and isinstance(pin["version"], str) and re.fullmatch(r"[A-Za-z0-9.-]{1,40}", pin["version"])
               and digest(pin["sha256"], 64) for pin in value["tools"].values())


def valid_prompt(value):
    return (value is None or isinstance(value, dict) and set(value) - {"configuration"} == {"slot", "revision"}
            and ("configuration" not in value or digest(value["configuration"], 64))
            and valid_slot(value["slot"]) and digest(value["revision"], 32))


def valid_selection(value):
    return (isinstance(value, dict) and set(value) == {"worker", "prompt"} and valid_worker(value["worker"])
            and valid_prompt(value["prompt"]) and (value["prompt"] is None or "slot" in value["worker"]))


def slot_for(active, previous):
    used = {entry.get("slot") for entry in (active, previous) if entry is not None}
    return next(slot for slot in SLOTS if slot not in used)


def same_slot(left, right):
    return left is not None and right is not None and left.get("slot") == right.get("slot")


def worker_metadata(payload):
    return {"version": __version__, "sha256": hashlib.sha256(payload).hexdigest(), "sender_policy_supported": True,
            "bridge_options_supported": True, "selected_senders_supported": True,
            "enrollment_supported": True, "owner_lifetime_supported": True, "full_ownership_supported": True, "iron_supported": True,
            "tools": {p["name"]: {"version": p["version"], "sha256": p["sha256"]} for p in dependencies.PACKAGES}}


def matches_worker(candidate, metadata):
    return all(candidate.get(key) == value for key, value in metadata.items())


def read_prompt(source):
    prompt = read_private(source, 65536)
    try:
        if not config.text(prompt.decode("utf-8"), 65536, True):
            raise ValueError()
    except ValueError:
        raise Error("invalid_config", "Use an operator-owned private UTF-8 prompt file of at most 64 KiB.") from None
    return prompt


class Deployment:
    def __init__(self, lifecycle):
        self.lifecycle = lifecycle
        self.commands = lifecycle.commands
        self.path = lifecycle.bindings.root / (lifecycle.binding.id + SUFFIX)
        self.record = None
        if self.path.exists() or self.path.is_symlink():
            self.record = self.load()

    def load(self):
        value = read_json(self.path)
        if (not isinstance(value, dict) or set(value) != {"version", "active", "previous", "pending"}
                or type(value["version"]) is not int or value["version"] != 1
                or not valid_selection(value["active"]) or not isinstance(value["previous"], dict)
                or set(value["previous"]) != {"worker", "prompt"} or not valid_prompt(value["previous"]["prompt"])
                or value["previous"]["worker"] is not None and not valid_worker(value["previous"]["worker"])):
            conflict()
        active, previous, pending = value["active"], value["previous"], value["pending"]
        if any(same_slot(active[field], previous[field]) for field in ("worker", "prompt")):
            conflict()
        if pending is not None:
            if (not isinstance(pending, dict) or set(pending) - {"charter", "maintenance"} != {"action", "desired", "next"}
                    or not isinstance(pending["action"], str) or pending["action"] not in ACTIONS
                    or pending["desired"] not in ("stopped", "running") or not valid_selection(pending["next"])):
                conflict()
            field, verb = pending["action"].split()
            other = "prompt" if field == "worker" else "worker"
            candidate = pending["next"][field]
            if verb == "upgrade" and candidate and "maintenance" in candidate and "maintenance" not in pending:
                conflict()
            if "maintenance" in pending:
                worker = candidate if verb == "upgrade" else active["worker"]
                marker = pending["maintenance"]
                if (field != "worker" or not worker or "maintenance" not in worker
                        or not isinstance(marker, dict) or set(marker) != {"plan", "invocation"}
                        or marker["plan"] != worker["maintenance"]["plan"]
                        or marker["invocation"] is not None and not digest(marker["invocation"], 32)):
                    conflict()
            if verb == "activate" and candidate and "configuration" in candidate and "charter" not in pending:
                conflict()
            if "charter" in pending:
                charter = candidate if verb == "activate" else active["prompt"]
                marker = pending["charter"]
                if (field != "prompt" or not charter or "configuration" not in charter
                        or not isinstance(marker, dict) or set(marker) != {"revision", "invocation"}
                        or marker["revision"] != charter["revision"]
                        or marker["invocation"] is not None and not digest(marker["invocation"], 32)):
                    conflict()
            if (pending["next"][other] != active[other] or candidate == active[field]
                    or same_slot(candidate, active[field])
                    or verb == "rollback" and (candidate is None or candidate != previous[field])
                    or verb == "clear" and candidate is not None
                    or verb in {"upgrade", "activate"} and (candidate is None or "slot" not in candidate
                                                            or same_slot(candidate, previous[field]))):
                conflict()
        return value

    def supervisor(self, selected):
        return AccountSystemd(self.commands, worker_slot=selected["worker"].get("slot"),
                              prompt_slot=selected["prompt"]["slot"] if selected["prompt"] else None,
                              legacy_type=selected["worker"].get("legacy"), iron=self.lifecycle.supervisor.iron,
                              limits=self.lifecycle.supervisor.limits)

    def select(self):
        if self.record:
            self.lifecycle.supervisor = self.supervisor(self.record["active"])

    def remember_original(self, unit_type):
        self.record = {"version": 1, "active": {"worker": {"legacy": unit_type}, "prompt": None},
                       "previous": {"worker": None, "prompt": None}, "pending": None}

    def supports_bridge_options(self, doc, worker=None):
        if worker is None and self.record:
            worker = self.record["active"]["worker"]
        if worker is None or "legacy" in worker:
            return doc.get("initial_bridge_options_supported", False)
        return worker.get("bridge_options_supported", False)

    def supports_sender_policy(self, doc, worker=None, *, policy=None):
        selected = (policy or config.sender_policy(doc))["mode"] == "selected"
        if worker is None and self.record:
            worker = self.record["active"]["worker"]
        if worker is None or "legacy" in worker:
            return doc.get("initial_sender_policy_supported", False) and (
                not selected or doc.get("initial_selected_senders_supported", False))
        return worker.get("sender_policy_supported", False) and (
            not selected or worker.get("selected_senders_supported", False))

    def supports_enrollment(self, doc, worker=None):
        if worker is None and self.record:
            worker = self.record["active"]["worker"]
        if worker is None or "legacy" in worker:
            return doc.get("initial_enrollment_supported", False)
        return worker.get("enrollment_supported", False)

    def supports_owner_lifetime(self, doc, worker=None):
        if not self.supports_enrollment(doc, worker):
            return False
        if worker is None and self.record:
            worker = self.record["active"]["worker"]
        if worker is None or "legacy" in worker:
            return doc.get("initial_owner_lifetime_supported", False)
        return worker.get("owner_lifetime_supported", False)

    def supports_full_ownership(self, doc, worker=None):
        if not self.supports_owner_lifetime(doc, worker):
            return False
        if worker is None and self.record:
            worker = self.record["active"]["worker"]
        if worker is None or "legacy" in worker:
            return doc.get("initial_full_ownership_supported", False)
        return worker.get("full_ownership_supported", False)

    def validate(self, supervisor):
        if supervisor.payload is not None:
            for name, mode in PAYLOAD_MODES.items():
                self.commands.deployment_file(supervisor.payload / name, mode)
        if supervisor.credential is not None:
            self.commands.deployment_file(supervisor.credential, 0o600)

    def worker_rollback_error(self, doc, candidate):
        """Use the same saved compatibility checks for status and rollback."""
        if "sender_policy" in doc and not self.supports_sender_policy(doc, candidate):
            return Error("sender_policy_active", "This previous worker cannot enforce the current sender policy. Keep the current worker or upgrade.")
        if "iron" in doc and not candidate.get("iron_supported"):
            return Error("iron_required", "This previous worker cannot preserve the required Iron route.")
        if "limits" in doc and candidate.get("legacy") == "exec":
            return Error("limits_required", "This older worker lacks bounded startup retries. Keep the current worker and its limits.")
        if "legacy" in candidate and self.record["active"]["prompt"] is not None:
            return Error("prompt_active", f"Run buzz-server prompt clear {doc['id']} before rolling back to the original worker.")
        if "enrolled_owner" in doc and (not self.supports_owner_lifetime(doc, candidate)
                                        or doc.get("owner_full") and not self.supports_full_ownership(doc, candidate)):
            return Error("owner_enrolled", "This previous worker cannot preserve the installed owner grant.")
        if config.BRIDGE_DEFAULTS.keys() & doc.keys() and not self.supports_bridge_options(doc, candidate):
            return Error("bridge_options_active", "Reset session_policy to channel and memory_enabled to true before rolling back to this worker.")

    def report(self, started, *, doc=None):
        if self.record is None:
            return {"selected_worker": None, "running_worker": None, "previous_worker": None,
                    "worker_rollback_available": False, "prompt_revision": None, "previous_prompt_revision": None}
        active, previous = self.record["active"], self.record["previous"]

        def worker(entry):
            if entry is None or "legacy" in entry:
                return None
            return {key: entry[key] for key in ("version", "sha256", "tools")}

        def prompt(entry):
            return entry["revision"] if entry is not None else None

        selected = worker(active["worker"])
        charter = active["prompt"] and "configuration" in active["prompt"]
        rollback = previous["worker"] is not None
        if rollback and doc is not None:
            rollback = self.worker_rollback_error(doc, previous["worker"]) is None
        return {"selected_worker": selected, "running_worker": selected if started else None,
                **({"charter_plan": active["prompt"]["revision"][:20]} if charter else {}),
                "previous_worker": worker(previous["worker"]), "worker_rollback_available": rollback,
                "prompt_revision": prompt(active["prompt"]), "previous_prompt_revision": prompt(previous["prompt"])}

    def guard(self, action):
        if self.record and self.record["pending"]:
            if "maintenance" in self.record["pending"]:
                plan = self.record["pending"]["maintenance"]["plan"]
                raise Error("deployment_incomplete", f"A worker switch was interrupted. Check buzz-server maintain status {plan} "
                            f"or run buzz-server stop {self.lifecycle.binding.id} to cancel and stay offline.")
            if "charter" in self.record["pending"]:
                plan = self.record["pending"]["charter"]["revision"][:20]
                raise Error("deployment_incomplete", f"A charter switch was interrupted. Check buzz-server charter status {plan} "
                            f"or run buzz-server stop {self.lifecycle.binding.id} to cancel and stay offline.")
            pending = self.record["pending"]["action"]
            if action != pending:
                command = f"buzz-server {pending} {self.lifecycle.binding.id}"
                if pending == "prompt activate":
                    command += " --file PATH"
                raise Error("deployment_incomplete", f"Retry the original {command} command to finish the interrupted deployment.")

    def installed_tools(self):
        """Public binaries from previous deployments, never another login's private state.

        A prior installation may have skipped private downloads. Check each
        candidate's ownership, length and pinned digest again in stage_pins.
        """
        bindings = self.lifecycle.bindings
        for path in sorted(bindings.root.glob("*.deployment.json")):
            if path == self.path:
                continue
            try:
                binding = bindings.load(path.name.removesuffix(SUFFIX))
            except (Error, OSError):
                continue
            previous = Commands(bindings, binding)
            for slot in SLOTS:
                yield previous.deployment_directory(slot, prompt=False), 0, 0o755

    @contextmanager
    def worker_files(self, payload, active, previous, *, structured):
        """Prepare a verified bundle in a private directory without invoking sudo."""
        local = [(self.commands.deployment_directory(worker["slot"], prompt=False), 0, 0o755)
                 for worker in (active, previous) if worker and "slot" in worker]
        try:
            local.append((dependencies.bin_dir(self.lifecycle.bindings.store.root), os.getuid(), 0o700))
        except Error:
            pass
        if not active:
            local.extend(self.installed_tools())
        with tempfile.TemporaryDirectory(prefix=".deployment-", dir=self.path.parent) as temp:
            stage = Path(temp)
            (stage / "worker.pyz").write_bytes(payload)
            (stage / "buzz-acp.toml").touch()
            dependencies.stage_pins(stage, local=local, show_progress=not structured and dependencies.interactive())
            yield {name: stage / name for name in PAYLOAD_MODES}

    def stage_worker(self, active, previous, *, structured, authorize=None, expected=None):
        payload = worker_payload.build()
        version = worker_metadata(payload)
        if expected is not None and expected != version:
            raise Error("maintenance_changed", "The CLI built a different worker. Review a new maintenance preview.")
        if matches_worker(active, version):
            return active
        slot = slot_for(active, previous)
        with self.worker_files(payload, active, previous, structured=structured) as files:
            self.commands.authenticate()
            if authorize:
                authorize()
            self.commands.stage_deployment(slot, files)
        return {"slot": slot, **version}

    @contextmanager
    def prompt_source(self, prompt):
        with tempfile.TemporaryDirectory(prefix=".deployment-", dir=self.path.parent) as temp:
            staged = Path(temp) / "prompt"
            staged.touch(mode=0o600)
            staged.write_bytes(prompt)
            yield staged

    def stage_prompt(self, source, active, previous):
        prompt = read_prompt(source)
        slot = slot_for(active, previous)
        with self.prompt_source(prompt) as staged:
            self.commands.authenticate()
            self.commands.stage_deployment(slot, {"prompt": staged}, prompt=True)
        return {"slot": slot, "revision": secrets.token_hex(16)}

    def change(self, args, doc, action):
        lifecycle = self.lifecycle
        self.guard(action)
        if self.record and self.record["pending"]:
            selected = self.record["pending"]["next"]
            if action == "worker upgrade" and not matches_worker(selected["worker"], worker_metadata(worker_payload.build())):
                raise Error("deployment_incomplete", f"The CLI builds a different worker from the staged payload. Retry with the original CLI or run buzz-server stop {doc['id']} before upgrading again.")
            prompt = read_prompt(args.file) if action == "prompt activate" else None
            self.commands.authenticate()
            if prompt is not None:
                with self.prompt_source(prompt) as staged:
                    matches = self.commands.prompt_matches(selected["prompt"]["slot"], staged)
                if not matches:
                    raise Error("deployment_incomplete", f"The supplied prompt could not be matched to the staged revision. Verify operator sudo and retry with the original bytes, or run buzz-server stop {doc['id']} before activating a different revision.")
            return self.finish(doc)

        state = lifecycle.supervisor.inspect()
        if self.record is None:
            self.remember_original(state["Type"])
        active, previous = self.record["active"], self.record["previous"]
        field = args.operation
        if field == "prompt" and "legacy" in active["worker"]:
            raise Error("worker_upgrade_required", f"Run buzz-server worker upgrade {doc['id']} before managing prompt revisions.")
        if lifecycle.supervisor.root_file(self.commands.stage_path, exact=False, missing=True):
            conflict()
        if action == "worker upgrade":
            candidate = self.stage_worker(active[field], previous[field], structured=args.json)
        elif action == "prompt activate":
            candidate = self.stage_prompt(args.file, active[field], previous[field])
        elif action == "prompt clear":
            candidate = None
        else:
            candidate = previous[field]
            if candidate is None:
                raise Error("rollback_unavailable", f"No previous {field} revision is available.")
            if field == "worker" and (blocked := self.worker_rollback_error(doc, candidate)):
                raise blocked

        if candidate == active[field]:
            self.validate(lifecycle.supervisor)
            if action == "worker upgrade" and config.sender_policy(doc)["mode"] == "selected":
                self.commands.authenticate()
                lifecycle.check_selection(doc)
            return lifecycle.view(doc, state)
        if action not in ("worker upgrade", "prompt activate"):
            self.commands.authenticate()
        selection = {**active, field: candidate}
        selected = self.checked_selection(doc, selection)
        self.record["pending"] = {"action": action, "desired": doc["desired"], "next": selection}
        write_json(self.path, self.record)
        return self.finish(doc, selected=selected)

    def checked_selection(self, doc, selection):
        """Check the candidate before stopping the current worker, including on resume."""
        if "sender_policy" in doc and not self.supports_sender_policy(doc, selection["worker"]):
            raise Error("sender_policy_active", "The staged worker cannot enforce the current sender policy. "
                        f"Run buzz-server stop {doc['id']} and check the selected worker before upgrading.")
        selected = self.supervisor(selection)
        self.validate(selected)
        self.lifecycle.check_selection(doc, selection=selected)
        return selected

    def finish(self, doc, *, stopped=False, selected=None):
        lifecycle = self.lifecycle
        active, pending = self.record["active"], self.record["pending"]
        previous = self.supervisor(active)
        if selected is None:
            selected = self.checked_selection(doc, pending["next"])
        if not selected.replacement_installed() and not stopped:
            lifecycle.supervisor = previous
            lifecycle.stop(doc)
        selected.replace(previous)
        lifecycle.supervisor = selected
        field = pending["action"].split()[0]
        self.record["previous"][field] = active[field]
        try:
            if pending["desired"] == "running":
                lifecycle.start(doc, report=False)
        except Error as error:
            # The new selection is installed. Keep both revisions available
            # even if local readiness failed or is still pending.
            self.commit(pending)
            if "maintenance" in pending:
                plan = pending["maintenance"]["plan"]
                raise Error(error.code, f"{error} The worker selection changed. Check buzz-server maintain status {plan} "
                            "before resuming or rolling back.") from None
            if "charter" in pending:
                plan = pending["charter"]["revision"][:20]
                raise Error(error.code, f"{error} The prompt selection changed. Check buzz-server charter status {plan} "
                            "before resuming or rolling back.") from None
            if (field == "worker" and "sender_policy" in doc
                    and not self.supports_sender_policy(doc, self.record["previous"][field])):
                raise Error(error.code, f"{error} The previous worker cannot enforce this sender policy. "
                            f"Keep the agent stopped and inspect buzz-server status {doc['id']}.") from None
            rollback = "rollback" if self.record["previous"][field] is not None else "clear"
            raise Error(error.code, f"{error} The new selection is installed. Restore the previous selection with buzz-server {field} {rollback} {doc['id']}.") from None
        self.commit(pending)
        return lifecycle.view(doc)

    def commit(self, pending):
        self.record["active"] = pending["next"]
        self.record["pending"] = None
        write_json(self.path, self.record)

    def stop_pending(self, doc):
        """An explicit stop cancels an unpublished switch or stops its installed unit."""
        lifecycle = self.lifecycle
        active, pending = self.record["active"], self.record["pending"]
        pending["desired"] = "stopped"
        write_json(self.path, self.record)
        previous, selected = self.supervisor(active), self.supervisor(pending["next"])
        lifecycle.supervisor = selected.selection_for_stop(previous)
        lifecycle.stop(doc)
        if lifecycle.supervisor is selected:
            field = pending["action"].split()[0]
            self.record["previous"][field] = active[field]
            self.commit(pending)
        else:
            if selected.root_file(self.commands.stage_path, missing=True):
                self.commands.unlink_unit(stage=True)
            self.record["pending"] = None
            write_json(self.path, self.record)
        return lifecycle.view(doc)
