"""Read-only operator inventory. Advisory signals never authorize service actions."""
from collections import Counter
from datetime import UTC, date, datetime, timedelta
import json
import os
import re
import shutil
import sys
import textwrap
import time
from types import SimpleNamespace

from . import __version__, account_lifecycle, config, hold, iron, observations
from .accounts import Bindings, continuation, pending_approval, setup_hints, setup_record
from .errors import Error
from .shared_cli import NextStep
from .storage import Store, agent_id, atomic, private_dir, read_private
from .supervisor import Systemd, cgroup_empty


# Exceptions from local files, malformed JSON, NSS or an unavailable manager.
UNREADABLE = (Error, OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError)
GROUPS = {"now": "Act now", "check": "Check", "soon": "Plan ahead",
          "running": "Running", "stopped": "Stopped by request"}
WARNINGS = {
    "state_missing": "State directory missing. Check your operator login and --state-dir.",
    "user_inventory": "Some same-account entries could not be listed.",
    "system_inventory": "Some dedicated entries could not be listed.",
    "deadlines": "Some login reminders could not be read. Check the private deadlines file.",
    "setup": "Some setup records could not be read. Check the operator's private state.",
}
REASONS = {
    "unreadable": "State or service unreadable",
    "account_binding": "Account or binding changed",
    "unit_conflict": "Unit could not be verified",
    "account_incomplete": "Interrupted create or delete",
    "setup_incomplete": "Approved setup paused",
    "recovery": "Recovery in progress",
    "adoption": "Adoption in progress",
    "deployment_incomplete": "Interrupted worker or prompt change",
    "configuration_incomplete": "Interrupted configuration change",
    "obsolete_config": "Obsolete configuration",
    "stop_mismatch": "Stop requested but service or autostart remains",
    "stop_unverified": "Could not verify stop",
    "hold_unverified": "Hold or release incomplete",
    "iron_incomplete": "Interrupted Iron route change",
    "limits_incomplete": "Interrupted resource limit change",
    "resource_limits": "Requested worker limits unconfirmed",
    "unexpected_stop": "Wanted running but service is down",
    "worker_failed": "Worker reported a failure",
    "relay_failed": "Relay connection lost or refused",
    "harness_failed": "Harness reported a failure",
    "authorization_failed": "Harness reported an authorization error",
    "login_past": "Past operator login deadline",
    "login_due": "Upcoming operator login deadline",
    "transition": "Service changing state",
    "readiness_unknown": "Local readiness unknown",
    "autostart": "Autostart not confirmed",
    "shared_uid": "Multiple managed agents use this service account",
}


def register(commands, parser):
    sub = commands.add_parser("fleet", help="See what needs attention across this host, read-only",
                              description="Check local services and recent evidence without sudo or model calls.",
                              epilog="No provider login is checked and no reply is sent. Even if the scan succeeds, "
                              "check data.complete before relying on counts in scripts.",
                              examples=(("Inspect one agent", "buzz-server fleet scout"),
                                        ("Check coverage from a script", "buzz-server --json fleet"),
                                        ("Set a local reminder for a UTC date",
                                         "buzz-server inference remind scout YYYY-MM-DD")))
    select = sub.add_mutually_exclusive_group()
    select.add_argument("id", nargs="?", type=agent_id, help="Show this agent's evidence and isolation limits")
    select.add_argument("--attention", action="store_true", help="Only show issues and upcoming login reminders")
    sub.add_argument("--through", metavar="YYYY-MM-DD", help="Include login reminders through this UTC day (default: next Monday)")
    sub.add_argument("--deadlines", metavar="FILE",
                     help="Private JSON map of agent IDs to UTC login deadlines (default: login-deadlines.json in state)")


def horizon(value, now):
    today = datetime.fromtimestamp(now, UTC).date()
    if value is None:
        return today + timedelta(days=7 - today.weekday())
    try:
        day = date.fromisoformat(value)
        if day >= today and day.isoformat() == value:
            return day
    except ValueError:
        pass
    raise Error("usage", "Use --through YYYY-MM-DD for today or a later UTC date.")


