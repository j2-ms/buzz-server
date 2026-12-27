"""Pin an operator-approved composition and apply it through the rollout journal."""
from hashlib import sha256
import os
from pathlib import Path
import secrets
import sys
import time

from . import charter_deployment as deployment, charter_proof, charter_sources, rollout
from .account_deployment import digest
from .errors import Error
from .rollout import Rollout, require
from .storage import Store, atomic, private_dir
from .terminal import notice


KIND = "charter"
FRESH = 24 * 60 * 60


def revision(code, ident):
    # A normal 32-hex prompt revision, traceable to the private plan without
    # a secondary mutable index or a public digest of a private exception.
    return code + sha256(ident.encode()).hexdigest()[:12]


def _validate(journal):
    plan = journal.plan
    inputs = plan["inputs"]
    require(set(inputs) == {"source", "manifest", "changes"} and Path(inputs["manifest"]).is_absolute())
    targets = charter_sources.validate(inputs["source"])["targets"]
    require(set(targets) == set(plan["before"]) == set(inputs["changes"]))
    require(all(len({v[key] for v in plan["before"].values()}) == len(targets) for key in ("uid", "identity")))
    require(set(journal.order) == {i for i, change in inputs["changes"].items() if change["affected"]})
    for ident, target in targets.items():
        before = deployment.validate(plan["before"][ident])
        require(before["id"] == ident and before["identity"] != target["owner"])
        change = inputs["changes"][ident]
        require(set(change) == {"affected", "local", "previous_commit", "layers"}
                and type(change["affected"]) is bool
                and change["local"] in ("absent", "added", "preserved", "changed", "removed")
                and (change["previous_commit"] is None or digest(change["previous_commit"], 40)
                     or digest(change["previous_commit"], 64))
                and isinstance(change["layers"], list)
                and all(k in ("shared", "role", "local") for k in change["layers"]))
        if ident not in journal.entries:
            continue
        entry = journal.entries[ident]
        result = entry["result"]
        if result is None:
            continue
        require(isinstance(result, dict) and set(result) == {"observed", "challenge", "since", "reply", "failed", "requested"}
                and type(result["requested"]) is bool
                and type(result["failed"]) is bool and (not result["failed"] or result["reply"] is None))
        observed = deployment.validate(result["observed"])
        rev = revision(journal.id, ident)
        if entry["step"] == "reverted":
            require(deployment.reverted(before, observed, rev))
        else:
            require(deployment.selected(before, observed, rev, running=observed["invocation"] is not None))
        if entry["step"] == "installed" and observed["invocation"]:
            require(digest(result["challenge"], 24) and type(result["since"]) is int and result["since"] > 0
                    and (result["reply"] is None or digest(result["reply"], 64)))
        else:
            require(result["challenge"] is result["since"] is result["reply"] is None and not result["failed"])
    require(plan["before"][journal.pilot]["desired"] == "running")


def _changes(store, before, target):
    ident = before["id"]
    previous = commit = None
    if before["charter"]:
        code = before["prompt"][:20]
        prior = Rollout.load(store, code, KIND, _validate)
        require(before["prompt"] == revision(code, ident) and ident in prior.entries)
        prior_source = prior.plan["inputs"]["source"]
        previous = prior_source["targets"][ident]
        commit = prior_source["commit"]
        # A credential replaced independently cannot be silently skipped.
        entry = prior.entries[ident]
        require(entry["step"] == "installed"
                and entry["result"]["observed"]["credential"] == before["credential"]
                and entry["result"]["observed"]["identity"] == before["identity"])

    def layer(assignment, kind):
        return [s for s in assignment["sources"] if s["kind"] == kind] if assignment else []

    old, new = layer(previous, "local"), layer(target, "local")
    local = ("preserved" if old == new else "changed" if old else "added") if new else ("removed" if old else "absent")
    return {"affected": previous is None or target["text"] != previous["text"], "local": local,
            "previous_commit": commit,
            "layers": [k for k in ("shared", "role", "local") if layer(previous, k) != layer(target, k)]}


