"""Pin and switch dedicated prompts through the rollout deployment guard."""
from . import config
from .account_commands import PAYLOAD_MODES
from .account_deployment import digest, slot_for
from .errors import Error
from .rollout_deployment import Target, credential, file_stamp, fingerprint, valid_pin


def _require(condition, message="The charter target changed. Check agent status and the original plan before continuing."):
    if not condition:
        raise Error("charter_target", message)


def valid(value):
    return (valid_pin(value, {"previous", "previous_credential", "charter"})
            and type(value["charter"]) is bool and (not value["charter"] or value["prompt"] is not None)
            and (value["previous"] is None and value["previous_credential"] is None
                 or digest(value["previous"], 32) and digest(value["previous_credential"], 64)))


def validate(value):
    _require(valid(value), "Cannot verify the pinned charter target. Keep the private plan and inspect it offline.")
    return value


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


class _Target(Target):
    field, kind, marker_key = "prompt", "charter", "revision"
    require = staticmethod(_require)
    validate = staticmethod(validate)

    def __init__(self, store, ident, *, interactive=False, resume=None):
        super().__init__(store, ident, interactive=interactive, resume=resume)
        files = [file_stamp(self.manager.commands, self.manager.supervisor.payload / name, mode)
                 for name, mode in PAYLOAD_MODES.items()]
        active, previous = self.record["active"], self.record["previous"]
        self.pin.update(
            fingerprint=fingerprint([self.manager.binding.document(), self.policy, active["worker"], previous["worker"], files]),
            charter=bool(active["prompt"] and "configuration" in active["prompt"]),
            previous=previous["prompt"] and previous["prompt"]["revision"],
            previous_credential=credential(self.manager, previous["prompt"]))

    def match(self, prompt, text):
        _require(prompt.get("configuration") == self.configuration(),
                 "The dedicated configuration or fallback prompt changed. Inspect it before continuing.")
        with self.deployment.prompt_source(text.encode()) as source:
            _require(self.manager.commands.prompt_matches(prompt["slot"], source),
                     "The installed credential does not match this charter. Inspect the dedicated unit.")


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
            pin = {**pin, "prompt": prompt and prompt["revision"], "credential": credential(target.manager, prompt)}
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
        target.cancel(before)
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
