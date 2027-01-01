"""Attended, one-at-a-time native sign-in. No provider settings enter the plan."""
from datetime import date
import os
import re
import time
from types import SimpleNamespace

from . import account_lifecycle, config, dependencies, fleet, identity, recovery_record, rollout, terminal
from .account_commands import PAYLOAD_MODES
from .account_deployment import digest
from .accounts import Bindings
from .errors import Error
from .rollout_deployment import Target, file_stamp, fingerprint, valid_pin
from .storage import Store, agent_id, atomic, private_dir, read_private
from .supervisor import Systemd, cgroup_empty


KIND = "renew"
ACTIVE = ("stopping", "signing_in", "exited", "starting", "recording")
REASONS = {
    "iron_required": "Renew on the Iron proxy host. Keep direct access blocked.",
    "shared_uid": "Check the shared dedicated account with the host administrator.",
    "active_attempt": "Resolve the existing sign-in first. Check\n  buzz-server maintain renew status",
    "worker_upgrade_required": "Unversioned worker. Use the single-agent sign-in procedure or review a worker upgrade.",
    "unavailable": "Check agent status, account, holds and interrupted operations before making a new plan.",
    "changed": "The agent or its service changed. Review current state before continuing.",
    "reminder_changed": "The operator reminder changed. Check fleet before making a new plan.",
    "unknown_reminders": "Check permissions and the private login-deadlines.json file.",
}


def register(commands, parser):
    root = commands.add_parser("renew", help="Work through sign-in reminders privately, one agent at a time",
        description="Check expiring sign-ins. Only resume can open a native sign-in screen.",
        allow_abbrev=False,
        epilog="No automatic sign-in, restart, credential inspection or provider test.",
        examples=(("Check reminders", "buzz-server maintain renew preview"),
                  ("Save a queue", "buzz-server maintain renew plan"),
                  ("Find queues after a disconnect", "buzz-server maintain renew status")))
    steps = root.add_subparsers(dest="renew_step", required=True, parser_class=parser, metavar="STEP")

    def step(name, purpose):
        return steps.add_parser(name, help=purpose, description=purpose, allow_abbrev=False)

    for name, help_text in (("preview", "See upcoming operator reminders and blockers without changes"),
                            ("plan", "Save a private queue without changing agents")):
        sub = step(name, help_text)
        sub.add_argument("ids", nargs="*", type=agent_id, metavar="ID", help="Limit the queue to these agents")
        sub.add_argument("--through", metavar="YYYY-MM-DD", help="Include reminders through this UTC date (default next Monday)")
    for name, help_text in (
        ("status", "Find queues or check one against current state, without sudo"),
        ("resume", "Open one native sign-in in a private terminal or reconcile an interrupted confirmation"),
        ("confirm", "Record independently checked access and update one reminder"),
        ("defer", "Leave this agent for a later plan without changing the service or reminder"),
    ):
        sub = step(name, help_text)
        sub.add_argument("plan", type=rollout.plan_id, help="20-character queue ID", **({"nargs": "?"} if name == "status" else {}))
        if name == "status":
            sub.add_argument("--attention", action="store_true", help="Only outstanding renewals")
        else:
            sub.add_argument("id", type=agent_id, help="One agent from the saved plan")
        if name in ("resume", "confirm"):
            sub.add_argument("--idle", action="store_true", help="I checked this agent has finished its turns and may stop or restart")
        if name == "confirm":
            sub.add_argument("--verified", action="store_true", required=True,
                             help="I checked that setup has ended and provider access works")
            sub.add_argument("--restart", action="store_true", help="Restart only a previously running agent stopped by this plan")
            choice = sub.add_mutually_exclusive_group(required=True)
            choice.add_argument("--next", metavar="YYYY-MM-DD", help="Future UTC reminder date or timestamp")
            choice.add_argument("--clear", action="store_true", help="Remove the old reminder")


def _require(condition, message=REASONS["changed"]):
    if not condition:
        raise Error("renew_changed", message)


def _stamp(path):
    # Even a second explicit stop writes a new operator definition. It must
    # withdraw the plan's permission to restore the original running state.
    info = path.lstat()
    return fingerprint([info.st_dev, info.st_ino, info.st_ctime_ns])


def _pin(scope, doc, token, invocation, path, account=None):
    return {"scope": scope, "account": account, "identity": doc["identity"], "harness": doc.get("harness", "goose"),
            "fingerprint": token, "marker": _stamp(path),
            "desired": doc["desired"], "invocation": invocation}