def _sources(target):
    return [{key: source[key] for key in ("kind", "path") if key in source} for source in target["sources"]]


def _preview(store, args):
    path = args.manifest.absolute()
    source = charter_sources.load(path, state_dir=store.root)
    before, changes, rows = {}, {}, []
    for ident, target in source["targets"].items():
        try:
            current = deployment.snapshot(store, ident)
            if current["identity"] == target["owner"]:
                raise Error("charter_signer", "Choose a verifier distinct from the agent.")
            if any(old["identity"] == current["identity"] or old["uid"] == current["uid"] for old in before.values()):
                raise Error("charter_duplicate", "Each target needs its own Buzz identity and dedicated Linux account.")
            change = _changes(store, current, target)
        except (Error, OSError) as error:
            if args.action == "plan":
                hint = str(error) if isinstance(error, Error) else "Check the operator binding and state."
                raise Error("charter_blocked", f"{ident} · {hint} No plan saved. Run charter preview to check all agents.") from None
            rows.append({"id": ident, "role": target["role"], "sources": _sources(target),
                         "step": "blocked", "reason": error.code if isinstance(error, Error) else "unavailable"})
            continue
        before[ident], changes[ident] = current, change
        rows.append(_row(target, current, change))
    affected = [i for i, c in changes.items() if c["affected"]]
    candidates = [i for i in affected if before[i]["desired"] == "running"]
    removed = sorted(i for i, c in changes.items() if c["local"] == "removed")
    if args.action == "preview" or not affected:
        return {"action": "preview", "commit": source["commit"], "branch": source["branch"],
                "approval": "matched", "agents": rows, "pilots": candidates, "removed": removed}
    if args.pilot not in candidates:
        raise Error("pilot_required", "Choose a running agent whose charter will change. See buzz-server charter preview FILE.")
    if sorted(args.remove_local) != removed:
        raise Error("charter_local", "Review the exceptions in charter preview. Confirm each removal once with --remove-local ID.")
    order = [args.pilot] + [i for i in affected if i != args.pilot]
    inputs = {"source": source, "manifest": str(path), "changes": changes}
    journal = Rollout.create(store, rollout.freeze(store, KIND, inputs, before, order))
    return Charter(store, journal, args).report()


def _row(target, before, change):
    return {"id": before["id"], "role": target["role"], "sources": _sources(target), **change,
            "prior_state": before["desired"], "prior_prompt": before["prompt"], "identity": before["identity"],
            "account": before["account"], "harness": before["harness"], "iron_required": before["protected"],
            "step": "untouched" if change["affected"] else "unchanged"}


def _observation(current, *, restored=False, requested=False):
    trial = not restored and current["invocation"] is not None
    return {"observed": current, "challenge": secrets.token_hex(12) if trial else None,
            "since": int(time.time()) if trial else None, "reply": None, "failed": False, "requested": requested}


def _fresh(result):
    return result["since"] is not None and 0 <= int(time.time()) - result["since"] < FRESH


