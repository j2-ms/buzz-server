"""One qualified dedicated worker switch under the operator state lock.

Verify both slots against the exact worker archives and extracted tool pins.
Approval of a new bundle never authorizes another target, a change of route
or a restart of an intentionally stopped service.
"""
from functools import lru_cache
from hashlib import sha256
import os
import stat

from . import config, dependencies, iron_route, worker_payload
from .account_commands import PAYLOAD_MODES
from .account_deployment import digest, matches_worker, slot_for, valid_worker, worker_metadata
from .errors import Error
from .rollout_deployment import Target, file_stamp, fingerprint, valid_pin


def _require(condition, message="The worker target changed. Check service status and the original maintenance plan."):
    if not condition:
        raise Error("maintenance_target", message)


def candidate():
    return worker_metadata(worker_payload.build())


def valid_candidate(value):
    return (isinstance(value, dict) and not {"slot", "legacy", "maintenance"}.intersection(value)
            and valid_worker({**value, "slot": 0}) and all(value.get(flag) is True for flag in (
                "iron_supported", "sender_policy_supported", "enrollment_supported",
                "owner_lifetime_supported", "full_ownership_supported")))


def valid(value):
    if not valid_pin(value, {"worker", "previous", "bundle", "retained", "route"}):
        return False
    previous = value["previous"]
    return (valid_worker(value["worker"]) and "slot" in value["worker"] and digest(value["bundle"], 64)
            and (previous is None or valid_worker(previous) and previous.get("slot") != value["worker"]["slot"])
            and (digest(value["retained"], 64) if previous and "slot" in previous else value["retained"] is None)
            and (digest(value["route"], 64) and value["harness"] == "pi" and value["worker"].get("iron_supported") is True
                 if value["protected"] else value["route"] is None))


def validate(value):
    _require(valid(value), "Cannot verify the maintenance target. Inspect the private plan and operator binding.")
    return value


def current(before, approved):
    return matches_worker(before["worker"], approved)


def upgradeable(before, approved):
    def version(worker):
        return tuple(int(part) for part in worker["version"].split("."))

    return (valid_candidate(approved) and not current(before, approved)
            and version(approved) >= version(before["worker"]))


def _same(before, observed):
    return all(observed[k] == before[k] for k in ("id", "identity", "account", "uid", "revision", "harness",
                                                  "protected", "route", "fingerprint", "prompt", "credential"))


def _candidate(before, worker, approved, plan):
    return (worker is not None and "maintenance" in worker and (plan is None or worker["maintenance"]["plan"] == plan)
            and worker["slot"] == slot_for(before["worker"], before["previous"]) and matches_worker(worker, approved))


def _installed(before, observed, approved, plan):
    return (_same(before, observed) and _candidate(before, observed["worker"], approved, plan)
            and observed["previous"] == before["worker"] and observed["retained"] == before["bundle"])


def selected(before, observed, approved, plan=None):
    return (_installed(before, observed, approved, plan) and observed["desired"] == before["desired"]
            and (not observed["invocation"] or observed["invocation"] != before["invocation"]))


def reverted(before, observed, approved, plan=None):
    return (_same(before, observed) and observed["worker"] == before["worker"] and observed["bundle"] == before["bundle"]
            and (observed["desired"] == "stopped" or before["desired"] == "running")
            and ((observed["previous"], observed["retained"]) == (before["previous"], before["retained"])
                 or _candidate(before, observed["previous"], approved, plan)))


