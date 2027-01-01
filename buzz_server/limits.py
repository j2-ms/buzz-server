"""Operator choices for a stopped, dedicated system service."""
import os
import re

from . import hold, resource_limits as resources, terminal
from .account_supervisor import AccountSystemd, conflict
from .errors import Error
from .storage import agent_id


def register(commands, parser):
    root = commands.add_parser("limits", help="Inspect or cap a dedicated worker and its children",
        description="Set optional memory, swap, CPU and task limits on one dedicated system service. "
                    "After create or adopt stage, set them before the first start. See docs/limits.md.")
    actions = root.add_subparsers(dest="limits_operation", parser_class=parser, required=True)
    show = actions.add_parser("show", help="Compare requested limits with the live cgroup, without sudo")
    show.add_argument("id", type=agent_id)
    change = actions.add_parser("set", help="Change limits while stopped, using operator sudo",
        allow_abbrev=False, description="Wait for work to finish and stop this agent first. "
        "Only the limits you name will change. Use default to remove any one limit. "
        "The agent stays stopped until the next explicit start.",
        examples=(("Example for a stopped agent", "buzz-server limits set scout --memory 1G --swap 0 --cpu 75 --tasks 64"),))
    change.add_argument("id", type=agent_id)
    change.add_argument("--memory", dest="memory_bytes", action="append", metavar="SIZE",
                        help="Memory cap in whole MiB or GiB, e.g. 512M or 1G")
    change.add_argument("--swap", dest="swap_bytes", action="append", metavar="SIZE",
                        help="Separate swap cap, e.g. 128M or 0 for none")
    change.add_argument("--cpu", dest="cpu_percent", action="append", metavar="PERCENT",
                        help="Whole percent of one CPU, 1 to 10000. 150 allows one and a half CPUs")
    change.add_argument("--tasks", action="append", metavar="COUNT", help="Processes and threads combined")
    change.add_argument("--resume", action="store_true", help="Finish the approved change after an interruption")


def selection(args, current, pending):
    values = {key: getattr(args, key) for key in resources.FILES if getattr(args, key)}
    if args.resume:
        if values or pending is None:
            raise Error("usage", "Use --resume alone to finish an interrupted limits change.")
        return pending
    if not values:
        raise Error("usage", "Choose a limit to set or remove. See buzz-server limits set --help.")
    candidate = current.copy()
    for key, options in values.items():
        if len(options) != 1:
            raise Error("usage", f"Specify the {resources.NAMES[key]} limit only once.")
        value = options[0]
        if value == "default":
            candidate.pop(key, None)
        elif key in ("memory_bytes", "swap_bytes"):
            if key == "swap_bytes" and value == "0":
                candidate[key] = 0
            elif match := re.fullmatch(r"([1-9][0-9]{0,12})(M|G)(?:iB)?", value):
                candidate[key] = int(match[1]) * resources.MIB * (1024 if match[2] == "G" else 1)
            else:
                raise Error("usage", "Use a whole size such as 512M or 1G, 0 for no swap, or default to remove a cap.")
        elif re.fullmatch(r"[1-9][0-9]{0,6}%?" if key == "cpu_percent" else r"[1-9][0-9]{0,6}", value):
            candidate[key] = int(value.removesuffix("%"))
        else:
            raise Error("usage", "Use whole positive numbers for CPU percent and task count, or default to remove a cap.")
    if not resources.valid(candidate):
        raise Error("usage", "Choose 1–10000 for CPU percent, 1–4194304 for tasks and sizes below 8 EiB.")
    if pending is not None and pending != candidate:
        incomplete(args.id)
    return candidate


def incomplete(ident):
    raise Error("limits_incomplete", "A resource limit change was interrupted. To finish it and stay stopped, run\n"
                f"  buzz-server limits set {ident} --resume")


def guard(doc):
    if "limits_pending" in doc:
        incomplete(doc["id"])


def replacement(previous, values):
    return AccountSystemd(previous.commands, worker_slot=previous.worker_slot, prompt_slot=previous.prompt_slot,
                          legacy_type=previous.legacy_type, iron=previous.iron, limits=values)


def stop_pending(manager, doc):
    """Stop the installed selection without interpreting an interruption as consent to cancel."""
    manager.deployment.guard(None)
    manager.commands.authenticate()
    previous = manager.supervisor
    selected = replacement(previous, doc["limits_pending"])
    selected.selection_for_stop(previous).stop()
    return {"id": doc["id"], "worker_stopped": True, "limits_pending": True}