class Charter:
    def __init__(self, store, journal, args):
        self.store = store
        self.journal = journal
        self.args = args
        self.inputs = journal.plan["inputs"]
        self.source = self.inputs["source"]
        self.targets = self.source["targets"]
        self.before = journal.plan["before"]

    def _approval(self):
        if charter_sources.load(self.inputs["manifest"], state_dir=self.store.root) != self.source:
            raise Error("charter_changed", "Approval, assignments or local exceptions changed. Preview a new plan or roll back.")

    def _call(self, operation, ident, **kwargs):
        return operation(self.store, self.before[ident], self.targets[ident]["text"],
                         revision(self.journal.id, ident), interactive=not self.args.json, **kwargs)

    def _progress(self, message):
        if not self.args.json and sys.stderr.isatty():
            notice(message)

    def _recheck(self):
        self._approval()
        for ident, before in self.before.items():
            entry = self.journal.entries.get(ident)
            if entry and entry["step"] == "applying":
                # Only the adapter may reconcile an in-flight publication.
                continue
            expected = entry["result"]["observed"] if entry and entry["result"] else before
            if deployment.snapshot(self.store, ident) != expected:
                raise Error("charter_drift", f"{ident} changed since the last check. Inspect status before continuing.")

    def _pilot(self, ident):
        result = self.journal.entries[ident]["result"]
        if not result or not result["reply"] or not _fresh(result):
            raise Error("pilot_unverified", f"Verify a fresh signed answer from {ident} first. See buzz-server charter status {self.journal.id}.")
        if result["observed"] != deployment.snapshot(self.store, ident):
            raise Error("charter_drift", "The pilot changed. Check the current selection and request a new challenge.")
        for other, entry in self.journal.entries.items():
            sample = entry["result"]
            if sample and sample["requested"] and (not sample["reply"] or not _fresh(sample)
                    or sample["observed"] != deployment.snapshot(self.store, other)):
                raise Error("charter_check", f"Finish the requested behavior check for {other} before continuing.")

    def _install(self, ident):
        def authorize():
            self._approval()
            if ident != self.journal.pilot:
                self._pilot(self.journal.pilot)

        self._progress(f"{ident} · Checking approval and the installed worker before switching instructions.")
        current = self._call(deployment.apply, ident, authorize=authorize)
        return _observation(current)

    def _restore(self, ident):
        self._progress(f"{ident} · Checking the prior selection and restoring it offline.")
        return _observation(self._call(deployment.rollback, ident), restored=True)

    def _check(self):
        ident = self.args.id
        entry = self.journal.entries.get(ident)
        if self.journal.reversing or not entry or entry["step"] != "installed":
            raise Error("charter_check", "Choose a running agent installed by this plan before rollback.")
        self._approval()
        # An agent installed stopped may later be started by the operator.
        # This read-only check never changes the plan's restart authority.
        current = self._call(deployment.verify, ident, running=True)
        if self.args.action == "challenge":
            entry["result"] = _observation(current, requested=True)
        else:
            result = entry["result"]
            if result["failed"] or not _fresh(result) or current != result["observed"]:
                raise Error("charter_check", f"Request a fresh check with buzz-server charter challenge {self.journal.id} {ident}.")
            target = self.targets[ident]
            # A failed or interrupted new check cannot leave an old pass open.
            result["reply"] = None
            result["requested"] = True
            self.journal.save()
            try:
                reply = charter_proof.verify(current["identity"], target["owner"], result["challenge"], result["since"],
                                             target["check"], self.args.events, store=self.store, ident=ident,
                                             interactive=not self.args.json)
            except Error as error:
                if error.code == "charter_mismatch":
                    result["failed"] = True
                    self.journal.save()
                raise
            if current != deployment.snapshot(self.store, ident) or not _fresh(result):
                raise Error("charter_drift", "The worker or check changed during verification. Request a new challenge.")
            self._approval()
            result["reply"] = reply
        self.journal.save()

    def run(self):
        action = self.args.action
        if action == "review":
            ident = self.args.id
            if ident not in self.targets:
                raise Error("charter_target", "Choose an agent listed in this plan.")
            # Fixed private destination only. Never render instructions on a
            # terminal, call a pager, or export into the shared repository.
            path = self.journal.folder / (ident + ".txt")
            atomic(path, self.targets[ident]["text"].encode())
            return {"action": action, "plan": self.journal.id, "id": ident, "file": str(path)}
        if action in ("pilot", "apply", "resume"):
            pilot = self.journal.entries[self.journal.pilot]
            only = action == "pilot" or (action == "resume" and pilot["step"] != "installed")
            if not only:
                self._pilot(self.journal.pilot)
                if self._call(deployment.verify, self.journal.pilot) != pilot["result"]["observed"]:
                    raise Error("charter_drift", "Recheck the running pilot before continuing.")
            self.journal.advance(pilot_only=only, recheck=self._recheck, gate=self._pilot, install=self._install)
        elif action == "rollback":
            self.journal.rollback(self._restore)
        elif action in ("verify", "challenge"):
            self._check()
        return self.report()

    def report(self):
        approval = "unknown"
        if self.args.action != "rollback":
            try:
                self._approval()
                approval = "matched"
            except (OSError, Error) as error:
                if isinstance(error, Error) and error.code == "charter_changed":
                    approval = "changed"
        rows = []
        for ident, before in self.before.items():
            row = _row(self.targets[ident], before, self.inputs["changes"][ident])
            rows.append(row)
            entry = self.journal.entries.get(ident)
            result = entry and entry["result"]
            if entry:
                row.update(step=entry["step"], failure=entry["failure"])
            row.update(installation="unknown", loading="unknown", behavior="unknown", service="unknown")
            try:
                current = deployment.snapshot(self.store, ident)
            except (Error, OSError):
                try:
                    current, state = deployment.selection(self.store, ident, revision(self.journal.id, ident))
                except (Error, OSError):
                    continue
                row.update(service=state, drift=True)
            else:
                row["service"] = current["desired"]
            row["selected_prompt"] = current["prompt"]
            if not result:
                if current == before:
                    row["installation"] = "prior" if entry else "unchanged"
                elif current["prompt"] == revision(self.journal.id, ident):
                    row["installation"] = "selected"
                elif not entry or entry["step"] == "untouched":
                    row["installation"] = "drift"
                continue
            expected = result["observed"]
            row["check_requested"] = result["requested"]
            if entry["step"] == "reverted":
                row["installation"] = "restored" if current == expected else "drift"
                continue
            if any(current[k] != expected[k] for k in ("identity", "uid", "prompt", "credential")):
                row["installation"] = "drift"
                continue
            row["installation"] = "verified"
            if current != expected:
                row["drift"] = True
            elif current["invocation"]:
                row["loading"] = "worker_ready"
                if result["failed"]:
                    row["behavior"] = "failed"
                elif result["reply"] and _fresh(result):
                    row.update(behavior="verified", reply_event=result["reply"])
                elif _fresh(result):
                    row["challenge"] = result["challenge"]
        return {"action": self.args.action, "plan": self.journal.id, "created": self.journal.plan["created"],
                "commit": self.source["commit"], "branch": self.source["branch"], "approval": approval,
                "pilot": self.journal.pilot, "order": self.journal.order, "agents": rows}


def _list(store):
    root = store.root / "rollouts"
    rows = []
    if os.path.lexists(root):
        for path in private_dir(root, create=False).iterdir():
            if not digest(path.name, 20):
                continue
            try:
                journal = Rollout.load(store, path.name, KIND, _validate)
                rows.append({"plan": path.name, "created": journal.plan["created"], "pilot": journal.pilot,
                             "steps": [journal.entries[i]["step"] for i in journal.order]})
            except Error:
                rows.append({"plan": path.name, "created": 0, "steps": ["unknown"]})
    return {"action": "list", "plans": sorted(rows, key=lambda r: r["created"], reverse=True)}


def execute(args):
    try:
        store = Store(args.state_dir, create=False)
    except FileNotFoundError:
        raise Error("charter_missing", "Check the operator state directory and existing dedicated agents with buzz-server fleet.") from None
    if args.action == "status":
        if not args.plan:
            return _list(store)
        return Charter(store, Rollout.load(store, args.plan, KIND, _validate), args).report()
    if args.action == "preview":
        return _preview(store, args)
    with store.lock():
        if args.action == "plan":
            return _preview(store, args)
        return Charter(store, Rollout.load(store, args.plan, KIND, _validate), args).run()
