"""Coordinate dedicated worker changes. Only the adapter may switch a service."""
import sys
import time

from . import fleet, maintenance_plan as plan, maintenance_renew, maintenance_worker as worker, rollout
from .account_deployment import digest
from .errors import Error
from .rollout import Rollout, require
from .storage import Store, private_dir
from .terminal import notice


def _needs_check(journal, ident, observed):
    before = journal.plan["before"][ident]
    return bool(observed["invocation"] and observed["invocation"] != before["invocation"]
                and (ident == journal.pilot or before["protected"]))


def _validate(journal):
    plan.validate(journal)
    for ident in journal.order:
        entry = journal.entries[ident]
        result = entry["result"]
        if result is None:
            continue
        require(isinstance(result, dict) and set(result) == {"observed", "reply", "checked"})
        observed = worker.validate(result["observed"])
        test = worker.reverted if entry["step"] == "reverted" else worker.selected
        require(test(journal.plan["before"][ident], observed, journal.plan["inputs"]["candidate"], journal.id))
        if result["reply"] in ("confirmed", "failed"):
            require(observed["invocation"] and type(result["checked"]) is int and result["checked"] > 0)
        else:
            require(result["checked"] is None and result["reply"] ==
                    ("pending" if _needs_check(journal, ident, observed) else "unknown"))


def _receipt(journal, ident, current):
    return {"observed": current, "reply": "pending" if _needs_check(journal, ident, current) else "unknown",
            "checked": None}


def _outstanding(journal, ident):
    entry = journal.entries[ident]
    if entry["step"] == "untouched":
        return not journal.reversing
    if journal.reversing and entry["step"] != "reverted":
        return True
    return not entry["result"] or entry["result"]["reply"] in ("pending", "failed")


