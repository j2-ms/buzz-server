"""Reduce local fleet evidence to approved aliases and fixed monitoring signals."""
import json
import os
import re
import time
from types import SimpleNamespace

from . import account_lifecycle, fleet, observations
from .accounts import Bindings
from .errors import Error
from .storage import Store, agent_id, atomic, read_private


REASONS = {
    "coverage_complete": "Fleet scan complete",
    "coverage_partial": "Some local evidence could not be read",
    "coverage_missing": "No monitored workers could be inspected",
    "coverage_stale": "Fleet scan too old or clock changed",
    "agent_missing": "No matching agent in this scan",
    "agent_ambiguous": "More than one agent matches this ID",
    "agent_unreadable": "Could not inspect this agent",
    "worker_ready": "Local worker startup observed",
    "requested_stop": "Stopped by request",
    "stop_mismatch": "Stop requested but service or autostart remains",
    "stop_unverified": "Could not verify the requested stop",
    "unexpected_stop": "Expected to run but service is down",
    "worker_failed": "Worker reported a failure",
    "resource_limits": "Requested worker limits unconfirmed",
    "relay_failed": "Relay connection lost or refused",
    "harness_failed": "Harness reported a failure",
    "configuration_incomplete": "Agent configuration change unfinished",
    "obsolete_config": "Agent configuration needs replacement",
    "recovery": "Agent recovery in progress",
    "adoption": "Agent adoption in progress",
    "transition": "Service changing state",
    "readiness_unknown": "Local worker readiness unconfirmed",
    "autostart": "Worker autostart unconfirmed",
    "login_expired": "Operator reported an expired provider login",
    "authorization_failed": "Harness reported an authorization failure",
    "login_due": "Operator login reminder due soon",
    "login_past": "Operator login reminder overdue",
    "login_verified": "Operator verified provider access",
    "login_inconclusive": "Operator check was inconclusive",
    "login_stale": "Login evidence is historical",
    "login_changed": "Agent changed since the login check",
    "login_unreadable": "Could not read local login checks",
    "login_unknown": "Provider access unknown",
    "login_unsupported": "Automatic login diagnostics unavailable for this worker",
    "version_current": "Selected worker matches the local CLI version",
    "version_drift": "Selected worker differs from the local CLI version",
    "version_unknown": "Selected worker version unknown",
    "version_unsupported": "No separately deployed worker version to compare",
}
LOGIN_RESULTS = ("expired", "verified", "inconclusive")
LOGIN_FILE = "login-observations.json"


def _checks(store):
    path = store.root / LOGIN_FILE

    def unique(items):
        if len(items) != len(dict(items)):
            raise ValueError()
        return dict(items)

    try:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return {}
        if info.st_nlink != 1:
            raise ValueError()
        checks = json.loads(read_private(path), object_pairs_hook=unique)
        if not isinstance(checks, dict):
            raise ValueError()
        for ident, entry in checks.items():
            agent_id(ident)
            if (not isinstance(entry, dict) or set(entry) != {"identity", "revision", "observed_at", "result"}
                    or not isinstance(entry["identity"], str) or not re.fullmatch("[a-f0-9]{64}", entry["identity"])
                    or type(entry["revision"]) is not int or entry["revision"] < 1
                    or type(entry["observed_at"]) is not int or not 0 < entry["observed_at"] <= time.time()
                    or entry["result"] not in LOGIN_RESULTS):
                raise ValueError()
        return checks
    except fleet.UNREADABLE:
        raise Error("unsafe_state", "Check the private login-observations.json file and host clock. No checks changed.") from None


def _agent(store, ident):
    if os.path.lexists(store.root / "accounts" / (ident + ".json")):
        bindings = Bindings(store)
        bindings.load(ident)
        doc = account_lifecycle.load(bindings, ident)
        if doc["phase"] != "ready" or os.path.lexists(store.directory(ident) / "definition.json"):
            raise Error("not_found", "Choose one managed agent from buzz-server fleet.")
        return doc
    return store.load(ident)


def record_login(args):
    """Record an explicit operator observation. No provider settings are read."""
    ident = agent_id(args.id)
    if args.result not in (*LOGIN_RESULTS, "clear"):
        raise Error("usage", "Choose expired, verified, inconclusive or clear.")
    try:
        store = Store(args.state_dir, create=False)
        with store.lock():
            doc = _agent(store, ident)
            checks = _checks(store)
            when = int(time.time())
            if args.result == "clear":
                checks.pop(ident, None)
            else:
                checks[ident] = {"identity": doc["identity"], "revision": doc["revision"],
                                 "result": args.result, "observed_at": when}
            data = (json.dumps(checks, sort_keys=True) + "\n").encode()
            if len(data) > 131072:
                raise Error("unsafe_state", "Login checks exceed 128 KiB. Clear old checks first.")
            atomic(store.root / LOGIN_FILE, data)
    except FileNotFoundError:
        raise Error("not_found", "Choose a managed agent from buzz-server fleet.") from None
    return {"id": ident, "result": args.result, "observed_at": when}


