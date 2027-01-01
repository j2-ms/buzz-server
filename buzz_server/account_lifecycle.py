"""Separate-account orchestration; operator state alone authorizes effects."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import stat
import tempfile
import time

from . import config, dependencies, enrollment, hold, iron, iron_route, observations, pi, worker_payload
from . import limits, resource_limits
from .accounts import Bindings, note_setup
from .account_commands import Commands
from .account_deployment import Deployment, SUFFIX as DEPLOYMENT_SUFFIX
from .account_supervisor import AccountSystemd
from .supervisor import service_warnings
from .shared_cli import NextStep
from .terminal import Guidance, cancel_start, check_start, notice
from .errors import Error
from .runtime import SELECTED_REQUIREMENT, STARTUP_EXIT, check_harness
from .storage import _unique_keys, read_json, read_private, write_json


RECORD_SUFFIXES = (".agent.json", ".unit-operation.json", DEPLOYMENT_SUFFIX)
STARTUP_ACTIONS = {
    "out_of_memory": "Systemd reported an out-of-memory kill. Check the worker's limits and host pressure.",
    "resources": "Systemd reported a resource failure. Check the host and the worker's limits.",
    "limits_preflight": "The worker's resource check failed before launch. Check cgroup v2 support with the host administrator.",
    "iron_unavailable": "Check Iron availability, the trusted CA, blocked destinations and allowed HTTPS route. Keep direct egress blocked.",
    "local_setup": "Check the dedicated worker prerequisites and agent configuration.",
    "profile_unconfirmed": "Check the relay URL, connectivity and admission for the printed Buzz identity.",
    "profile_refused": "Ask the relay administrator to check write access for the printed Buzz identity.",
    "local_runtime": "Check the installed runtime tools and agent configuration.",
    "startup_failed": "Check the system unit and the dedicated worker prerequisites.",
}
STARTUP_STATUS = {b"buzz-server:" + phase.encode(): phase for phase in
                  ("local_setup", "profile_unconfirmed", "local_runtime", "ready")}
EXIT_STAGE = {str(code): phase for phase, code in STARTUP_EXIT.items()}
EXIT_STAGE[str(STARTUP_EXIT["local_setup_refused"])] = "local_setup"


def render_startup(data):
    report = data["startup"]
    # A failed unit can remain in that state after a verified stop. Its
    # previous failure is not a request to retry or to bypass a pending edit.
    if data["desired"] == "stopped" and data["service_state"] == "failed" and report["failure_stage"]:
        yield f"Previous startup failure [{report['failure_stage']}] (historical).", None
        return
    profile = {
        "confirmed": "Profile publication confirmed.",
        "unconfirmed": "Profile publication unconfirmed.",
        "unobserved": "Profile publication unobserved.",
    }
    runtime = ("Local runtime process observed." if data["runtime_started"]
               else "Local runtime readiness unobserved.")
    yield profile[report["profile"]], "warning" if report["profile"] == "unconfirmed" else None
    yield runtime, None
    if report["failure_stage"]:
        stage = report["failure_stage"]
        yield f"Startup stage [{stage}]. {STARTUP_ACTIONS[stage]}", "warning"
        if stage in {"local_setup", "local_runtime"} and (data.get("configuration", {}).get("sender_policy") or {}).get("mode") == "selected":
            yield SELECTED_REQUIREMENT, None
    if report["retry"] == "pending":
        yield f"Systemd is retrying within its startup limit. To cancel, run\n  buzz-server stop {data['id']}", "progress"
    elif report["retry"] == "ended":
        yield f"Automatic retries ended. After correction, run\n  buzz-server start {data['id']}", None
    elif report["retry"] == "waiting":
        yield "The local readiness check has yet to complete.", "progress"
    elif report["retry"] == "unobserved" and data["desired"] == "running":
        yield "The installed worker does not report local readiness.", "warning"


def render_diagnostics(status):
    """Leave historical observations neutral, including past failures."""
    for stage in ("worker", "relay", "harness"):
        entry = status[stage]
        outcome = entry["outcome"].replace("_", " ")
        when = entry["observed_at"]
        if when is None:
            yield (f"No {stage} observation available." if outcome == "unknown"
                   else f"{stage.capitalize()}: {outcome}."), None
        else:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(when))
            age = ", historical" if entry["stale"] else ""
            tone = None
            if not entry["stale"]:
                if entry["outcome"] in {"ready", "connected", "admitted"}:
                    tone = "ready"
                elif entry["outcome"] in {"disconnected", "connection_failed", "refused", "failed", "authorization_failed"}:
                    tone = "warning"
            yield f"{stage.capitalize()}: {outcome} ({stamp}{age}).", tone
    relay = status["relay"]
    if relay["outcome"] in {"disconnected", "connection_failed", "refused"} and not relay["stale"]:
        yield "Check relay connectivity and admission for this agent.", None
    harness = status["harness"]
    if harness["outcome"] != "unknown" and not harness["stale"]:
        yield "Check the harness and provider setup. For expired access, stop the agent before renewing authorization.", None


def invocation(state):
    value = state.get("InvocationID", "")
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) and value != "0" * 32 else None


def valid_reply_observation(value):
    return (isinstance(value, dict) and set(value) == {"observed_at", "invocation", "revision"}
            and type(value["observed_at"]) is int and 0 < value["observed_at"] <= 9999999999
            and invocation({"InvocationID": value["invocation"]}) is not None
            and type(value["revision"]) is int and value["revision"] > 0)


def manifest_path(bindings, ident):
    return bindings.root / (ident + ".agent.json")


def adoption_active(store, doc):
    # A completion write can be interrupted after the manifest is unlocked.
    if "adoption_pending" in doc:
        return True
    if doc.get("harness") != "pi" or "retired" in doc:
        return False
    from .adoption_record import pending
    return pending(store, doc["id"])


def guard_edits(doc, op):
    """Recheck holds and incomplete edits on each attended operation."""
    if op != "limits":
        limits.guard(doc)
    hold.guard(doc, op)
    if doc.get("profile_change_pending") and op not in {"profile", "configure", "stop", "delete", "show", "status"}:
        raise Error("configuration_incomplete", "Retry profile set from the operator terminal with the same profile or supply a complete configuration.")
    if doc.get("owner_change_pending") and op not in {"owner", "stop", "delete", "show", "status"}:
        raise Error("enrollment_incomplete", "Retry owner enroll or run owner clear before starting or changing the worker.")
    pending = doc.get("sender_policy_pending")
    if isinstance(pending, dict):
        if op not in {"senders", "stop", "delete", "show", "status"}:
            raise Error("configuration_incomplete", "Finish the approved sender change before starting or editing.\n"
                        f"  buzz-server senders {doc['id']}")
    # Older full configuration changes still require the original file.
    elif pending and op not in {"configure", "owner", "stop", "delete", "show", "status"}:
        raise Error("configuration_incomplete", f"Retry the original buzz-server configure {doc['id']} --config PATH command before starting or changing the worker.")


def valid_sender_edit(doc):
    pending = doc.get("sender_policy_pending", True)
    if pending is True:
        return True
    return (isinstance(pending, dict) and set(pending) == {"owner", "sender_policy", "configuration", "previous_desired"}
            and pending["previous_desired"] in ("running", "stopped")
            and doc.get("desired") == "stopped" and type(doc.get("revision")) is int and doc["revision"] > 1
            and not {"owner_change_pending", "profile_change_pending", "iron_pending"}.intersection(doc)
            and all(isinstance(pending[k], str) and re.fullmatch("[0-9a-f]{64}", pending[k])
                    for k in ("owner", "configuration"))
            and all(doc.get(k, pending["owner"]) == pending["owner"] for k in ("selected_owner", "enrolled_owner"))
            and config.valid_sender_policy(pending["sender_policy"], owner=pending["owner"]))


def load(bindings, ident):
    value = read_json(manifest_path(bindings, ident))
    optional = {*config.BRIDGE_DEFAULTS, "initial_bridge_options_supported", "creation_id", "goose_creation",
                "harness", "sender_policy", "initial_sender_policy_supported", "sender_policy_pending", "reply_observation",
                "initial_selected_senders_supported", "selected_owner",
                "initial_enrollment_supported", "initial_owner_lifetime_supported", "owner_change_pending",
                "enrolled_owner", "owner_expires", "profile_change_pending", "owner_full",
                "initial_full_ownership_supported", "hold", "iron", "iron_pending", "iron_observation", "recovery", "retired",
                "adoption_pending", "adoption_abandoned", "limits", "limits_pending"}
    if (not isinstance(value, dict) or set(value) - optional != {"version", "id", "phase", "identity", "revision", "desired"}
            or not iron_route.valid_manifest(value) or not resource_limits.valid_manifest(value)
            or "retired" in value and (not isinstance(value["retired"], str)
                    or not re.fullmatch("[0-9a-f]{32}", value["retired"]) or value.get("hold") != "held"
                    or "recovery" in value or value.get("harness") != "pi")
            or "recovery" in value and (not isinstance(value["recovery"], str)
                    or not re.fullmatch("[0-9a-f]{32}", value["recovery"]) or value.get("harness") != "pi"
                    or value["phase"] not in ("creating", "ready") or value["identity"] is None)
            or "adoption_pending" in value and (not isinstance(value["adoption_pending"], str)
                    or not re.fullmatch("[0-9a-f]{32}", value["adoption_pending"]) or value.get("harness") != "pi"
                    or value["phase"] not in ("creating", "ready") or value["identity"] is None
                    or {"recovery", "retired", "creation_id"}.intersection(value))
            or "adoption_abandoned" in value and (not isinstance(value["adoption_abandoned"], str)
                    or not re.fullmatch("[0-9a-f]{32}", value["adoption_abandoned"]) or value.get("harness") != "pi"
                    or value["phase"] != "deleted" or value["desired"] != "stopped" or value["revision"] != 1
                    or value["identity"] is None or {"recovery", "retired", "creation_id", "adoption_pending",
                                                    "limits", "limits_pending"}.intersection(value))
            or "hold" in value and (value["hold"] not in ("holding", "held", "releasing")
                                    or value["phase"] != "ready" or value["desired"] != "stopped")
            or "creation_id" in value and (value.get("phase") != "creating"
                                           or not isinstance(value["creation_id"], str)
                                           or not re.fullmatch("[0-9a-f]{32}", value["creation_id"]))
            or "goose_creation" in value and (value["phase"] == "creating" or value.get("harness", "goose") != "goose"
                                              or not isinstance(value["goose_creation"], str)
                                              or not re.fullmatch("[0-9a-f]{64}", value["goose_creation"]))
            or not isinstance(value.get("harness", "goose"), str)
            or value.get("harness", "goose") not in config.HARNESS_NAMES
            or not config.valid_bridge_options(value)
            or value.get("initial_bridge_options_supported", True) is not True
            or not config.valid_sender_policy(config.sender_policy(value), owner=value.get("selected_owner"))
            or ("selected_owner" in value) != (config.sender_policy(value)["mode"] == "selected")
            or "selected_owner" in value and (not isinstance(value["selected_owner"], str)
                                               or not re.fullmatch("[0-9a-f]{64}", value["selected_owner"]))
            or value.get("initial_sender_policy_supported", True) is not True
            or value.get("initial_selected_senders_supported", True) is not True
            or value.get("initial_enrollment_supported", True) is not True
            or value.get("initial_owner_lifetime_supported", True) is not True
            or value.get("initial_full_ownership_supported", True) is not True
            or "owner_full" in value and (value["owner_full"] is not True or value.get("owner_expires", 0) is not None)
            or "owner_expires" in value and ("enrolled_owner" not in value or
                    value["owner_expires"] is not None and (type(value["owner_expires"]) is not int
                                                            or not 0 < value["owner_expires"] <= 4294967295))
            or value.get("owner_change_pending", True) is not True
            or "profile_change_pending" in value and (not isinstance(value["profile_change_pending"], str)
                                                      or not re.fullmatch("[0-9a-f]{64}", value["profile_change_pending"]))
            or "enrolled_owner" in value and (not isinstance(value["enrolled_owner"], str)
                                              or not re.fullmatch("[0-9a-f]{64}", value["enrolled_owner"]))
            or not valid_sender_edit(value)
            or "reply_observation" in value and not valid_reply_observation(value["reply_observation"])
            or type(value["version"]) is not int or value["version"] != 1 or value["id"] != ident
            or value["phase"] not in {"creating", "ready", "deleting", "unit_removed", "deleted"}
            or value["desired"] not in {"running", "stopped"}
            or type(value["revision"]) is not int or value["revision"] < 1
            or not (value["identity"] is None and value["phase"] == "creating" or
                    isinstance(value["identity"], str) and re.fullmatch(r"[0-9a-f]{64}", value["identity"]))):
        raise Error("unsafe_state", "The operator lifecycle record is corrupt. No action was authorized.")
    return value


def require_detached(store):
    """Called with installation-exclusive and state-mutation locks held."""
    directory = store.root / "accounts"
    if not directory.exists() and not directory.is_symlink():
        return
    try:
        bindings = Bindings(store)
        paths = list(bindings.root.glob("*.json"))
        sources = list(bindings.root.glob("*.unit"))
        if not paths and not sources:
            return
        bindings.trusted_layout()
        ids = {p.stem for p in paths if not p.name.endswith(RECORD_SUFFIXES)}
        if any(p.stem not in ids for p in sources):
            raise ValueError()
        # Orphan lifecycle/journal files cannot make uninstall appear safe.
        for path in paths:
            for suffix in RECORD_SUFFIXES:
                if path.name.endswith(suffix) and path.name.removesuffix(suffix) not in ids:
                    raise ValueError()
        for ident in sorted(ids):
            binding = bindings.load(ident)
            doc = load(bindings, ident)
            if doc["phase"] != "deleted" or doc["desired"] != "stopped":
                raise ValueError()
            if not Lifecycle(store, binding, doc=doc).supervisor.detached():
                raise ValueError()
    except (Error, OSError, ValueError, TypeError, KeyError):
        raise Error("dedicated_attached", "Uninstall refused: dedicated-account bindings may still own system units. Finish or retry create/delete with this installed CLI, delete each attached agent, then retry uninstall. Keep the operator state and bindings; inspect corrupt records offline.") from None


class Lifecycle:
    def __init__(self, store, binding, *, interactive=False, doc=None):
        self.bindings = Bindings(store)
        self.binding = binding
        self.commands = Commands(self.bindings, binding, interactive=interactive)
        self.supervisor = AccountSystemd(self.commands, iron=(doc or {}).get("iron"), limits=(doc or {}).get("limits"))
        self.deployment = Deployment(self)
        self.deployment.select()

    def save(self, doc):
        write_json(manifest_path(self.bindings, self.binding.id), doc)

    def target(self, operation, request=None, *, stdin=None, terminal=False, selection=None):
        if operation not in {"install", "apply", "desired", "status", "inference", "delete", "principal", "enroll",
                             "profile-show", "profile-set", "charter-check", "selection-check",
                             "senders-check", "senders-set"}:
            raise ValueError("unknown target operation")
        # Private prompts/configuration travel on stdin, never process argv.
        request_source = repr(request or {}) if terminal or operation == "install" else "json.loads(sys.stdin.buffer.read(524289))"
        program = (worker_payload.source("account_target") + "\nBINDING = " + repr(self.binding.document()) +
                   "\nOPERATION = " + repr(operation) + "\nREQUEST = " + request_source)
        if selection is not None and operation != "selection-check":
            raise ValueError("Only the preflight can inspect a different payload")
        payload = (selection or self.supervisor).payload
        if payload is not None:
            program += "\nPAYLOAD = Path(" + repr(str(payload)) + ")"
        program += "\nmain()\n"
        raw_request = None if terminal or operation == "install" else json.dumps(request or {}, ensure_ascii=False).encode()
        result = self.commands.target(program, input=raw_request, stdin=stdin, terminal=terminal)
        if terminal:
            return None
        try:
            if len(result) > 65536:
                raise ValueError()
            data = json.loads(result, object_pairs_hook=_unique_keys)
            if not isinstance(data, dict):
                raise ValueError()
            if (operation in {"apply", "selection-check", "senders-check"} and request and
                    config.sender_policy(request.get("config", request))["mode"] == "selected"
                    and set(data) == {"unsupported_selection"} and data["unsupported_selection"] is True):
                raise Error("unsupported_runtime", SELECTED_REQUIREMENT)
            if operation in {"install", "desired", "delete", "enroll", "profile-set", "selection-check", "senders-set"}:
                field = "installed" if operation == "install" else "applied"
                if set(data) != {field} or data[field] is not True:
                    raise ValueError()
            if operation == "profile-show":
                if set(data) != {"profile"}:
                    raise ValueError()
                config.validate_profile(data["profile"])
            return data
        except (Error, ValueError, RecursionError) as error:
            if isinstance(error, Error) and error.code == "unsupported_runtime":
                raise
            raise Error("target_report", "The target returned an invalid report. It does not authorize system-service actions.") from None

    def install_payload(self, *, structured=False):
        # Acquisition uses the existing pinned transport and exact extraction.
        # Nothing from the operator's install, state or home is copied wholesale.
        self.commands.progress("Preparing the dedicated worker and its pinned tools.")
        acquired_names = []
        with tempfile.TemporaryDirectory(prefix=".account-tools-", dir=self.bindings.root) as temp:
            stage = Path(temp)
            files = {"worker.pyz": stage / "worker.pyz"}
            files["worker.pyz"].write_bytes(worker_payload.build())
            installed = dependencies.bin_dir(self.bindings.store.root)
            for package in dependencies.PACKAGES:
                sub = stage / package["name"]
                sub.mkdir(mode=0o700)
                missing = []
                for name, size in package["members"].values():
                    path = installed / name
                    if not path.exists():
                        missing.append(name)
                        continue
                    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    with os.fdopen(fd, "rb") as source:
                        s = os.fstat(source.fileno())
                        if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_nlink != 1
                                or stat.S_IMODE(s.st_mode) != 0o700 or s.st_size != size):
                            dependencies.refused()
                        with (sub / name).open("xb") as destination:
                            shutil.copyfileobj(source, destination, 65536)
                if missing:
                    if not structured:
                        notice("Acquiring missing pinned dedicated-worker tools: " + ", ".join(missing) + ".")
                    acquired = sub / "acquired"
                    acquired.mkdir(mode=0o700)
                    if not structured and dependencies.interactive():
                        dependencies.acquire(package, acquired, show_progress=True)
                    else:
                        dependencies.acquire(package, acquired)
                    for name in missing:
                        os.replace(acquired / name, sub / name)
                    acquired_names.extend(missing)
                for name, _ in package["members"].values():
                    files[name] = sub / name
            header = {}
            for name, path in files.items():
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    for block in iter(lambda: stream.read(65536), b""):
                        digest.update(block)
                header[name] = {"size": path.stat().st_size, "sha256": digest.hexdigest()}
            raw = json.dumps(header, sort_keys=True).encode()
            # A private file supplies stdin so the pinned ~250 MiB binaries are
            # never materialized together in Python memory or command arguments.
            with tempfile.TemporaryFile(dir=stage) as stream:
                stream.write(struct.pack("!I", len(raw)))
                stream.write(raw)
                for name in ("worker.pyz", "buzz", "buzz-acp", "goose"):
                    with files[name].open("rb") as source:
                        shutil.copyfileobj(source, stream, 65536)
                stream.seek(0)
                self.commands.authenticate()
                self.commands.progress("Staging the worker under the dedicated account.")
                self.target("install", stdin=stream)
        return acquired_names

    def apply(self, doc, candidate, prompt, *, grant_sha256=None):
        if config.sender_policy(candidate)["mode"] == "selected":
            self.require_senders(doc, policy=candidate["sender_policy"])
        request = {"config": candidate, "prompt": prompt,
                   "revision": doc["revision"], "identity": doc["identity"]}
        if doc["identity"] is None:
            request["creation_id"] = doc["creation_id"]
        if "adoption_pending" in doc:
            request["adoption"] = doc["adoption_pending"]
            if grant_sha256 is not None:
                request["grant_sha256"] = grant_sha256
        result = self.target("apply", request)
        if (set(result) != {"identity", "revision"} or not isinstance(result["identity"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", result["identity"])
                or type(result["revision"]) is not int or result["revision"] != doc["revision"]
                or doc["identity"] is not None and doc["identity"] != result["identity"]):
            raise Error("target_report", "The target configuration report was invalid; no identity replacement was accepted.")
        doc["identity"] = result["identity"]
        doc.pop("sender_policy_pending", None)
        config.record_options(doc, candidate)
        self.save(doc)

    def configuration(self, doc, path, prepared=None):
        if prepared is None:
            candidate = config.load(path)
            prompt = read_private(candidate["prompt_file"], 65536).decode("utf-8")
        else:
            candidate, prompt = prepared
        kind = candidate["harness"]["kind"]
        if kind != doc.get("harness", "goose"):
            raise Error("harness_mismatch", "Keep the original harness and its private state together. Use a fresh dedicated agent for another harness.")
        check_harness(kind)
        if not config.text(prompt, 65536, True):
            config.invalid()
        return config.preserve_options(candidate, doc), prompt

    def create(self, doc, path, *, prepared=None, structured=False, expected_identity=None):
        # Validate input before downloads, target execution or root unit creation.
        candidate, prompt = self.configuration(doc, path, prepared)
        if config.sender_policy(doc)["mode"] == "selected" and not config.matches_senders(doc, candidate):
            raise Error("configuration_incomplete", "Retry with the same owner and selected senders. "
                        "You can review access again with configure after creation.")
        if doc["identity"] is not None or expected_identity is not None:
            # A fresh create and a restore can both stop just after publication.
            # Never replace its payload or private configuration while live.
            state = self.supervisor.inspect(missing=True)
            if state["LoadState"] != "not-found":
                self.supervisor.require_disabled(state)
        acquired = self.install_payload(structured=structured)
        if config.sender_policy(candidate)["mode"] == "selected" and not config.matches_senders(doc, candidate):
            # The target can commit before its acknowledgement arrives. Keep
            # the selection even if an older client omits it on retry.
            doc.update(sender_policy=candidate["sender_policy"], selected_owner=candidate["owner"])
            self.save(doc)
        if expected_identity is not None:
            # Only apply() may commit conversion from a fresh attempt to a
            # restore. Keep the original witness on disk until the key matches.
            doc["identity"] = expected_identity
            doc.pop("creation_id", None)
        doc["initial_bridge_options_supported"] = True
        doc["initial_sender_policy_supported"] = True
        doc["initial_selected_senders_supported"] = True
        doc["initial_enrollment_supported"] = True
        doc["initial_owner_lifetime_supported"] = True
        doc["initial_full_ownership_supported"] = True
        self.apply(doc, candidate, prompt)
        self.commands.progress("Installing the stopped system service and checking it with systemd.")
        self.supervisor.install()
        state = self.supervisor.inspect()
        self.supervisor.require_disabled(state)
        attempt = doc.pop("creation_id", None)
        if attempt and doc.get("harness", "goose") == "goose":
            # Mirror account_target.creation_marker only for a fresh create.
            # The target can attest to the file later without sending its bytes.
            marker = hashlib.sha256((attempt + ":" + doc["identity"]).encode("ascii")).digest()
            doc["goose_creation"] = hashlib.sha256(marker).hexdigest()
        doc["phase"] = "ready"
        self.save(doc)
        return {**self.view(doc, state), "tools_acquired": acquired}

    def status_text(self):
        try:
            return self.commands.startup_status()
        except Error:
            return b""

    def startup(self, state, raw=None):
        service = state["ActiveState"]
        if state["Type"] == "exec":
            return {"profile": "unobserved", "local_runtime": "unobserved",
                    "failure_stage": None, "retry": "unobserved"}
        # READY=1 is accepted by systemd only from the current native worker.
        # StatusText is advisory and is never read by service-action guards.
        if service == "active" and int(state["MainPID"]) > 1:
            return {"profile": "confirmed", "local_runtime": "ready",
                    "failure_stage": None, "retry": None}
        phase = None
        if service in {"activating", "failed"}:
            raw = self.status_text() if raw is None else raw
            phase = STARTUP_STATUS.get(raw)
            if phase is None:
                phase = observations.parse(raw, current=False)["worker"]["outcome"]
        retrying = state["SubState"] in {"auto-restart", "auto-restart-queued"}
        stage = None
        if retrying or service == "failed":
            exit_status = state.get("ExecMainStatus") if state.get("ExecMainCode") == "1" else None
            stage = {"oom-kill": "out_of_memory", "resources": "resources",
                     "preflight": "limits_preflight"}.get(resource_limits.resource_exit(state), EXIT_STAGE.get(exit_status))
            if stage is None:
                stage = phase if phase in STARTUP_ACTIONS else "startup_failed"
        return {"profile": ("confirmed" if stage == "local_runtime" or stage is None and phase in {"local_runtime", "ready"}
                            else "unconfirmed" if phase == "profile_unconfirmed" or stage in {"profile_refused", "profile_unconfirmed"}
                            else "unobserved"),
                "local_runtime": "unobserved", "failure_stage": stage,
                "retry": ("ended" if service == "failed" else "pending" if retrying
                          else "waiting" if service == "activating" else None)}

    def view(self, doc, state=None, *, guidance=False, verified_limits=None):
        limits.guard(doc)
        self.deployment.guard(None)
        if "hold" in doc:
            state = hold.system_state(self, doc)
        state = self.supervisor.inspect() if state is None else state
        raw = self.status_text() if state["Type"] == "notify" else b""
        startup = self.startup(state, raw)
        current = state["ActiveState"] in {"active", "activating"} and int(state["MainPID"]) > 1
        diagnostics = observations.parse(raw, current=current)
        from .first_reply import latest
        evidence, reply = latest(self.bindings.store, doc)
        diagnostics["reply"] = (observations.observed(evidence, reply["observed_at"],
                                current=current and state["ActiveState"] == "active" and doc["desired"] == "running"
                                and reply["invocation"] == invocation(state) and reply["revision"] == doc["revision"])
                                if reply else observations.observed())
        verified = evidence == "signed_reply" and not diagnostics["reply"]["stale"]
        deployment = self.deployment.report(startup["local_runtime"] == "ready", doc=doc)
        kind = doc.get("harness", "goose")
        prompt_source = "approved_snapshot" if deployment["prompt_revision"] else "agent_configuration"
        options = {**config.bridge_options(doc), "sender_policy": config.sender_summary(doc)}
        guided_edit = isinstance(doc.get("sender_policy_pending"), dict)
        if guided_edit:
            options["sender_policy"] = None
        elif doc.get("sender_policy_pending"):
            options = dict.fromkeys(options)
        return {"id": doc["id"], "identity": doc["identity"], "revision": doc["revision"],
                "desired": doc["desired"], "service_state": state["ActiveState"], "service_result": state.get("Result", "unknown"),
                "runtime_started": startup["local_runtime"] == "ready", "buzz_response_verified": verified, "startup": startup,
                "service_account": {"uid": self.binding.uid, "name": self.binding.account},
                "configuration": {"harness": kind, "provider": kind + "-managed", "model": None,
                                  **({"tool_permissions": pi.permissions()} if kind == "pi" else {}),
                                  "profile_configured": True, "prompt_configured": True, "prompt_source": prompt_source,
                                  "full_ownership_supported": self.deployment.supports_full_ownership(doc),
                                  **enrollment.summary(doc, current_worker=self.deployment.supports_owner_lifetime(doc)),
                                  **({"profile_change_pending": True} if doc.get("profile_change_pending") else {}),
                                  **options},
                "unit": self.binding.service, "service_scope": "system", "phase": doc["phase"],
                **({"recovery_active": True} if "recovery" in doc else {}),
                **({"adoption_active": True, "autostart": state["UnitFileState"] == "enabled"}
                   if adoption_active(self.bindings.store, doc) else {}),
                **({"retired": True} if "retired" in doc else {}),
                "deployment": deployment, "diagnostics": diagnostics, **hold.summary(doc),
                **({"resource_limits": verified_limits or resource_limits.report(self.supervisor, state)}
                   if self.supervisor.limits or resource_limits.resource_exit(state) else {}),
                **({"senders_pending": True} if guidance and guided_edit else {}),
                **(service_warnings(doc, state) if guidance else {}),
                **({"iron": iron.report(doc, state)} if "iron" in doc else {})}

    def desired(self, doc, value):
        doc["desired"] = value
        self.save(doc)
        request = {"identity": doc["identity"], "desired": value}
        if value == "running" and "selected_owner" in doc:
            request.update(owner=doc["selected_owner"], sender_policy=doc["sender_policy"], revision=doc["revision"])
        self.target("desired", request)

    def require_senders(self, doc, *, policy=None):
        policy = policy or config.sender_policy(doc)
        if policy["mode"] == "owner-only":
            return
        # During a deployment the verified unit may already point at the new
        # worker, before the operator commits the selection after startup.
        record = self.deployment.record
        staged = record["pending"]["next"]["worker"] if record and record["pending"] else None
        worker = staged if staged and staged.get("slot") == self.supervisor.worker_slot else None
        if not self.deployment.supports_sender_policy(doc, worker, policy=policy):
            raise Error("worker_upgrade_required", "The installed worker cannot enforce this sender policy. "
                        f"Upgrade it before continuing.\n  buzz-server worker upgrade {doc['id']}")

    def check_selection(self, doc, candidate=None, *, selection=None):
        settings = candidate if candidate is not None else doc
        if config.sender_policy(settings)["mode"] == "selected":
            # A missing tool or unsupported kernel should veto a change before
            # it interrupts an existing service or reserves a pending edit.
            request = {"identity": doc["identity"], "sender_policy": settings["sender_policy"]}
            if candidate is None:
                request.update(owner=doc["selected_owner"], revision=doc["revision"])
            else:
                request["owner"] = candidate["owner"]
            self.target("selection-check", request, selection=selection)

    def start(self, doc, *, report=True, trial=False, after_stop=False):
        limits.guard(doc)
        self.require_senders(doc)
        self.supervisor.inspect()
        self.deployment.validate(self.supervisor)
        resource_limits.require_available(self.supervisor.limits)
        if not after_stop:
            self.check_selection(doc)
        self.desired(doc, "running")
        if after_stop:
            # The target had control while acknowledging both desired-state
            # writes. Only the manager can confirm it is still safe to start.
            self.supervisor.require_disabled(self.supervisor.inspect())
        self.commands.progress(f"Starting {doc['id']} and checking readiness…")
        launched = self.supervisor.start(trial=trial)
        deadline = time.monotonic() + 10
        while True:
            state = self.supervisor.inspect()
            if (state["ActiveState"] == "active" and int(state["MainPID"]) > 1
                    and state["UnitFileState"] == ("disabled" if trial else "enabled")):
                try:
                    verified = resource_limits.require_active(self.supervisor, state)
                except resource_limits.Unverified as error:
                    if not launched:
                        raise
                    raise self.stop_for_limits(doc, error) from None
                return self.view(doc, state, verified_limits=verified) if report else None
            if state["Type"] == "notify" and state["ActiveState"] == "failed":
                report = self.startup(state)
                stage = report["failure_stage"]
                raise Guidance(stage, f"{STARTUP_ACTIONS[stage]} Automatic retries ended.",
                               NextStep("After correction, run", literal=f"buzz-server start {doc['id']}"))
            if time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        report = self.startup(state)
        stage = report["failure_stage"]
        detail = (f"{STARTUP_ACTIONS[stage]} Systemd is retrying within its startup limit."
                  if stage else "Startup was not observed within ten seconds.")
        raise Guidance(stage or "start_unverified", detail, check_start(doc["id"]), cancel_start(doc["id"]))

    def stop_for_limits(self, doc, error):
        """Contain a new launch even if operator storage or the target fails."""
        ident = doc["id"]
        try:
            # Recheck the binding and the root unit before every action.
            # Neither a PID nor an observed cgroup authorizes a stop.
            self.supervisor.stop(failed_limits=True)
            try:
                self.desired(doc, "stopped")
                recorded = True
            except (Error, KeyboardInterrupt, OSError):
                recorded = False
            # The target had control during the write. Only a fresh
            # observation of the same unit can confirm it is still off.
            self.supervisor.require_disabled(self.supervisor.inspect())
        except (Error, KeyboardInterrupt, OSError):
            outcome = ("I couldn't verify a complete stop. The worker may still run or restart.\n"
                       f"{self.service_observation()}\nCheck the service with the host administrator "
                       f"and retry the stop\n  buzz-server stop {ident}")
        else:
            outcome = "Systemd confirmed the stop. Automatic starts are off."
            if not recorded:
                outcome += (f" I couldn't confirm the saved stopped state. Retry the stop\n"
                            f"  buzz-server stop {ident}")
        return Error(error.code, f"{error.reason}\n{outcome}\nCheck the limits before starting again\n"
                     f"  buzz-server limits show {ident}")

    def service_observation(self):
        try:
            state = self.supervisor.inspect()
            return (f"Systemd reports {state['ActiveState']}. Automatic starts are "
                    + ("on." if state["UnitFileState"] == "enabled" else "off."))
        except (Error, OSError):
            return "I couldn't verify the service or automatic starts."

    def stop_service(self, doc):
        doc["desired"] = "stopped"
        self.save(doc)
        # Trusted system proof comes first. An agent can neither prevent nor
        # authorize the stop by forging or withholding its target-side report.
        self.supervisor.stop()

    def acknowledge_stop(self, doc):
        self.target("desired", {"identity": doc["identity"], "desired": "stopped"})

    def stop(self, doc):
        self.stop_service(doc)
        self.acknowledge_stop(doc)

    def restart(self, doc):
        """Stop once, then start the same verified selection under the state lock."""
        ident = doc["id"]
        self.require_senders(doc)
        self.supervisor.inspect()
        self.deployment.validate(self.supervisor)
        resource_limits.require_available(self.supervisor.limits)
        self.commands.authenticate()
        self.check_selection(doc)
        self.commands.progress(f"Stopping {ident} and checking that its processes have exited.")
        step = "I couldn't confirm the stop. No start was requested."
        try:
            self.stop_service(doc)
            step = ("Systemd confirmed the stop. The dedicated account didn't confirm the stopped state. "
                    "No start was requested.")
            self.acknowledge_stop(doc)
            step = "Systemd confirmed the stop, but I couldn't verify it again. No start was requested."
            self.supervisor.require_disabled(self.supervisor.inspect())
            step = "Stop confirmed. I couldn't confirm the new worker."
            result = self.start(doc, after_stop=True)
            # No new reply can have been recorded while we held the lock.
            # Never attribute an old check to a reused invocation ID.
            reply = result["diagnostics"]["reply"]
            if reply["observed_at"] and not reply["stale"]:
                raise Error("start_unverified", "The manager still reports an earlier worker's invocation.")
            note_setup(self.bindings.store, doc, "done")
            return result
        except (Error, KeyboardInterrupt, OSError) as error:
            if isinstance(error, Error) and error.code == "limits_unverified":
                raise Error(error.code, f"{ident} restart incomplete. {error}\n"
                            f"Check the service before retrying\n  buzz-server status {ident}") from None
            # A lost acknowledgement can be on either side of a systemd
            # effect. Observe once without sudo and never repeat the effect.
            observed = self.service_observation()
            code = (error.code if isinstance(error, Error) else
                    "interrupted" if isinstance(error, KeyboardInterrupt) else "local_failure")
            reason = (str(error) if isinstance(error, Error) and code not in STARTUP_ACTIONS
                      else STARTUP_ACTIONS.get(code, ""))
            detail = f"\n{reason}" if reason else ""
            raise Error(code, f"{ident} restart incomplete. {step}\n{observed}{detail}\n"
                        f"Check before retrying\n  buzz-server status {ident}\n"
                        f"To stop any retries and turn off automatic starts\n  buzz-server stop {ident}") from None

    def profile(self, args, doc):
        pending = doc.get("profile_change_pending")
        if args.profile_operation == "show":
            self.commands.authenticate()
            ref = {"identity": doc["identity"], "revision": doc["revision"]}
            report = self.target("profile-show", {**ref, "pending": bool(pending)})
            return {"id": doc["id"], **ref, "profile": report["profile"]}
        if args.profile_operation != "set":
            raise Error("usage", "Use profile show or profile set.")
        profile = config.validate_profile(args.profile)
        digest = hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()
        if pending and digest != pending:
            raise Error("configuration_incomplete", "Retry profile set from the operator terminal with the same profile or supply a complete configuration.")
        self.commands.authenticate()
        running = doc["desired"] == "running"
        self.stop(doc)
        # Reserve the revision before contacting the target. If its response
        # is lost, stale clients cannot overwrite the edit or restart it.
        if not pending:
            doc["revision"] += 1
            doc["profile_change_pending"] = digest
            self.save(doc)
        self.target("profile-set", {"identity": doc["identity"], "revision": doc["revision"], "profile": profile})
        del doc["profile_change_pending"]
        self.save(doc)
        return self.start(doc) if running else self.view(doc)

    def execute(self, args, doc):
        op = args.operation
        if "retired" in doc:
            if op in {"show", "status"}:
                return self.view(doc)
            if op != "delete":
                raise Error("agent_retired", "This copy was retired after recovery. It cannot start or be released.")
            # Keep the removal journal. The ordinary deletion path verifies
            # detachment again before removing the private target definition.
            hold.system_state(self, doc)
            doc.pop("retired")
            doc.pop("hold")
        if op == "stop" and "iron_pending" in doc:
            return iron.stop_pending(doc, self)
        if op == "stop" and "limits_pending" in doc:
            return limits.stop_pending(self, doc)
        iron.guard(args, doc)
        if op == "limits":
            self.deployment.guard(None)
            if args.limits_operation == "set":
                guard_edits(doc, op)
            return limits.manage(self, doc, args)
        limits.guard(doc)
        if op in {"hold", "release"}:
            self.deployment.guard(None)
            return hold.system_change(self, doc, op)
        guard_edits(doc, op)
        if op in {"worker", "prompt"}:
            return self.deployment.change(args, doc, op + " " + args.deployment_operation)
        if op == "stop" and self.deployment.record and self.deployment.record["pending"]:
            self.commands.authenticate()
            return self.deployment.stop_pending(doc)
        self.deployment.guard(None)
        if op == "iron":
            return iron.manage(args, doc, self)
        if op == "profile":
            return self.profile(args, doc)
        if op == "owner":
            return enrollment.manage(args, doc, self.supervisor, self.save, self)
        if op in {"show", "status"}:
            return self.view(doc, guidance=not getattr(args, "json", True))
        if op == "diagnostics":
            state = self.supervisor.inspect()
            token = invocation(state)
            if token is None or state["ActiveState"] != "active" or int(state["MainPID"]) <= 1:
                raise Error("reply_unrecorded", "Record a reply while the worker that sent it is still active.")
            doc["reply_observation"] = {"observed_at": int(time.time()), "invocation": token, "revision": doc["revision"]}
            self.save(doc)
            return self.view(doc, state)
        if op == "restart":
            return self.restart(doc)
        if op == "start":
            self.commands.authenticate()
            result = self.start(doc)
            note_setup(self.bindings.store, doc, "done")
            return result
        if op == "stop":
            self.commands.authenticate()
            self.stop(doc)
            note_setup(self.bindings.store, doc, "done")
            return self.view(doc, guidance=not getattr(args, "json", True))
        if op == "configure":
            candidate, prompt = self.configuration(doc, args.config)
            if "enrolled_owner" in doc and doc["enrolled_owner"] != candidate["owner"]:
                raise Error("owner_enrolled", "Stop the agent and clear the existing grant before changing its principal.")
            if config.BRIDGE_DEFAULTS.keys() & candidate.keys() and not self.deployment.supports_bridge_options(doc):
                raise Error("worker_upgrade_required", f"Run buzz-server worker upgrade {doc['id']} before changing sessions or memory.")
            self.require_senders(doc, policy=config.sender_policy(candidate))
            self.commands.authenticate()
            self.check_selection(doc, candidate)
            running = doc["desired"] == "running"
            self.stop(doc)
            doc["revision"] += 1
            # Selected starts check the target revision even when only the
            # prompt changed. Require a retry until the target confirms it.
            selected = config.sender_policy(candidate)["mode"] == "selected"
            if (doc.pop("profile_change_pending", None) or selected or not config.matches_senders(doc, candidate)
                    or config.bridge_options(candidate) != config.bridge_options(doc)):
                doc["sender_policy_pending"] = True
                # An old client can retry a lost acknowledgement without the
                # optional policy field. Preserve the requested restriction,
                # while showing no effective policy until apply succeeds.
                if selected:
                    doc.update(sender_policy=candidate["sender_policy"], selected_owner=candidate["owner"])
            self.save(doc)
            self.apply(doc, candidate, prompt)
            return self.start(doc) if running else self.view(doc)
        if op == "inference":
            if "iron" in doc:
                raise Error("iron_required", "Native setup cannot guarantee the required Iron route. Manage provider access on the proxy host.")
            if doc["desired"] != "stopped":
                raise Error("stop_required", f"Wait for current work to finish, then run buzz-server stop {doc['id']} before provider setup.")
            self.commands.authenticate()
            if not self.supervisor.stopped():
                raise Error("stop_required", f"I couldn't verify a clean stop. Run buzz-server stop {doc['id']} before provider setup.")
            if doc.get("harness") == "pi":
                note_setup(self.bindings.store, doc, "done")
                hint = "" if "adoption_pending" in doc else " For Iron, quit without signing in and follow docs/iron.md."
                self.commands.progress("In Pi, use /login to sign in, /model to choose a model and /quit to finish." + hint)
            self.target("inference", {"identity": doc["identity"]}, terminal=True)
            return {"id": doc["id"], "harness": doc.get("harness", "goose"), "setup_exited": True,
                    **({"adoption_active": True} if "adoption_pending" in doc else {}), "buzz_response_verified": False}
        if op == "delete":
            self.commands.authenticate()
            if doc["phase"] != "unit_removed":
                doc["phase"] = "deleting"
                doc["desired"] = "stopped"
                self.save(doc)
                # remove() also handles its own journaled post-unlink retry.
                if not self.supervisor.journal.exists():
                    self.supervisor.stop()
                self.supervisor.remove()
                doc["phase"] = "unit_removed"
                self.save(doc)
            else:
                self.supervisor.remove()
            self.target("delete", {"identity": doc["identity"]})
            doc["phase"] = "deleted"
            self.save(doc)
            return {"id": doc["id"], "deleted": True, "worker_stopped": True, "data_retained": True,
                    "linux_account_deleted": False, "buzz_history_deleted": False}
        raise Error("usage", "This command is not available for a dedicated-account agent.")