class Upgrade:
    def __init__(self, store, journal, args):
        self.store, self.journal, self.args = store, journal, args
        self.before = journal.plan["before"]
        self.candidate = journal.plan["inputs"]["candidate"]
        self.idle = set(getattr(args, "idle", []))
        if (len(self.idle) != len(getattr(args, "idle", []))
                or not self.idle <= {i for i, b in self.before.items() if b["desired"] == "running"}
                or args.action == "pilot" and self.idle - {journal.pilot}):
            raise Error("usage", "Use --idle once per running member of this step. Check the plan ID and agent names.")

    def _call(self, effect, ident, **options):
        return effect(self.store, self.before[ident], self.candidate, self.journal.id,
                      interactive=not self.args.json, **options)

    def _available(self, ident):
        if maintenance_renew.busy(self.store, ident):
            raise Error("maintenance_busy", f"{ident} has unfinished sign-in work. Check buzz-server maintain renew status.")

    def _frozen(self, ident):
        return {"frozen": self.before[ident]} if self.journal.reversing else {}

    def _isolated(self, ident, rows, warnings):
        row = rows.get(ident)
        if (not row or row["scope"] != "system" or row["uid"] != self.before[ident]["uid"]
                or row["shared_uid"] is not False or row["error"] == "ambiguous_id"
                or "system_inventory" in warnings):
            raise Error("maintenance_deferred", f"Check the account and UID isolation for {ident} in buzz-server fleet.")

    def _health(self, ident, rows, warnings):
        reason = plan.issue(rows.get(ident), warnings)
        if reason:
            raise Error("maintenance_deferred", f"Check buzz-server fleet {ident} before continuing ({reason}).")

    def _baseline(self, ident, current):
        if (current == self.before[ident] and current["protected"] and current["invocation"]
                and not worker.iron_verified(self.store, ident, current["invocation"])):
            raise Error("maintenance_deferred", f"Recheck Iron traffic for {ident} before continuing.")

    def _recheck(self):
        plan.recheck(self.journal)
        rows, warnings = plan.scan(self.store, self.args)
        for ident, entry in self.journal.entries.items():
            self._available(ident)
            self._isolated(ident, rows, warnings)
            if entry["step"] == "applying":
                # The adapter must reconcile a pending unit before normal
                # inspection can succeed. A new UID collision still vetoes it.
                row = rows.get(ident)
                if row and row["shared_uid"] is False and not warnings and row["error"] == "deployment_incomplete":
                    continue
            self._health(ident, rows, warnings)
            if entry["step"] != "applying":
                expected = entry["result"]["observed"] if entry["result"] else self.before[ident]
                if worker.snapshot(self.store, ident) != expected:
                    raise Error("maintenance_changed", f"{ident} changed. Inspect the selection and service before continuing.")
                self._baseline(ident, expected)

    def _gate(self, pilot, inventory=None):
        rows, warnings = inventory or plan.scan(self.store, self.args)
        for ident, entry in self.journal.entries.items():
            result = entry["result"]
            if not result:
                continue
            observed = result["observed"]
            if result["reply"] in ("failed", "pending"):
                raise Error("pilot_unverified", f"Rollout paused at {ident}. Check buzz-server maintain status {self.journal.id}.")
            if ident == pilot or observed["protected"] and observed["invocation"]:
                self._health(ident, rows, warnings)
                if (result["reply"] != "confirmed" or worker.snapshot(self.store, ident) != observed
                        or observed["protected"] and not worker.iron_verified(self.store, ident, observed["invocation"])):
                    raise Error("pilot_unverified", f"Recheck {ident} and its live invocation before continuing.")

    def _ready(self, ident):
        for entry in self.journal.entries.values():
            if entry["step"] == ("reverted" if self.journal.reversing else "installed"):
                if entry["result"]["reply"] == "pending":
                    return False
        return self.before[ident]["desired"] == "stopped" or ident in self.idle

    def _switch(self, ident, *, restore=False):
        def authorize():
            self._available(ident)
            rows, warnings = inventory = plan.scan(self.store, self.args)
            self._isolated(ident, rows, warnings)
            if not restore:
                plan.recheck(self.journal)
                if rows[ident]["error"] != "deployment_incomplete":
                    self._health(ident, rows, warnings)
                    self._baseline(ident, worker.snapshot(self.store, ident))
                if ident != self.journal.pilot:
                    self._gate(self.journal.pilot, inventory)

        authorize()
        if not self.args.json and sys.stderr.isatty():
            message = "Checking the prior bundle and restoring offline" if restore else "Verifying and switching worker"
            notice(f"{ident} · {message} · plan {self.journal.id}")
        operation = worker.rollback if restore else worker.apply
        current = self._call(operation, ident, authorize=authorize)
        return _receipt(self.journal, ident, current)

    def _verify(self):
        args, journal = self.args, self.journal
        entry = journal.entries.get(args.id)
        if not entry or entry["step"] != ("reverted" if journal.reversing else "installed"):
            raise Error("maintenance_check", "Choose a running agent switched in this direction by the plan.")
        result = entry["result"]
        current = result["observed"]
        token = args.confirm or args.failed
        if not token or current["invocation"] != token or result["reply"] == "failed" and not journal.reversing:
            raise Error("maintenance_check", "Check the running invocation in status. A failed upgrade needs rollback.")
        # Invalidate an earlier pass *before* doing any checks. A disconnect
        # or failed verification must not leave an old gate open.
        if args.failed:
            result.update(reply="failed", checked=int(time.time()))
            journal.save()
            return
        if _needs_check(journal, args.id, current):
            result.update(reply="pending", checked=None)
            journal.save()
        if not journal.reversing:
            plan.recheck(journal)
        self._health(args.id, *plan.scan(self.store, self.args))
        if (self._call(worker.verify, args.id, restored=journal.reversing) != current
                or current["protected"] and not worker.iron_verified(self.store, args.id, token, **self._frozen(args.id))):
            raise Error("maintenance_check", "Check the exact service invocation and required Iron traffic before confirming.")
        result.update(reply="confirmed", checked=int(time.time()))
        journal.save()

    def run(self):
        action, journal = self.args.action, self.journal
        if action == "revoke":
            plan.revoke(journal)
        elif action == "verify":
            self._verify()
        elif action == "rollback" or action == "resume" and journal.reversing:
            self._reconcile_restored()
            journal.rollback(lambda ident: self._switch(ident, restore=True), ready=self._restore_ready)
        elif action in ("pilot", "apply", "resume"):
            pilot = journal.entries[journal.pilot]
            only = action == "pilot" or action == "resume" and pilot["step"] != "installed"
            if not only and not journal.reversing and pilot["step"] == "installed":
                plan.recheck(journal)
                self._gate(journal.pilot)
                if self._call(worker.verify, journal.pilot) != pilot["result"]["observed"]:
                    raise Error("pilot_unverified", "The pilot changed. Check the installed worker and service.")
            journal.advance(pilot_only=only, recheck=self._recheck, gate=self._gate,
                            install=self._switch, ready=self._ready)
        return self.report()

    def _reconcile_restored(self):
        for ident, entry in self.journal.entries.items():
            if entry["step"] != "reverted":
                continue
            observed = entry["result"]["observed"]
            if worker.snapshot(self.store, ident, **self._frozen(ident)) != observed:
                current = self._call(worker.verify, ident, restored=True)
                if not worker.reverted(self.before[ident], current, self.candidate, self.journal.id):
                    raise Error("maintenance_changed", f"Check the restored selection for {ident}.")
                entry["result"] = _receipt(self.journal, ident, current)
                self.journal.save()

    def _restore_ready(self, ident):
        for other, entry in self.journal.entries.items():
            if entry["step"] == "reverted":
                result = entry["result"]
                expected = result["observed"]
                if (result["reply"] in ("pending", "failed")
                        or worker.snapshot(self.store, other, **self._frozen(other)) != expected
                        or expected["protected"] and expected["invocation"]
                        and not worker.iron_verified(self.store, other, expected["invocation"], **self._frozen(other))):
                    return False
        return self.before[ident]["desired"] == "stopped" or ident in self.idle

    def _row(self, ident):
        journal = self.journal
        entry, before = journal.entries[ident], self.before[ident]
        result = entry["result"]
        expected = result["observed"] if result else before
        row = {"id": ident, "identity": before["identity"], "account": before["account"],
               "prior": before["desired"], "prior_version": before["worker"]["version"], "step": entry["step"],
               "selected_version": None, "reason": None,
               "failure": entry["failure"], "service": "unknown", "installation": "unknown",
               "reply": result["reply"] if result else "unknown", "checked": result and result["checked"],
               "invocation": None, "iron": "unknown" if before["protected"] else None,
               "attention": _outstanding(journal, ident)}
        try:
            current = worker.snapshot(self.store, ident, **self._frozen(ident))
        except fleet.UNREADABLE:
            row.update(attention=True, reply="unknown", checked=None)
            try:
                pin, state = worker.selection(self.store, ident, journal.id, **self._frozen(ident))
                row.update(service=state, selected_version=pin["worker"]["version"])
                if pin["worker"].get("maintenance", {}).get("plan") == journal.id:
                    row["installation"] = "selected"
            except fleet.UNREADABLE:
                pass
            return row
        row.update(service=current["desired"], invocation=current["invocation"], selected_version=current["worker"]["version"])
        if current != expected:
            row.update(installation="changed", attention=True, reply="unknown", checked=None)
            if entry["step"] == "applying" and worker.selected(before, current, self.candidate, journal.id):
                row["installation"] = "selected"
            return row
        row["installation"] = {"installed": "verified", "reverted": "restored"}.get(entry["step"], "prior")
        if current["protected"] and current["invocation"]:
            if worker.iron_verified(self.store, ident, current["invocation"], **self._frozen(ident)):
                row["iron"] = "confirmed"
            else:
                row.update(iron="pending", attention=True)
        return row

    def report(self, inventory=None):
        journal = self.journal
        rows = [self._row(i) for i in journal.order]
        approved = plan.approved(journal)
        live, warnings = inventory or plan.scan(self.store, self.args)
        for row in rows:
            ident = row["id"]
            if row["step"] == "untouched" and (not approved or journal.reversing):
                row["attention"] = False
                continue
            if not journal.reversing or row["step"] == "reverted":
                reason = plan.issue(live.get(ident), warnings)
                if reason and not (row["step"] == "applying" and reason == "deployment_incomplete"):
                    row.update(reason=reason, attention=True)
            if maintenance_renew.busy(self.store, ident):
                row.update(reason="sign_in_pending", attention=True)
        state, hints = _next(journal, rows, approved)
        return {"action": self.args.action, "plan": journal.id, "pilot": journal.pilot, "state": state,
                "approval": "recorded" if approved else "withdrawn", "candidate": self.candidate["sha256"],
                "version": self.candidate["version"],
                "total": len(rows), "outstanding": sum(r["attention"] for r in rows),
                "agents": [r for r in rows if r["attention"] or not getattr(self.args, "attention", False)],
                "next": hints}