def _worker(row):
    reasons = row["reasons"]
    # Fleet only raises diagnostic failures for current, recent observations.
    # Authorization has a separate login signal and recovery path.
    for failure in ("stop_mismatch", "unexpected_stop", "worker_failed", "relay_failed", "harness_failed"):
        if failure in reasons:
            return "critical", failure
    if "stop_unverified" in reasons:
        return "unknown", "stop_unverified"
    if "resource_limits" in reasons:
        return ("critical" if row["desired"] == "running" else "warning"), "resource_limits"
    for warning in ("configuration_incomplete", "obsolete_config", "recovery", "adoption",
                    "transition", "readiness_unknown", "autostart"):
        if warning in reasons:
            return "warning", warning
    if row["desired"] == "stopped":
        return "ok", "requested_stop"
    return "ok", "worker_ready"


def _login(row, check, now, unavailable):
    # Neither a reminder, a reply nor a generic harness failure proves expiry.
    harness = row["diagnostics"]["harness"]
    auth = harness["outcome"] == "authorization_failed"
    fresh = check and 0 <= now - check["observed_at"] <= observations.STALE_AFTER
    if fresh and check["result"] == "expired":
        return "critical", "login_expired"
    if (auth and not harness["stale"] and now - harness["observed_at"] <= observations.STALE_AFTER
            and (not fresh or check["result"] != "verified" or harness["observed_at"] >= check["observed_at"])):
        return "critical", "authorization_failed"
    for reminder in ("login_past", "login_due"):
        if reminder in row["reasons"]:
            return "warning", reminder
    if unavailable:
        return "unknown", unavailable
    if fresh:
        if check["result"] == "verified":
            return "ok", "login_verified"
        return "unknown", "login_inconclusive"
    if check or auth:
        return "unknown", "login_stale"
    if row["scope"] == "user":
        return "unsupported", "login_unsupported"
    return "unknown", "login_unknown"


def _version(row, cli):
    if row["worker_owner"] != "deployment":
        return "unsupported", "version_unsupported"
    selected = row["versions"]["worker"]
    if not selected:
        return "unknown", "version_unknown"
    if selected != cli:
        return "warning", "version_drift"
    return "ok", "version_current"


def _signal(alias, key, outcome, now):
    status, reason = outcome
    return {"agent": alias, "signal": key, "status": status, "reason": reason, "observed_at": now}


def _unavailable(agents, reason):
    now = int(time.time())
    return [_signal(None, "collector", ("critical", reason), now),
            *(_signal(alias, key, ("unknown", reason), now)
              for alias in sorted(agents.values()) for key in ("worker", "login", "version"))]


def timed_out(agents):
    return _unavailable(agents, "coverage_stale")


def scan(args, agents):
    """Always emit the complete configured set. Unknown evidence cannot imply recovery."""
    options = SimpleNamespace(state_dir=args.state_dir, unit_dir=args.unit_dir, through=None,
                              deadlines=None, id=None, attention=False)
    try:
        report = fleet.execute(options)
    except fleet.UNREADABLE:
        report = None
    now = int(time.time())
    if not report or "state_missing" in report["warnings"]:
        return _unavailable(agents, "coverage_missing")
    if not 0 <= now - report["as_of"] <= observations.STALE_AFTER:
        return timed_out(agents)

    rows = {}
    for row in report["agents"]:
        rows.setdefault(row["id"], []).append(row)
    partial = not report["complete"]

    checks = {}
    unreadable = None
    if rows:
        try:
            store = Store(args.state_dir, create=False)
            checks = _checks(store)
        except fleet.UNREADABLE:
            partial = True
            unreadable = "login_unreadable"

    result = []
    inspected = 0
    for ident, alias in sorted(agents.items(), key=lambda pair: pair[1]):
        matches = rows.get(ident)
        if not matches or len(matches) > 1 or matches[0]["error"]:
            if not matches:
                reason = "agent_missing"
            else:
                reason = "agent_ambiguous" if len(matches) > 1 else "agent_unreadable"
            result.extend(_signal(alias, key, ("unknown", reason), now) for key in ("worker", "login", "version"))
            continue
        inspected += 1
        row = matches[0]
        check = checks.get(ident)
        unavailable = unreadable
        if check:
            try:
                doc = _agent(store, ident)
                if check["identity"] != doc["identity"] or check["revision"] != doc["revision"]:
                    check, unavailable = None, "login_changed"
            except fleet.UNREADABLE:
                partial = True
                check, unavailable = None, "login_unreadable"
        result.extend((_signal(alias, "worker", _worker(row), now),
                       _signal(alias, "login", _login(row, check, now, unavailable), now),
                       _signal(alias, "version", _version(row, report["cli_version"]), now)))
    if not inspected:
        coverage = "critical", "coverage_missing"
    elif partial or inspected < len(agents):
        coverage = "warning", "coverage_partial"
    else:
        coverage = "ok", "coverage_complete"
    return [_signal(None, "collector", coverage, now), *result]