class _Dedicated(Target):
    require = staticmethod(_require)

    @staticmethod
    def validate(pin):
        _require(valid_pin(pin, set()) and not pin["protected"])
        return pin

    def __init__(self, store, ident, interactive):
        bindings = Bindings(store)
        doc = account_lifecycle.load(bindings, ident)
        if "iron" in doc or "iron_pending" in doc:
            raise Error("iron_required", REASONS["iron_required"])
        super().__init__(store, ident, interactive=interactive)
        manager = self.manager
        warnings = set()
        for peer in fleet.inventory(store, "system", warnings) - {ident}:
            if (account_lifecycle.load(bindings, peer)["phase"] != "deleted"
                    and bindings.load(peer).uid == manager.binding.uid):
                raise Error("shared_uid", REASONS["shared_uid"])
        _require(not warnings)
        files = [file_stamp(manager.commands, manager.supervisor.payload / name, mode)
                 for name, mode in PAYLOAD_MODES.items()]
        self.pin["fingerprint"] = fingerprint([manager.binding.document(), self.policy, self.record, self.pin["credential"], files])
        self.current = _pin("system", self.doc, self.pin["fingerprint"], self.observe()["invocation"],
                            account_lifecycle.manifest_path(bindings, ident), manager.binding.account)

    def stop(self):
        self.manager.stop(self.doc)

    def start(self):
        self.manager.start(self.doc)

    def setup(self):
        self.manager.execute(SimpleNamespace(operation="inference", id=self.doc["id"]), self.doc)


class _Local:
    def __init__(self, store, ident, unit_dir):
        from . import cli
        self.store = store
        self.doc = doc = store.load(ident)
        config.require_current(doc["config"])
        config.require_goose(doc["config"])
        _require("hold" not in doc and not recovery_record.pending(store, ident))
        self.supervisor = supervisor = Systemd(store, unit_dir)
        private_dir(supervisor.unit_dir, allow_readable=True, create=False)
        unit = read_private(supervisor.unit_dir / supervisor.name(ident))
        _require(unit == supervisor.content(ident))
        state = supervisor.inspect(ident)
        token = account_lifecycle.invocation(state)
        if doc["desired"] == "running":
            _require(state["ActiveState"] == "active" and state["SubState"] == "running" and token
                     and state["UnitFileState"] == "enabled" and int(state["MainPID"]) > 1
                     and cli.is_ready(store, doc, state))
        else:
            _require(state["ActiveState"] in ("inactive", "failed") and state["MainPID"] == "0"
                     and state["UnitFileState"] == "disabled" and cgroup_empty(state["ControlGroup"]))
            token = None
        static = [str(supervisor.unit_dir), unit.decode(), {k: v for k, v in doc.items() if k != "desired"}]
        self.current = _pin("user", doc, fingerprint(static), token, store.directory(ident) / "definition.json")

    def configuration(self):
        key = read_private(self.store.directory(self.doc["id"]) / "identity.key", 64)
        _require(identity.public(key.decode("ascii")) == self.doc["identity"])
        return fingerprint([self.current["fingerprint"], read_private(self.doc["config"]["prompt_file"], 65536).decode()])

    def stop(self):
        from .cli import stop
        stop(self.store, self.supervisor, self.doc)

    def start(self):
        from .cli import start
        start(self.store, self.supervisor, self.doc)

    def setup(self):
        from .cli import configure_harness, require_stopped
        require_stopped(self.supervisor, self.doc)
        configure_harness(self.store, self.doc)


def _target(store, args, ident, *, interactive=False):
    folder = store.root / "accounts"
    if os.path.lexists(folder):
        bindings = Bindings(store)
        if os.path.lexists(bindings.path(ident)):
            _require(not os.path.lexists(store.directory(ident)))
            return _Dedicated(store, ident, interactive)
        _require(not os.path.lexists(account_lifecycle.manifest_path(bindings, ident)))
    return _Local(store, ident, args.unit_dir)


def _observe(store, args, ident):
    try:
        return _target(store, args, ident).current, None
    except fleet.UNREADABLE as error:
        code = error.code if isinstance(error, Error) else None
        return None, code if code in REASONS else "unavailable"


def _iso(when):
    return when.isoformat().replace("+00:00", "Z") if when else None