def change(manager, doc, args):
    previous = manager.supervisor
    pending = doc.get("limits_pending")
    values = selection(args, previous.limits, pending)
    if doc["desired"] != "stopped":
        raise Error("stop_required", f"Wait for current work to finish, then stop this agent first\n  buzz-server stop {doc['id']}")
    manager.deployment.validate(previous)
    if os.path.lexists(previous.journal):
        conflict()
    if pending is None:
        state = previous.inspect()
        previous.require_disabled(state)
        if state["Type"] != "notify":
            raise Error("worker_upgrade_required", "This older service lacks bounded startup retries. Upgrade it first\n"
                        f"  buzz-server worker upgrade {doc['id']}")
        if values == previous.limits:
            return state, False
        if previous.root_file(manager.commands.stage_path, exact=False, missing=True):
            conflict()
    selected = replacement(previous, values)
    manager.commands.authenticate()
    if pending is None:
        # Never authorize a pre-existing stage by journaling over it after
        # a wait for sudo. replace() checks our disabled unit again.
        previous.require_disabled(previous.inspect())
        if previous.root_file(manager.commands.stage_path, exact=False, missing=True):
            conflict()
        doc["limits_pending"] = values
        manager.save(doc)
    state = selected.replace(previous)
    selected.require_disabled(state)
    del doc["limits_pending"]
    if values:
        doc["limits"] = values
    else:
        doc.pop("limits", None)
    manager.save(doc)
    manager.supervisor = selected
    return state, True


def manage(manager, doc, args):
    data = {"id": doc["id"]}
    if args.limits_operation == "set":
        state, data["changed"] = change(manager, doc, args)
    elif "limits_pending" in doc:
        # Neither side may be called installed before reconciliation.
        return {**data, "pending": doc["limits_pending"], "previous": manager.supervisor.limits,
                "next": f"buzz-server limits set {doc['id']} --resume"}
    else:
        state = hold.system_state(manager, doc) if "hold" in doc else manager.supervisor.inspect()
    return {**data, "service_state": state["ActiveState"], "resource_limits": resources.report(manager.supervisor, state)}


def display(key, value):
    if value is None:
        return "unknown"
    if value == "max":
        return "no cap"
    if key == "cpu_percent":
        return f"{value}%"
    if key.endswith("_bytes") and value:
        if value % (1024 * resources.MIB) == 0:
            return f"{value // (1024 * resources.MIB)} GiB"
        if value % resources.MIB == 0:
            return f"{value // resources.MIB} MiB"
        return f"{value} B"
    return str(value)


def summary(values):
    return ", ".join(f"{resources.NAMES[k]} {display(k, values[k])}" for k in resources.FILES if k in values) or "host defaults"


def alerts(data, *, verbose=False, show_command=True):
    report = data.get("resource_limits")
    if not report:
        return []
    lines = []
    if verbose:
        lines.append("Requested limits · " + summary(report["requested"]))
        if report["effective"]:
            lines.append("Effective ceilings · " + summary(report["effective"]))
    if report["last_exit"]:
        lines.append({"resources": "Systemd reported a resource failure. The cause is unconfirmed.",
                      "oom-kill": "Systemd reported an out-of-memory kill.",
                      "preflight": "The worker's resource check failed before launch."}[report["last_exit"]])
    if report["enforcement"] in ("unavailable", "unverified", "mismatch"):
        lines.append("Resource limits " + {"unavailable": "unavailable on this host.",
                      "unverified": "could not be confirmed.", "mismatch": "differ from the running service."}[report["enforcement"]])
    if lines and show_command:
        lines.append(f"  buzz-server limits show {data['id']}")
    return lines


def render(data, *, verbose=False):
    if "pending" in data:
        report = terminal.Report(f"{data['id']} · Interrupted change", "warning")
        report.field("Previous request", summary(data["previous"]))
        report.field("Pending request", summary(data["pending"]))
        report.step("Installation unconfirmed. Finish the change with", data["next"])
        return report
    info = data["resource_limits"]
    ident = data["id"]
    report = terminal.Report(f"{ident} · {data['service_state']}")
    if "changed" in data:
        report.line("Limits saved. The agent stays stopped." if data["changed"] else "Limits unchanged.")
    rows = []
    for key, name in resources.NAMES.items():
        requested = display(key, info["requested"][key]) if key in info["requested"] else "default"
        effective = display(key, info["effective"].get(key)) if data["service_state"] == "active" else "—"
        rows.append((name if name == "CPU" else name.capitalize(), requested, effective))
    width = max(13, max(len(requested) for _, requested, _ in rows) + 2)
    # Unlike a prose section title, these spaces align the numeric columns.
    report.line("")
    report.line(f"{'':8}{'Requested':<{width}}Effective", "section")
    for name, requested, effective in rows:
        report.line(f"{name:<8}{requested:<{width}}{effective}", literal=True)
    report.line("")
    for warning in alerts(data, show_command=False):
        report.line(warning, "warning")
    if info["enforcement"] == "verified":
        report.line("Requested limits verified for the worker and its children.", "ready")
    if info["unit"] != info["effective"] or (verbose and info["unit"]):
        report.field("Service cgroup", summary(info["unit"]))
        report.line("Parent limits can lower the effective ceiling. Capacity is shared.")
    if info["unavailable"]:
        report.field("Unavailable or unreadable", ", ".join(resources.NAMES[k] for k in info["unavailable"]))
    if info["enforcement"] in {"mismatch", "unverified", "unavailable"}:
        if data["service_state"] == "active":
            report.step("To stop this agent and disable automatic starts, run", f"buzz-server stop {ident}")
        report.line("Ask the host administrator to check cgroup v2 before starting.")
    elif data["service_state"] != "active":
        report.step("Check live limits after the next start", f"buzz-server limits show {ident}")
    if verbose:
        report.line("100% is one CPU. Tasks include threads. Swap is separate from memory.")
    return report