def parse_deadline(stamp):
    if not isinstance(stamp, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", stamp):
        raise ValueError()
    return datetime.fromisoformat(stamp)


def deadlines(store, path, warnings):
    """Optional operator reminders, never derived from provider credentials."""
    if path is None:
        path = store.root / "login-deadlines.json"
        if not path.exists() and not path.is_symlink():
            return {}

    def unique(pairs):
        if len(pairs) != len(dict(pairs)):
            raise ValueError()
        return dict(pairs)

    try:
        entries = json.loads(read_private(path), object_pairs_hook=unique)
        if not isinstance(entries, dict):
            raise ValueError()
    except UNREADABLE:
        warnings.add("deadlines")
        return {}
    result = {}
    for ident, stamp in entries.items():
        try:
            agent_id(ident)
            result[ident] = parse_deadline(stamp)
        except UNREADABLE:
            warnings.add("deadlines")
    return result


def reminder_time(value):
    try:
        return parse_deadline(value + ("T00:00:00Z" if len(value) == 10 else ""))
    except ValueError:
        raise Error("usage", "Use a UTC deadline like 2027-02-01 or 2027-02-01T09:00:00Z, or --clear.") from None


def saved_reminders(store):
    warnings = set()
    saved = deadlines(store, None, warnings)
    if warnings:
        raise Error("unsafe_state", "Check the private login-deadlines.json file. No reminders were changed.")
    return saved


def save_reminder(store, saved, ident, when):
    """Caller holds the store lock and has rechecked the current reminder."""
    if when:
        saved[ident] = when
    else:
        saved.pop(ident, None)
    raw = {name: value.isoformat().replace("+00:00", "Z") for name, value in saved.items()}
    payload = (json.dumps(raw, sort_keys=True) + "\n").encode()
    if len(payload) > 131072:
        raise Error("unsafe_state", "Login reminders exceed 128 KiB. No reminders were changed.")
    atomic(store.root / "login-deadlines.json", payload)


def remind(args):
    """An explicit operator edit. No access to the worker or native settings."""
    when = None if args.clear else reminder_time(args.deadline)
    store = Store(args.state_dir)
    with store.lock():
        bindings = Bindings(store)
        if os.path.lexists(bindings.path(args.id)):
            bindings.load(args.id)
            if account_lifecycle.load(bindings, args.id)["phase"] != "ready":
                raise Error("not_found", "Choose a managed agent from buzz-server fleet.")
        else:
            store.load(args.id)
        save_reminder(store, saved_reminders(store), args.id, when)
    return {"id": args.id, "login_deadline": int(when.timestamp()) if when else None}


def inventory(store, scope, warnings):
    # Discover orphan records as well as bindings. Never echo arbitrary file names.
    found = set()
    if scope == "system":
        try:
            folder = private_dir(store.root / "setup", create=False)
            for path in folder.iterdir():
                if path.suffix == ".json":
                    try:
                        found.add(agent_id(path.stem))
                    except Error:
                        warnings.add("setup")
        except FileNotFoundError:
            pass
        except UNREADABLE:
            warnings.add("setup")
    try:
        root = private_dir(store.root / ("accounts" if scope == "system" else "agents"), create=False)
    except FileNotFoundError:
        return found
    except UNREADABLE:
        warnings.add(scope + "_inventory")
        return found
    try:
        for path in root.iterdir():
            name = path.name
            if scope == "system":
                for suffix in (*account_lifecycle.RECORD_SUFFIXES, ".json", ".unit"):
                    if name.endswith(suffix):
                        name = name.removesuffix(suffix)
                        break
                else:
                    continue
            try:
                found.add(agent_id(name))
            except Error:
                warnings.add(scope + "_inventory")
    except OSError:
        warnings.add(scope + "_inventory")
    return found


def pi_impact(state_dir, *, node):
    """Which of this operator's workers might use shared tools on the next start?"""
    pi, others, warnings = [], [], set()
    try:
        store = Store(state_dir, create=False)
        bindings = Bindings(store)
        with store.lock():
            for ident in sorted(inventory(store, "system", warnings)):
                try:
                    doc = account_lifecycle.load(bindings, ident)
                    if doc["phase"] == "deleted" or "retired" in doc:
                        continue
                    if doc.get("harness") == "pi":
                        pi.append(ident)
                    elif node and doc.get("harness") in {"codex", "claude-code"}:
                        others.append(ident)
                except UNREADABLE:
                    warnings.add("worker")
    except FileNotFoundError:
        return {"pi_workers": [], "possible_node_workers": [], "complete": False, "state_missing": True}
    except UNREADABLE:
        warnings.add("inventory")
    return {"pi_workers": pi, "possible_node_workers": others, "complete": not warnings}


def dedicated(row, store, observe, *, guidance=False):
    ident = row["id"]
    bindings = Bindings(store)
    if not os.path.lexists(account_lifecycle.manifest_path(bindings, ident)):
        note = setup_record(store, ident)
        if note and note["phase"] == "creating":
            row["reasons"].append("setup_incomplete")
            raise Error("account_incomplete", "Setup paused before the first service write.")
    doc = account_lifecycle.load(bindings, ident)
    if doc["phase"] == "deleted":
        return None
    row.update(desired=doc["desired"], harness=doc.get("harness", "goose"))
    if "recovery" in doc:
        row["reasons"].append("recovery")
    if account_lifecycle.adoption_active(store, doc):
        row["reasons"].append("adoption")
    if "retired" in doc:
        row["retired"] = True
    bound = bindings.load(ident)
    row["uid"] = bound.uid
    row["account"] = bound.account
    if not observe:
        return None
    if doc["phase"] != "ready":
        if doc["phase"] == "creating" and setup_record(store, ident):
            row["reasons"].append("setup_incomplete")
        raise Error("account_incomplete", "Incomplete lifecycle")
    lifecycle = account_lifecycle.Lifecycle(store, bound, doc=doc)
    lifecycle.deployment.guard(None)
    if "limits_pending" in doc:
        raise Error("limits_incomplete", "Interrupted resource limit change")
    if "iron_pending" in doc:
        raise Error("iron_incomplete", "Interrupted Iron route change")
    state = hold.system_state(lifecycle, doc) if "hold" in doc else lifecycle.supervisor.inspect()
    view = lifecycle.view(doc, state)
    row["hold"] = view.get("hold")
    row["diagnostics"] = view["diagnostics"]
    if (row["diagnostics"]["reply"]["observed_at"] or 0) > time.time() + 1:
        row["diagnostics"]["reply"] = observations.observed()
    row["runtime_started"] = view["runtime_started"]
    row["startup"] = view["startup"]
    limits = view.get("resource_limits")
    if not row["hold"] and limits and limits["enforcement"] in {"unavailable", "unverified", "mismatch"}:
        row["reasons"].append("resource_limits")
    if "iron" in view:
        # Confirmation belongs to the explicit verification command.
        row["iron"] = {k: view["iron"][k] for k in ("configured", "running", "verified", "verification", "verified_at")}
    row["tool_permissions"] = view["configuration"].get("tool_permissions")
    selected = view["deployment"]["selected_worker"]
    running = view["deployment"]["running_worker"]
    if selected:
        versions = row["versions"]
        versions["worker"] = selected["version"]
        versions["running_worker"] = running["version"] if running else None
        versions["buzz"] = selected["tools"]["buzz"]["version"]
        if row["harness"] == "goose":
            versions["harness"] = selected["tools"]["goose"]["version"]
    if any(doc.get(key) for key in ("owner_change_pending", "profile_change_pending", "sender_policy_pending")):
        row["reasons"].append("configuration_incomplete")
    if guidance:
        # Use the same account and manifest as the service observation. Keep
        # operator hints out of machine reports and unattended monitoring.
        from . import first_reply
        row.update(setup_hints(store, bound, doc))
        if isinstance(doc.get("sender_policy_pending"), dict):
            row["senders_pending"] = True
        if state["ActiveState"] == "active" and first_reply.pending(store, ident):
            row["check_pending"] = True
    return state


def local(row, store, unit_dir, observe):
    from .cli import is_ready
    ident = row["id"]
    directory = private_dir(store.directory(ident), create=False)
    try:
        (directory / "definition.json").lstat()
    except FileNotFoundError:
        # Same-account delete retains the private directory without a definition.
        return None
    doc = store.load(ident)
    row.update(uid=os.getuid(), desired=doc["desired"], harness="goose")
    if not observe:
        return None
    if not config.current(doc["config"]):
        row["reasons"].append("obsolete_config")
    else:
        command = doc["config"]["harness"]["command"]
        row["harness_owner"] = "cli" if command == str(store.root / "tools/bin/goose") else "external"
    supervisor = Systemd(store, unit_dir)
    state = hold.user_state(supervisor, doc) if "hold" in doc else supervisor.inspect(ident)
    row["hold"] = hold.summary(doc).get("hold")
    row["runtime_started"] = state["ActiveState"] == "active" and is_ready(store, doc, state)
    return state


def inspect(store, scope, ident, unit_dir, *, observe, guidance=False):
    row = {"id": ident, "scope": scope, "uid": None, "account": None, "desired": None, "service": None,
           "autostart": None, "runtime_started": None, "startup": None, "harness": None, "harness_owner": "unknown",
           "versions": {"worker": None, "running_worker": None, "buzz": None, "harness": None},
           "diagnostics": {k: observations.observed() for k in ("worker", "relay", "harness", "reply")},
           "tool_permissions": None, "hold": None, "iron": None, "error": None, "reasons": []}
    try:
        state = (dedicated(row, store, observe, guidance=guidance) if scope == "system"
                 else local(row, store, unit_dir, observe))
        if state is None:
            return row if not observe else None
        row["service"] = state["ActiveState"]
        row["autostart"] = {"enabled": True, "disabled": False, "static": False}.get(state.get("UnitFileState"))
        if row["desired"] == "stopped":
            if row["service"] not in {"inactive", "failed"} or state["MainPID"] != "0" or row["autostart"]:
                row["reasons"].append("stop_mismatch")
            elif row["autostart"] is None or not cgroup_empty(state["ControlGroup"]):
                row["reasons"].append("stop_unverified")
    except UNREADABLE as exc:
        row["error"] = exc.code if isinstance(exc, Error) and exc.code in REASONS else "unreadable"
        if guidance and "setup_incomplete" in row["reasons"]:
            row["setup_pending"] = "unknown"
            try:
                if pending_approval(store, ident, setup_record(store, ident)):
                    row["setup_pending"] = "creating"
            except UNREADABLE:
                pass
    return row


def prioritize(row, deadline, now, through):
    reasons = row["reasons"]
    login = {"source": "unknown", "deadline": None, "status": "unknown"}
    if deadline:
        when = int(deadline.timestamp())
        status = "past" if when <= now else "due" if deadline.date() <= through else "later"
        login.update(source="operator", deadline=when, status=status)
    row["login"] = login
    row["worker_owner"] = "deployment" if row["scope"] == "system" else "cli"
    if row["scope"] == "system" and row["harness"]:
        row["harness_owner"] = "deployment" if row["harness"] == "goose" else "external"
    if row["desired"] != "stopped" and login["status"] in {"past", "due"}:
        reasons.append("login_" + login["status"])
    if row["error"]:
        reasons.insert(0, row["error"])
        return "now" if "login_past" in reasons and row["desired"] == "running" else "check"
    if row["desired"] == "stopped":
        if "stop_mismatch" in reasons:
            return "now"
        return "check" if reasons else "stopped"

    if row["service"] in {"failed", "inactive"}:
        reasons.append("unexpected_stop")
    elif row["service"] != "active":
        reasons.append("transition")
    elif not row["runtime_started"]:
        reasons.append("readiness_unknown")
    if row["autostart"] is not True and not {"recovery", "adoption"}.intersection(reasons):
        reasons.append("autostart")

    def recent(stage):
        evidence = row["diagnostics"][stage]
        return None if evidence["stale"] else evidence["outcome"]

    if recent("worker") in {"failed", "exited", "stopped"}:
        reasons.append("worker_failed")
    if recent("relay") in {"disconnected", "connection_failed", "refused"}:
        reasons.append("relay_failed")
    if recent("harness") == "authorization_failed":
        reasons.append("authorization_failed")
    elif recent("harness") == "failed":
        reasons.append("harness_failed")
    if any(r in reasons for r in ("unexpected_stop", "resource_limits", "worker_failed", "relay_failed",
                                  "authorization_failed", "harness_failed", "login_past")):
        return "now"
    if reasons == ["login_due"]:
        return "soon"
    return "check" if reasons else "running"


def execute(args, *, guidance=False):
    now = int(time.time())
    through = horizon(args.through, now)
    warnings = set()
    reminders = {}
    rows = []
    accounts = Counter()
    try:
        store = Store(args.state_dir, create=False)
    except FileNotFoundError:
        warnings.add("state_missing")
    else:
        reminders = deadlines(store, args.deadlines, warnings)
        for scope in ("user", "system"):
            for ident in sorted(inventory(store, scope, warnings)):
                # A focused scan still needs peer UIDs but never waits on
                # another agent's service manager or reads its diagnostics.
                observe = not args.id or args.id == ident
                row = inspect(store, scope, ident, args.unit_dir, observe=observe, guidance=guidance)
                if row is None:
                    continue
                if row["uid"] is not None:
                    accounts[row["uid"]] += 1
                if observe:
                    rows.append(row)
    if args.id and not rows:
        raise Error("not_found", "No matching managed agent was found. To check coverage, run\n  buzz-server fleet")
    for row in rows:
        row["shared_uid"] = accounts[row["uid"]] > 1 if row["uid"] is not None else None
        if row["scope"] == "system" and row["shared_uid"]:
            row["reasons"].append("shared_uid")
        row["priority"] = prioritize(row, reminders.get(row["id"]), now, through)
        if row.get("setup_pending") == "unknown":
            warnings.add("setup")
    complete = not warnings and not any(row["error"] for row in rows)
    rows.sort(key=lambda r: (list(GROUPS).index(r["priority"]), r["login"]["deadline"] is None,
                             r["login"]["deadline"], r["id"]))
    totals = Counter(row["priority"] for row in rows)
    if args.attention:
        rows = [row for row in rows if row["priority"] not in {"running", "stopped"}]
    hints = {}
    if guidance:
        hints["setups"] = {row["id"]: step for row in rows if (step := row.get("setup_pending"))
                           and (step == "creating" or step in ("connect", "admit") and row["priority"] == "stopped")}
        hints["checks"] = [row["id"] for row in rows if row.get("check_pending")]
    return {"as_of": now, "through": through.isoformat(), "cli_version": __version__, "complete": complete,
            "warnings": sorted(warnings), "detail": bool(args.id), "summary": {k: totals[k] for k in GROUPS},
            "agents": rows, **hints}


def home(args):
    """A view of this operator's work, never a signal to start a service."""
    return execute(SimpleNamespace(state_dir=args.state_dir, unit_dir=args.unit_dir, through=None,
                                   deadlines=None, id=None, attention=False), guidance=True)


def totals(counts, width):
    """Keep each count beside its label, even on a narrow SSH terminal."""
    attention = "   ".join(f"{counts[key]} {key}" for key in ("now", "check", "soon"))
    ordinary = f"{counts['running']} running   {counts['stopped']} stopped"
    gap = "   " if len(attention) + len(ordinary) + 3 <= width else "\n"
    return attention + gap + ordinary


def coverage(data):
    gaps = [row for row in data["agents"] if row["error"]]
    if not data["warnings"] and gaps and all(row.get("setup_pending") == "creating" for row in gaps):
        return "Coverage incomplete until approved setup finishes."
    return "Coverage incomplete. Check this login and the gaps in the scan."


def welcome(data, *, verbose=False):
    """Keep the useful part of a large fleet within the first screen."""
    from .first_reply import continue_check
    from .terminal import cue, paint, paused, steps, wrap

    def suggest(title, command):
        return steps(NextStep(title, literal=command), stream=sys.stdout)

    rows, setups, checks = data["agents"], data["setups"], data["checks"]
    if verbose:
        lines = [render(data, verbose=True)]
    else:
        lines = [paint(f"Buzz Server {data['cli_version']}")]
        attention = [r for r in rows if r["priority"] not in ("running", "stopped")
                     and not (r["scope"] == "system" and r["id"] in setups)]
        for row in attention[:3]:
            kind = "error" if row["priority"] == "now" else "warning"
            reason = f"{row['id']} · {GROUPS[row['priority']]} · {REASONS[row['reasons'][0]]}"
            lines.extend(("", cue(reason, kind), wrap(next_step(row))))
        if len(attention) > 3:
            lines.extend(("", suggest("See all alerts", "buzz-server fleet --attention")))
        for ident in checks:
            lines.extend(("", cue(f"{ident} · {continue_check(ident)}", "progress")))
        for ident, stage in setups.items():
            lines.extend(("", str(paused(ident, stage))))
        if not data["complete"]:
            lines.extend(("", cue(coverage(data), "warning")))
            lines.extend(cue(WARNINGS[w], "warning") for w in data["warnings"])
        elif not rows:
            lines.extend(("", suggest("Ready for your first agent? I'll guide you to a reply in Buzz.",
                                      "buzz-server setup")))
        if rows:
            lines.extend(("", totals(data["summary"], shutil.get_terminal_size().columns)))
        if rows and not attention:
            for row in rows[:5]:
                if row["scope"] == "system" and (row["id"] in setups or row["id"] in checks):
                    continue
                state = ("retired" if row.get("retired") else "on hold" if row["hold"]
                         else "stopped" if row["desired"] == "stopped" and row.get("setup_pending") == "unknown"
                         else "stopped by request" if row["desired"] == "stopped" else "running")
                reply = row["diagnostics"]["reply"]
                if state == "running" and row.get("setup_pending") != "unknown" and not reply["stale"]:
                    if reply["outcome"] == "signed_reply":
                        state += " · signed reply verified"
                    elif reply["outcome"] == "operator_confirmed":
                        state += " · you confirmed a reply"
                lines.append(wrap(f"  {row['id']} · {state}"))
            if data["complete"] and not setups and not checks:
                first = rows[0]
                lines.extend(("", suggest("Check one agent and its instructions", f"buzz-server status {first['id']}")))
                if first["scope"] == "system" and first["runtime_started"] and not first["diagnostics"]["reply"]["observed_at"]:
                    lines.append(suggest("Check a first reply in Buzz", f"buzz-server check {first['id']}"))
                if len(rows) == 1 and first["runtime_started"]:
                    lines.append(suggest("Take this agent offline", f"buzz-server stop {first['id']}"))
    if not data["complete"]:
        lines.extend(("", suggest("See the entries I could read", "buzz-server fleet")))
    elif rows:
        lines.extend(("", suggest("See all agents", "buzz-server list"), suggest("Add another agent", "buzz-server setup")))
    return "\n".join(lines)


def stamp(epoch):
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%d %H:%M UTC")


def signal(entry, now, *, detail=False):
    when = entry["observed_at"]
    outcome = entry["outcome"].replace("_", " ")
    if not when:
        return outcome
    age = max(0, now - when)
    if detail:
        elapsed = stamp(when)
    elif age < 60:
        elapsed = "just now"
    elif age < 3600:
        elapsed = f"{age // 60}m ago"
    elif age < 86400:
        elapsed = f"{age // 3600}h ago"
    else:
        elapsed = f"{age // 86400}d ago"
    if entry["stale"]:
        elapsed += ", stale"
    return f"{outcome} ({elapsed})"


def next_step(row):
    reasons = row["reasons"]
    ident = row["id"]
    if row["error"] == "limits_incomplete":
        return f"Finish changing limits with\n  buzz-server limits set {ident} --resume"
    if "adoption" in reasons:
        return f"Read the private receipt with\n  buzz-server adopt status {ident}"
    if "recovery" in reasons:
        return f"Read the private receipt with\n  buzz-server recover status {ident}"
    if "setup_incomplete" in reasons:
        return "I couldn't confirm the saved setup. Check the private records before retrying."
    if row["error"] == "account_incomplete":
        return "Check the original create or delete command before retrying."
    if row["error"] == "deployment_incomplete":
        return "Review the interrupted worker or prompt command before retrying."
    if row["error"] == "iron_incomplete":
        return f"Finish with\n  buzz-server iron connect {ident} --resume"
    if row["error"] == "hold_unverified":
        return f"Check hold progress with\n  buzz-server status {ident}"
    if row["error"]:
        return "Check private state, permissions and the service manager locally."
    if "stop_mismatch" in reasons or "stop_unverified" in reasons:
        return f"Retry the stop\n  buzz-server stop {ident}"
    if row.get("senders_pending"):
        return f"Finish the approved sender change with\n  buzz-server senders {ident}"
    if "resource_limits" in reasons:
        return f"Check this worker's limits with\n  buzz-server limits show {ident}"
    if "authorization_failed" in reasons or "login_due" in reasons or "login_past" in reasons:
        if row["iron"]:
            return "Check provider access on the Iron proxy host. Keep direct egress blocked."
        step = f"To renew when idle, stop first\n  buzz-server stop {ident}"
        if row["harness"] == "pi":
            step += f"\nFor a custom endpoint\n  buzz-server inference connect {ident}"
        return step + f"\nFor native sign-in\n  buzz-server inference configure {ident}"
    if "shared_uid" in reasons:
        return "Check the Linux account assignment with the host administrator."
    if reasons:
        return f"Inspect with\n  buzz-server status {ident}"
    return None


def detail(row, data, *, verbose=False, pending=False):
    version = row["versions"]
    tri = {None: "unknown", True: "yes", False: "no"}
    login = row["login"]
    lines = [
        f"Requested {row['desired'] or 'unknown'}   Autostart {tri[row['autostart']]}   "
        f"Local runtime started {tri[row['runtime_started']]}",
        f"Worker ({row['worker_owner']})   selected {version['worker'] or 'unknown'}   "
        f"running {version['running_worker'] or 'unknown'}",
        f"Buzz {version['buzz'] or 'unknown'}   Harness {version['harness'] or 'unknown'} ({row['harness_owner']})",
    ]
    if row["scope"] == "user":
        lines.append("Shares your operator login and its file access.")
    elif row["uid"] is not None:
        lines.append(f"Dedicated login {row['account']} (UID {row['uid']}). Other processes with this UID share access.")
    if row["tool_permissions"]:
        lines.append("Pi is configured for unattended shell and file access as this account.")
    if row["iron"]:
        lines.extend(iron.describe(row["iron"]))
    for stage, value in row["diagnostics"].items():
        if stage == "reply":
            if verbose and value["observed_at"]:
                from .first_reply import last_check
                lines.append(last_check(value, previous=pending))
                if row["runtime_started"] and row["priority"] == "running" and not pending:
                    lines.append(f"Optional thread check\n  buzz-server check {row['id']}")
                continue
            if pending or value["stale"]:
                continue
        lines.append(f"{stage.capitalize():<10} {signal(value, data['as_of'], detail=True)}")
    if row["startup"] and row["startup"]["failure_stage"]:
        lines.append("Startup    " + row["startup"]["failure_stage"].replace("_", " "))
    if login["deadline"] is not None:
        lines.append(f"Login      {stamp(login['deadline'])} ({login['status']}, operator reminder)")
    else:
        lines.append("Login      deadline unknown")
    return lines


def render(data, *, verbose=False):
    from .first_reply import continue_check
    from .terminal import cue, paint, wrap
    width = min(92, max(36, shutil.get_terminal_size().columns)) if sys.stdout.isatty() else 80
    tones = {"now": "1;31", "check": "1;33", "soon": "1;36", "running": "1;32", "stopped": "1"}
    counts = data["summary"]
    total = sum(counts.values())
    until = date.fromisoformat(data["through"]).strftime("%a %Y-%m-%d")
    header = f"Fleet   {total} agent{'s' if total != 1 else ''}   through {until} UTC   CLI {data['cli_version']}"
    lines = [cue(header, "heading", width=width)]
    if total and not data["detail"]:
        lines.append(totals(counts, width))
    if not data["complete"]:
        lines.append(cue(coverage(data), "warning", width=width))
    lines.extend(cue(WARNINGS[warning], "warning", width=width) for warning in data["warnings"])
    if not data["agents"] and data["complete"]:
        lines.append("No current alerts or login reminders in this window." if total else
                     "Create your first agent with\n  buzz-server setup")
    previous = None
    mixed_stops = any(r.get("setup_pending") or r["hold"]
                      for r in data["agents"] if r["priority"] == "stopped")
    for row in data["agents"]:
        group = row["priority"]
        if group != previous:
            title = "Stopped" if group == "stopped" and mixed_stops else GROUPS[group]
            lines.extend(("", paint(title, tones[group])))
            previous = group
        name = config.HARNESS_NAMES.get(row["harness"], "unknown harness")
        descriptor = f"  {row['id']}   {name}   {row['scope']}   {row['service'] or 'unknown'}"
        lines.append(cue(descriptor, "heading", width=width))
        setup = data.get("setups", {}).get(row["id"]) if row["scope"] == "system" else None
        pending = row["scope"] == "system" and row["id"] in data.get("checks", ())
        tone = {"now": "error", "soon": "progress"}.get(group, "warning")
        for reason in row["reasons"]:
            if reason != "setup_incomplete" and not (setup and reason == "account_incomplete"):
                lines.append(textwrap.indent(cue(REASONS[reason], tone, width=width - 4), "    "))
        notes = []
        if setup:
            notes.append(continuation(row["id"], setup))
        elif row.get("setup_pending") == "unknown" and "setup_incomplete" not in row["reasons"]:
            notes.append("Setup details unreadable. Check private state before continuing.")
        elif group == "stopped" and mixed_stops and not row["hold"]:
            notes.append("Stopped by request.")
        if pending:
            notes.append(continue_check(row["id"]))
        if not setup and (step := next_step(row)):
            notes.append(step)
        if row.get("retired"):
            notes.append("Retired on this host. No managed restart or release. Private data and access remain.")
        elif row["hold"]:
            notes.append("On hold. Managed restarts blocked. External access remains.")
            if data["detail"] and not {"recovery", "adoption"}.intersection(row["reasons"]):
                notes.append(f"Restore stopped with\n  buzz-server release {row['id']}")
        if data["detail"] or verbose:
            notes.extend(detail(row, data, verbose=verbose, pending=pending))
        else:
            if row["service"] == "active":
                diag = row["diagnostics"]
                report = "Relay " + signal(diag["relay"], data["as_of"])
                if not pending and not diag["reply"]["stale"]:
                    report += "   Reply " + signal(diag["reply"], data["as_of"])
                notes.append(report)
            if row["login"]["deadline"] is not None:
                notes.append(f"Operator login reminder {stamp(row['login']['deadline'])}")
        for note in notes:
            lines.append(wrap(textwrap.indent(note, "    "), width=width))
    if data["agents"]:
        lines.extend(("", wrap("Local snapshot only. No login or reply tested.", width=width)))
        if not data["detail"]:
            lines.append(f"For details on one agent, try\n  buzz-server fleet {data['agents'][0]['id']}")
    return "\n".join(lines)