def file_digest(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        _require(stat.S_ISREG(info.st_mode) and info.st_size <= limit)
        result = sha256()
        for block in iter(lambda: source.read(65536), b""):
            limit -= len(block)
            _require(limit >= 0)
            result.update(block)
        return result.hexdigest()


@lru_cache(maxsize=512)
def _verified_file(path, stamp):
    # A command may revisit a 200 MiB binary many times. Only reuse its hash
    # for the same root-owned inode, change time and size within this process.
    return file_digest(path, stamp[-1])


def _bundle(manager, worker, *, frozen=None):
    if not worker or "slot" not in worker:
        return None
    expected = {"worker.pyz": (None, worker["sha256"]), "buzz-acp.toml": (0, sha256(b"").hexdigest())}
    if frozen is None:
        for package in dependencies.PACKAGES:
            _require(worker["tools"].get(package["name"]) == {k: package[k] for k in ("version", "sha256")},
                     "Cannot qualify the retained tool versions. Check worker and rollback compatibility first.")
            for name, size in package["members"].values():
                expected[name] = size, package["member_sha256"][name]
        _require(expected.keys() == PAYLOAD_MODES.keys())
    else:
        _require(worker["tools"] == frozen["worker"]["tools"])
        _require((expected.keys() | {"buzz", "buzz-acp", "goose"}) == PAYLOAD_MODES.keys())
    commands = manager.commands
    directory = commands.deployment_directory(worker["slot"], prompt=False)
    contents = {}
    try:
        for name, mode in PAYLOAD_MODES.items():
            path = directory / name
            stamp = tuple(file_stamp(commands, path, mode))
            if name in expected:
                size = expected[name][0]
                _require(0 < stamp[-1] <= 16 * 1024 * 1024 if size is None else stamp[-1] == size)
            else:
                _require(frozen is not None and 0 < stamp[-1] <= 256 * 1024 * 1024)
            contents[name] = _verified_file(path, stamp)
            _require(name not in expected or contents[name] == expected[name][1])
            _require(tuple(file_stamp(commands, path, mode)) == stamp)
        if frozen is not None:
            # Qualification requires identical extracted tools in every slot.
            # Each worker.pyz was checked against its own exact SHA above.
            # Substitute only that SHA to check all other bytes against the
            # approved original bundle, independent of a later CLI's pins.
            _require(fingerprint({**contents, "worker.pyz": frozen["worker"]["sha256"]}) == frozen["bundle"])
    except (Error, OSError):
        raise Error("maintenance_payload", "Cannot verify the root-owned worker and tool files. "
                    "Check their permissions and hashes before changing this service.") from None
    return fingerprint(contents)


class _Target(Target):
    field, kind, marker_key = "worker", "maintenance", "plan"
    require = staticmethod(_require)
    validate = staticmethod(validate)

    def __init__(self, store, ident, *, interactive=False, resume=None, frozen=None):
        if frozen is not None:
            _require(validate(frozen)["id"] == ident)
        super().__init__(store, ident, interactive=interactive, resume=resume)
        worker = self.record["active"]["worker"]
        previous = self.record["previous"]["worker"]
        route = self.doc.get("iron")
        if route:
            _require(iron_route.trust(route["ca"])[1] == route["sha256"],
                     "The required Iron CA changed. Check the route and trust before continuing.")
        self.compatible(worker)
        self.pin.update(
            worker=worker, previous=previous, route=fingerprint(route) if route else None,
            bundle=_bundle(self.manager, worker, frozen=frozen), retained=_bundle(self.manager, previous, frozen=frozen),
            fingerprint=fingerprint([self.manager.binding.document(), self.policy,
                                     self.credential(self.record["previous"]["prompt"])]))

    def compatible(self, worker):
        _require("slot" in worker and ("iron" not in self.doc or worker.get("iron_supported"))
                 and (not config.BRIDGE_DEFAULTS.keys() & self.doc.keys() or self.deployment.supports_bridge_options(self.doc, worker))
                 and ("sender_policy" not in self.doc or self.deployment.supports_sender_policy(self.doc, worker))
                 and ("enrolled_owner" not in self.doc or self.deployment.supports_owner_lifetime(self.doc, worker)
                      and (not self.doc.get("owner_full") or self.deployment.supports_full_ownership(self.doc, worker))),
                 "This worker cannot preserve the required Iron route, owner grant, session, memory or sender settings.")

    def match(self, staged):
        _require(self.configuration() == staged["maintenance"]["configuration"],
                 "The configuration or fallback prompt changed. Inspect the dedicated agent before continuing.")
        if self.pin["protected"]:
            iron_route.require_runtime()


def snapshot(store, ident, *, frozen=None):
    return _Target(store, ident, frozen=frozen).observe()


def selection(store, ident, plan, *, frozen=None):
    """Evidence for status only when the full readiness check did not pass."""
    target = _Target(store, ident, resume=plan, frozen=frozen)
    supervisor = target.manager.supervisor
    pin = target.pin
    if target.pending:
        selected_unit = target.deployment.supervisor(target.pending["next"])
        if selected_unit.replacement_installed():
            supervisor = selected_unit
            worker = target.pending["next"]["worker"]
            pin = {**pin, "worker": worker, "bundle": _bundle(target.manager, worker, frozen=frozen),
                   "previous": pin["worker"], "retained": pin["bundle"]}
    return pin, supervisor.inspect()["ActiveState"]


def iron_verified(store, ident, invocation, *, frozen=None):
    """Only an explicit operator confirmation for the live route counts."""
    try:
        target = _Target(store, ident, frozen=frozen)
        evidence = target.doc.get("iron_observation")
        return bool(invocation and evidence and target.pin["protected"]
                    and evidence["revision"] == target.doc["revision"]
                    and evidence["invocation"] == invocation == target.observe()["invocation"])
    except (Error, OSError):
        return False


def verify(store, before, approved, plan, *, interactive=False, restored=False):
    frozen = before if restored else None
    target = _Target(store, before["id"], interactive=interactive, frozen=frozen)
    observed = target.observe()
    if restored:
        _require(reverted(before, observed, approved, plan))
        if _candidate(before, observed["previous"], approved, plan):
            target.match(observed["previous"])
    else:
        _require(selected(before, observed, approved, plan))
        target.match(observed["worker"])
    _require(snapshot(store, before["id"], frozen=frozen) == observed)
    return observed


def apply(store, before, approved, plan, *, interactive=False, authorize=None):
    _require(digest(plan, 20) and upgradeable(before, approved) and candidate() == approved,
             "Check the approved worker version and exact CLI build. Downgrades require a verified rollback.")
    target = _Target(store, before["id"], interactive=interactive, resume=plan)
    if target.pending:
        marker = target.pending["maintenance"]
        _require(target.pending["action"] == "worker upgrade" and target.pending["desired"] == before["desired"]
                 and marker["invocation"] == before["invocation"] and target.pin == {k: before[k] for k in target.pin})
        staged = target.pending["next"]["worker"]
    else:
        observed = target.observe()
        if selected(before, observed, approved, plan):
            confirmed = verify(store, before, approved, plan, interactive=interactive)
            if authorize:
                authorize()
            return confirmed
        _require(before == observed)
        configuration = target.configuration()
        staged = target.deployment.stage_worker(before["worker"], before["previous"], structured=not interactive,
                                                 authorize=authorize, expected=approved)
        staged = {**staged, "maintenance": {"plan": plan, "configuration": configuration}}
    _require(_candidate(before, staged, approved, plan))
    target.compatible(staged)
    _bundle(target.manager, staged)
    target.match(staged)
    if authorize:
        authorize()
    if not target.pending:
        _require(snapshot(store, before["id"]) == before)
        target.begin("upgrade", staged, plan, before["invocation"])
    target.finish()
    return verify(store, before, approved, plan)


def rollback(store, before, approved, plan, *, interactive=False, authorize=None):
    """No downloads and no candidate rebuild, even on a later CLI."""
    _require(digest(plan, 20))
    target = _Target(store, before["id"], interactive=interactive, resume=plan, frozen=before)
    if target.pending and target.pending["action"] == "worker upgrade":
        staged = target.pending["next"]["worker"]
        _require(target.pin == {k: before[k] for k in target.pin} and _candidate(before, staged, approved, plan))
        _bundle(target.manager, staged, frozen=before)
        target.match(staged)
        if authorize:
            authorize()
        target.cancel(before)
        target = _Target(store, before["id"], frozen=before)
    if not target.pending and not _installed(before, target.pin, approved, plan):
        return verify(store, before, approved, plan, interactive=interactive, restored=True)
    _require(_installed(before, target.pin, approved, plan)
             and (target.doc["desired"] == "stopped" or before["desired"] == "running"))
    target.compatible(before["worker"])
    target.match(target.pin["worker"])
    if authorize:
        authorize()
    if not target.pending:
        observed = target.observe(failed=True)
        target.begin("rollback", before["worker"], plan, observed and observed["invocation"])
    _require(target.pending["action"] == "worker rollback" and target.pending["next"]["worker"] == before["worker"]
             and (target.pending["desired"] == "stopped" or before["desired"] == "running"))
    target.finish()
    observed = verify(store, before, approved, plan, restored=True)
    _require(not observed["invocation"] or observed["invocation"] != target.pending["maintenance"]["invocation"])
    return observed