def _next(journal, rows, approved):
    reverse = journal.reversing
    pending = [r for r in (reversed(rows) if reverse else rows) if r["attention"]]
    if not pending:
        if not approved and all(r["step"] == "untouched" for r in rows):
            return "cancelled", ["Approval withdrawn. No agent was changed."]
        return ("restored" if reverse else "complete"), ["No outstanding changes in this plan."]
    row = pending[0]
    ident, token = row["id"], row["invocation"]
    undo = f"  buzz-server maintain rollback {journal.id}"
    restored_check = []
    if reverse and row["step"] == "reverted" and (row["reply"] in ("pending", "failed") or row["iron"] == "pending"):
        restored_check.append(f"Rollback paused at {ident}. Other idle confirmations do not carry over.")
        if row["iron"] == "pending" or row["iron"] and row["reply"] == "failed":
            restored_check += ["If the gateway is unavailable, keep egress restricted. Never confirm unverified traffic.",
                               "See docs/maintenance.md for restoring with protected services deliberately stopped."]
    if not reverse and (not approved or any(e["result"] and e["result"]["reply"] == "failed"
                                            for e in journal.entries.values())):
        return "blocked", ["Forward changes are blocked. Review attempted agents before restoring.", undo]
    if row["reason"]:
        if row["reason"] == "sign_in_pending":
            return "deferred", [f"Finish or defer sign-in for {ident}. Run buzz-server maintain renew status."]
        return "deferred", [*restored_check, f"Check buzz-server fleet {ident} before continuing.",
                            "To restore attempted changes after checking the cause, run", undo]
    if row["step"] == "untouched" and row["iron"] == "pending":
        return "deferred", ["Check this worker's traffic in the Iron audit before upgrading.",
                            f"  buzz-server iron verify {ident} --confirm {token}"]
    if row["step"] == ("reverted" if reverse else "installed") and row["installation"] in ("restored", "verified"):
        hints = [*restored_check, f"Check a fresh threaded reply from {ident} under public key", "  " + row["identity"]]
        if row["iron"] == "pending":
            hints += ["First confirm traffic for this invocation in the required Iron audit.",
                      f"  buzz-server iron verify {ident} --confirm {token}"]
        check = f"  buzz-server maintain verify {journal.id} {ident}"
        hints += ["Only after a successful reply check, run", f"{check} --confirm {token}",
                  "If the check fails, record it and stop.", f"{check} --failed {token}"]
        return "check", hints
    if (row["step"] not in ("applying", "reverting") and row["installation"] in ("unknown", "changed")
            and not (reverse and row["step"] == "installed")):
        return "changed", [f"Check buzz-server status {ident} before continuing.", undo]
    action = "rollback" if reverse else "pilot" if ident == journal.pilot and row["step"] == "untouched" else "resume"
    hints = []
    suffix = ""
    if row["prior"] == "running":
        hints.append(f"Paused before {ident}. Check active turns. Only when a restart is safe, run")
        suffix = f" --idle {ident}"
    else:
        hints.append(f"{ident} will stay stopped. Continue in plan order with")
    hints.append(f"  buzz-server maintain {action} {journal.id}{suffix}")
    return "rolling_back" if reverse else "paused", hints