def _validate(journal):
    require = rollout.require
    plan = journal.plan
    require(set(plan["inputs"]) == {"through"} and set(plan["before"]) == set(journal.order)
            and len(journal.order) <= 128)
    through = date.fromisoformat(plan["inputs"]["through"])
    for ident in journal.order:
        before = plan["before"][ident]
        require(set(before) == {"deadline", "target", "reason"} and fleet.parse_deadline(before["deadline"]).date() <= through)
        target = before["target"]
        if target is None:
            require(before["reason"] in REASONS and journal.entries[ident]["step"] == "untouched")
            continue
        require(before["reason"] is None and set(target) == {"scope", "identity", "harness", "fingerprint", "marker",
                                                            "desired", "invocation", "account"}
                and (target["scope"] == "user" and target["account"] is None and target["harness"] == "goose"
                     or target["scope"] == "system" and re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", target["account"]))
                and target["harness"] in config.HARNESS_NAMES
                and all(digest(target[k], 64) for k in ("identity", "fingerprint", "marker"))
                and (target["desired"] == "running" and account_lifecycle.invocation({"InvocationID": target["invocation"]})
                     or target["desired"] == "stopped" and target["invocation"] is None))


class _Queue(rollout.Rollout):
    """Sign-in is a human decision at each step. There is no credential rollback."""

    def _check_steps(self):
        require = rollout.require
        active = 0
        for ident, entry in self.entries.items():
            require(set(entry) == {"step", "result", "failure"} and entry["failure"] in (None, "setup_failed"))
            step, result = entry["step"], entry["result"]
            require(step in (*ACTIVE, "untouched", "deferred", "done"))
            active += step in ACTIVE
            if result is None:
                require(step in ("untouched", "deferred") and entry["failure"] is None)
                continue
            require(step != "untouched" and set(result) == {"configuration", "restart_marker", "setup", "next", "restart"}
                    and digest(result["configuration"], 64) and type(result["restart"]) is bool
                    and (result["restart_marker"] is None or digest(result["restart_marker"], 64)
                         and self.plan["before"][ident]["target"]["desired"] == "running")
                    and (not result["restart"] or result["restart_marker"] is not None)
                    and result["setup"] in ("not_started", "unknown", "exited"))
            if step == "deferred":
                require(result["next"] is None or fleet.parse_deadline(result["next"]))
            elif step in ("starting", "recording", "done"):
                require(result["setup"] != "not_started" and (step != "starting" or result["restart"])
                        and (result["next"] is None or fleet.parse_deadline(result["next"])))
            else:
                require(result["next"] is None and not result["restart"])
                require(result["setup"] == {"stopping": "not_started", "signing_in": "unknown", "exited": "exited"}[step])
        require(active <= 1)

    def mark(self, ident, step, **fields):
        self.entries[ident].update(step=step, **fields)
        self._check_steps()
        self.save()


def _attempt(store, ident):
    return rollout.directory(store, KIND) / (agent_id(ident) + ".attempt")


def busy(store, ident):
    """No sign-in or worker switch over a pending or unverifiable attempt."""
    path = _attempt(store, ident)
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        private_dir(path.parent, create=False)
        code = read_private(path, 20).decode("ascii")
        previous = _Queue.load(store, code, KIND, _validate)
        return previous.entries[ident]["step"] in ACTIVE
    except fleet.UNREADABLE:
        return True


def _preview(store, args):
    through = fleet.horizon(args.through, time.time())
    saved = fleet.saved_reminders(store)
    due = [ident for ident in sorted(saved, key=lambda i: (saved[i], i)) if saved[ident].date() <= through]
    if set(args.ids) - set(due) or len(set(args.ids)) != len(args.ids):
        raise Error("usage", "Choose each ID once with a reminder in this window. Check fleet or extend --through.")
    order = [i for i in due if not args.ids or i in args.ids]
    if len(order) > 128:
        raise Error("usage", "Select up to 128 agents by ID or choose a shorter window with --through.")
    before = {}
    for ident in order:
        current, reason = (None, "active_attempt") if busy(store, ident) else _observe(store, args, ident)
        before[ident] = {"deadline": _iso(saved[ident]), "target": current, "reason": reason}
    if args.renew_step == "plan" and order:
        plan = rollout.freeze(store, KIND, {"through": through.isoformat()}, before, order)
        return _report(store, args, _Queue.create(store, plan))
    return {"action": KIND, "step": "preview", "through": through.isoformat(), "plan": None,
            "agents": [_row(i, before[i], before[i]["target"], before[i]["reason"]) for i in order]}


def _same(original, current):
    return all(original[k] == current[k] for k in ("scope", "identity", "harness", "fingerprint"))


def _checked(store, args, before, result, *, recording=False):
    """Recheck authorization and the entire selected target after sudo or a wizard."""
    ident = args.id
    expected = [before["deadline"]]
    if recording:
        expected.append(result["next"])
    _require(_iso(fleet.saved_reminders(store).get(ident)) in expected, REASONS["reminder_changed"])
    target = _target(store, args, ident, interactive=not args.json)
    _require(_same(before["target"], target.current))
    if result is None:
        _require(target.current == before["target"])
    key = target.configuration()
    _require(result is None or result["configuration"] == key)
    # Use non-interactive sudo for the following effects. A second prompt
    # could otherwise invalidate the service and reminder checks just made.
    live = _target(store, args, ident)
    _require(live.current == target.current)
    saved = fleet.saved_reminders(store)
    _require(_iso(saved.get(ident)) in expected, REASONS["reminder_changed"])
    return live, key, saved


def _sign_in(store, args, queue, before, entry):
    ident = args.id
    if args.json or not dependencies.interactive():
        raise Error("interactive_required", "Open a private terminal for native setup. Do not use --json or redirects.")
    if before["target"]["desired"] == "running" and not args.idle:
        raise Error("renew_idle", f"Check {ident} has finished active turns before repeating with --idle. Otherwise leave it queued.")
    target, key, _ = _checked(store, args, before, entry["result"])
    result = entry["result"] or {"configuration": key, "restart_marker": None, "setup": "not_started",
                                 "next": None, "restart": False}
    if entry["step"] == "untouched" or target.current["desired"] == "running":
        _require(target.current == before["target"])
    if entry["step"] == "untouched":
        # Under the lifecycle lock, publish the pointer before recording the
        # first intent. Losing just this write cannot imply a native launch.
        atomic(_attempt(store, ident), queue.id.encode())
    if target.current["desired"] == "running":
        queue.mark(ident, "stopping", result=result)
        target.stop()
        target, _, _ = _checked(store, args, before, result)
        result["restart_marker"] = target.current["marker"]
    _require(target.current["desired"] == "stopped")
    # If the previous stop lost its acknowledgment, never assume it was
    # ours. A later confirmation may edit the reminder but cannot restart.
    result["setup"] = "unknown"
    queue.mark(ident, "signing_in", result=result)
    terminal.notice(f"{ident} is stopped. Complete private {config.HARNESS_NAMES[target.current['harness']]} setup. "
                    "The reminder stays until you confirm access.", kind="heading")
    if target.current["harness"] == "pi":
        terminal.notice("Use /login, /model and /quit in Pi.", kind="section")
    try:
        target.setup()
    except (Error, OSError, KeyboardInterrupt):
        queue.mark(ident, "signing_in", failure="setup_failed")
        raise Error("renew_setup", f"Setup did not finish cleanly for {ident}. Settings may have changed. "
                    f"Check the native session before anything else. Run buzz-server maintain renew status {queue.id}.") from None
    result["setup"] = "exited"
    queue.mark(ident, "exited")


def _confirm(store, args, queue, before, entry):
    ident, step, result = args.id, entry["step"], entry["result"]
    if args.renew_step == "confirm":
        _require(step in ("signing_in", "exited", "starting"), "Run native setup first. Check the queue before confirming.")
        next_date = None if args.clear else fleet.reminder_time(args.next)
        if next_date and (next_date.timestamp() <= time.time() or _iso(next_date) == before["deadline"]):
            raise Error("usage", "Choose a new reminder in the future or use --clear.")
        if args.restart and (not args.idle or step != "exited" or not result["restart_marker"]):
            raise Error("renew_restart", "Use --restart --idle only after this plan stopped a running agent and setup exited. "
                        "Omit both flags to update only the reminder.")
        result.update(next=_iso(next_date), restart=args.restart)
        if args.restart:
            target, _, _ = _checked(store, args, before, result)
            _require(target.current["desired"] == "stopped" and target.current["marker"] == result["restart_marker"],
                     "The stop changed. Omit --restart to preserve it and update just the reminder.")
            queue.mark(ident, "starting")
            target.start()

    # A lost start acknowledgment is observation-only. Never issue another
    # start. A later explicit stop permits fresh reminder-only confirmation.
    target, _, saved = _checked(store, args, before, result, recording=step == "recording")
    # Once the service was checked and recorded, respect a later verified stop.
    if step != "recording":
        if result["restart"]:
            _require(target.current["desired"] == "running" and target.current["invocation"] != before["target"]["invocation"],
                     f"Start unverified. Check buzz-server status {ident}. To keep a stop, confirm again without --restart.")
        else:
            _require(target.current["desired"] == "stopped", "Check the service before confirming the stopped agent.")
    queue.mark(ident, "recording")
    if _iso(saved.get(ident)) != result["next"]:
        fleet.save_reminder(store, saved, ident, fleet.parse_deadline(result["next"]) if result["next"] else None)
    queue.mark(ident, "done")


def _run(store, args, queue):
    ident = args.id
    if ident not in queue.entries:
        raise Error("not_found", "Choose an agent from this renewal queue.")
    before = queue.plan["before"][ident]
    entry = queue.entries[ident]
    step = entry["step"]
    if before["reason"]:
        raise Error("renew_deferred", REASONS[before["reason"]])
    if step in ("done", "deferred"):
        raise Error("renew_closed", "This item is closed. Use status to review it.")
    for other, item in queue.entries.items():
        if other != ident and item["step"] in ACTIVE:
            raise Error("renew_active", f"Finish or defer {other} before working on another sign-in. "
                        f"Run buzz-server maintain renew status {queue.id}.")
    if args.renew_step == "defer":
        queue.mark(ident, "deferred")
        return
    if step == "untouched":
        if busy(store, ident):
            raise Error("renew_active", REASONS["active_attempt"])
    else:
        _require(read_private(_attempt(store, ident), 20) == queue.id.encode())
    if args.renew_step == "confirm" or step in ("starting", "recording"):
        _confirm(store, args, queue, before, entry)
    elif step in ("untouched", "stopping"):
        _sign_in(store, args, queue, before, entry)
    else:
        raise Error("renew_check", "Setup may have changed access. Check the session and verify sign-in independently. "
                    f"Use confirm or defer. Run buzz-server maintain renew status {queue.id}.")


def _row(ident, before, current, reason, entry=None):
    target = before["target"] or {}
    result = entry and entry["result"] or {}
    step = entry["step"] if entry else "untouched"
    if before["reason"]:
        step = "deferred"
    elif current and (not _same(target, current) or step == "untouched" and current != target):
        reason = "changed"
    return {"id": ident, "deadline": before["deadline"], "scope": target.get("scope"), "harness": target.get("harness"),
            "identity": target.get("identity"), "account": target.get("account"),
            "prior": target.get("desired"), "service": current and current["desired"],
            "step": step, "reason": reason, "setup": result.get("setup", "not_started"),
            "failure": entry and entry["failure"], "next": result.get("next"),
            "restart_available": bool(step == "exited" and not reason and current and current["desired"] == "stopped"
                                      and current["marker"] == result["restart_marker"]),
            "access": "operator_confirmed" if step in ("starting", "recording", "done") else "unknown"}


def _outstanding(before, entry, saved, warnings, ident):
    if entry["step"] in ACTIVE:
        return True
    return entry["step"] != "done" and (bool(warnings) or _iso(saved.get(ident)) == before["deadline"])


def _report(store, args, queue):
    warnings = set()
    saved = fleet.deadlines(store, None, warnings)
    rows = []
    for ident in queue.order:
        before = queue.plan["before"][ident]
        entry = queue.entries[ident]
        if getattr(args, "attention", False) and not _outstanding(before, entry, saved, warnings, ident):
            continue
        current, reason = _observe(store, args, ident) if before["target"] else (None, before["reason"])
        if entry["step"] == "untouched" and busy(store, ident):
            reason = "active_attempt"
        if entry["step"] != "done":
            if warnings:
                reason = "unknown_reminders"
            elif (_iso(saved.get(ident)) != before["deadline"]
                  and not (entry["step"] == "recording" and _iso(saved.get(ident)) == entry["result"]["next"])):
                reason = "reminder_changed"
        rows.append(_row(ident, before, current, reason, entry))
    return {"action": KIND, "step": args.renew_step, "plan": queue.id, "through": queue.plan["inputs"]["through"],
            "agents": rows, "total": len(queue.order), "done": sum(e["step"] == "done" for e in queue.entries.values())}


def _list(store, args):
    root = rollout.directory(store, KIND)
    warnings = set()
    saved = fleet.deadlines(store, None, warnings)
    plans = []
    if os.path.lexists(root):
        for path in private_dir(root, create=False).iterdir():
            if not digest(path.name, 20):
                continue
            try:
                queue = _Queue.load(store, path.name, KIND, _validate)
                pending = [i for i in queue.order if _outstanding(queue.plan["before"][i], queue.entries[i], saved, warnings, i)]
                if pending or not args.attention:
                    plans.append({"plan": queue.id, "created": queue.plan["created"], "pending": pending})
            except Error:
                plans.append({"plan": path.name, "created": 0, "pending": None})
    return {"action": KIND, "step": "list", "plans": sorted(plans, key=lambda p: p["created"], reverse=True)}


def execute(args):
    try:
        store = Store(args.state_dir, create=False)
    except FileNotFoundError:
        raise Error("not_found", "Check your operator login and state directory with buzz-server fleet.") from None
    if args.renew_step == "status":
        if not args.plan:
            return _list(store, args)
        return _report(store, args, _Queue.load(store, args.plan, KIND, _validate))
    if args.renew_step == "preview":
        return _preview(store, args)
    with store.lock():
        if args.renew_step == "plan":
            return _preview(store, args)
        queue = _Queue.load(store, args.plan, KIND, _validate)
        _run(store, args, queue)
        return _report(store, args, queue)


def render(data):
    if data["step"] == "list":
        lines = ["Sign-in queues · newest first"]
        for item in data["plans"]:
            state = "unreadable" if item["pending"] is None else f"{len(item['pending'])} outstanding"
            when = fleet.stamp(item["created"]) if item["created"] else ""
            lines.append(f"  {item['plan']}   {state}   {when}")
        lines.append("Open a saved queue with\n  buzz-server maintain renew status PLAN\n"
                     "Or start with\n  buzz-server maintain renew preview")
        return "\n".join(lines)
    plan = data["plan"]
    report = terminal.Report(f"Sign-ins through {data['through']} UTC")
    if plan:
        report.field("Queue", f"{plan} · {data['done']}/{data['total']} complete")
    if not data["agents"]:
        report.line("Nothing to show for this selection.")
        return report
    for row in data["agents"]:
        status = {"untouched": "queued", "signing_in": "setup outcome unknown", "exited": "setup exited",
                  "recording": "saving reminder", "done": "confirmed"}.get(row["step"], row["step"])
        service = row["service"] or "unknown"
        if row["prior"] and row["prior"] != service:
            service = f"{row['prior']} → {service}"
        report.line("")
        report.field("Agent", row["id"], literal=True)
        report.line(status, "warning" if row["step"] == "signing_in" else "ready" if row["step"] == "done" else "heading")
        report.field("Service", f"{service} · {row['harness'] or 'unknown'}")
        report.field("Reminder", row["deadline"] or "unknown")
        if row["identity"]:
            report.field("Account", row["account"] or "operator login", literal=True)
            report.field("Buzz identity", row["identity"], literal=True)
        if row["reason"]:
            report.line(REASONS[row["reason"]], "warning")
        if row["step"] == "done":
            report.field("Next reminder", row["next"] or "cleared")
    report.line("")
    report.line("Reminders are operator supplied. No provider check or Buzz reply is implied.")
    if not plan:
        selection = " ".join(row["id"] for row in data["agents"])
        report.line("To save this selection without stopping services, run\n"
                    f"  buzz-server maintain renew plan {selection} --through {data['through']}")
        return report
    pending = next((row for row in data["agents"] if row["step"] in ACTIVE), None)
    row = pending or next((r for r in data["agents"] if r["step"] == "untouched" and not r["reason"]), None)
    if row and not row["reason"]:
        suffix = f"{plan} {row['id']}"
        if row["step"] in ("signing_in", "exited"):
            report.line("Verify the native session has ended and access works. Use --clear instead of --next to remove a reminder.\n"
                        f"  buzz-server maintain renew confirm {suffix} --verified --next YYYY-MM-DD")
            if row["restart_available"]:
                report.line("Add --restart --idle to restore the previous running state after checking for active turns.")
            if row["step"] == "signing_in":
                report.line("If uncertain, leave the agent stopped and the reminder in place.\n"
                            f"  buzz-server maintain renew defer {suffix}")
        else:
            idle = row["prior"] == "running" and row["step"] in ("untouched", "stopping")
            if idle:
                report.line("Only after checking this agent has finished active turns and may stop, run", "warning")
            report.line(f"  buzz-server maintain renew resume {suffix}" + (" --idle" if idle else ""))
    return report