def _list(store, args):
    try:
        folder = private_dir(rollout.directory(store, plan.KIND), create=False)
    except FileNotFoundError:
        return {"action": "list", "plans": []}
    plans = []
    inventory = plan.scan(store, args)
    for path in folder.iterdir():
        if not digest(path.name, 20):
            continue
        try:
            journal = Rollout.load(store, path.name, plan.KIND, _validate)
            pending = Upgrade(store, journal, args).report(inventory)["outstanding"]
            if args.attention and not pending:
                continue
            state = ("rollback" if journal.reversing else "open") if pending else "closed"
            plans.append({"plan": journal.id, "pilot": journal.pilot, "created": journal.plan["created"], "state": state})
        except Error:
            plans.append({"plan": path.name, "pilot": None, "created": 0, "state": "unreadable"})
    return {"action": "list", "plans": sorted(plans, key=lambda p: p["created"], reverse=True)}


def execute(args):
    try:
        store = Store(args.state_dir, create=False)
    except FileNotFoundError:
        if args.action == "status" and not args.plan:
            return {"action": "list", "plans": []}
        raise Error("not_found", "Check your operator state directory with buzz-server fleet.") from None
    if args.action == "preview":
        return plan.preview(store, args)
    if args.action == "status":
        if not args.plan:
            return _list(store, args)
        return Upgrade(store, Rollout.load(store, args.plan, plan.KIND, _validate), args).report()
    with store.lock():
        journal = plan.preview(store, args) if args.action == "plan" else Rollout.load(store, args.plan, plan.KIND, _validate)
        return Upgrade(store, journal, args).run()
