"""Preview, send and schedule a private outbound monitor."""
from contextlib import nullcontext
import shutil
import sys
import textwrap
import time

from . import monitor_config as config, monitor_events as events, monitor_signals as signals
from . import monitor_timer as timer, monitor_transport as transport
from .errors import Error
from .storage import Store, agent_id


def register(commands, parser):
    group = commands.add_parser("monitor", help="Preview alerts, send heartbeats and watch for missed checks",
                                description="Share selected fleet signals with Uptime Kuma Push and incident webhooks.",
                                examples=(("Configure and preview locally", "buzz-server monitor setup"),
                                          ("Inspect outgoing fields without sending", "buzz-server --json monitor preview")))
    sub = group.add_subparsers(dest="action", parser_class=parser)
    setup = sub.add_parser("setup", help="Choose public aliases and private URLs, then preview offline",
                           description="Run without flags for guided setup. No requests are sent.",
                           examples=(("Example with public aliases",
                                      "buzz-server monitor setup --host east --agent assistant=helper --kuma --webhook"),))
    setup.add_argument("--host", metavar="ALIAS", help="Public name unique to this host")
    setup.add_argument("--agent", action="append", default=[], metavar="ID=ALIAS",
                       help="Map a local ID to a public alias. Repeat for up to 24 agents.")
    for kind, label in (("kuma", "Uptime Kuma Push"), ("webhook", "incident webhook")):
        choice = setup.add_mutually_exclusive_group()
        choice.add_argument("--" + kind, action="store_true", help=f"Prompt privately for the {label} URL")
        choice.add_argument("--" + kind + "-file", metavar="FILE", help=f"Read the {label} URL from a mode 0600 file")
    setup.add_argument("--replace", action="store_true", help="Replace changed settings and reset incident history")
    sub.add_parser("preview", help="See the next heartbeat and due webhook events without sending or saving them")
    sub.add_parser("send", help="Check once now and send to the approved destinations")
    sub.add_parser("status", help="See timer, last scan, heartbeat and delivery backlog without sending")
    enable = sub.add_parser("enable", help="Send every minute with the operator's systemd user timer")
    enable.add_argument("--session", action="store_true", help="Allow a trial without confirmed linger. May stop at logout.")
    sub.add_parser("disable", help="Stop and remove the owned timer and service, retaining settings")
    login = sub.add_parser("login", help="Record the result of your own provider check, without credentials",
                           description="Save your observation for 15 minutes. Does not attempt a login or contact the provider.")
    login.add_argument("id", type=agent_id)
    login.add_argument("result", choices=(*signals.LOGIN_RESULTS, "clear"))


def plan(args, doc):
    settings = doc["settings"]
    try:
        with transport.deadline(12):
            samples = signals.scan(args, settings["agents"])
    except transport.Deadline:
        samples = signals.timed_out(settings["agents"])
    now = int(time.time())
    if samples[0]["observed_at"] > now:
        samples = signals.timed_out(settings["agents"])
        now = samples[0]["observed_at"]
    if events.clock_regressed(doc["history"], now) or doc["last"]["scan"] > now:
        samples[0] = {**samples[0], "status": "critical", "reason": "coverage_stale"}
    history, due = events.plan(settings["host"], samples, doc["history"], now,
                               webhook=bool(settings["webhook"]))
    pending = events.unresolved(history)
    heartbeat = None
    if settings["kuma"]:
        issues = [s for s in samples if events.alert(s)]
        issues.sort(key=lambda s: s["status"] != "critical")
        reason = issues[0]["reason"] if issues else "incident_unresolved" if pending else "no_alerts"
        heartbeat = {"status": "down" if pending or issues else "up", "msg": reason}
    return history, {"action": args.action, "host": settings["host"], "planned_at": now, "signals": samples,
                     "kuma": heartbeat, "webhook": due if settings["webhook"] else None,
                     "incidents": events.summary(history),
                     "open_signals": [{"agent": agent, "signal": key} for agent, key in pending]}


def send(root, doc, history, report):
    last = doc["last"]
    settings = doc["settings"]
    doc["history"] = history
    collector = report["signals"][0]
    last.update(scan=collector["observed_at"], coverage=collector["reason"], complete=False, failed=False)
    # Persist the IDs before any request. A crash after delivery can only
    # repeat the same ID. Receivers can deduplicate that ambiguous outcome.
    config.save(root, doc)
    if report["kuma"]:
        if transport.deliver(settings["kuma"], "kuma", report["kuma"]):
            last["heartbeat"] = int(time.time())
        else:
            last["failed"] = True
        config.save(root, doc)
    for event in report["webhook"] or ():
        success = transport.deliver(settings["webhook"], "webhook", event)
        # A retry may have become due between the scan and planning. Even
        # if the clock steps back in flight, that delivery was already due.
        events.settle(history, event, success, max(report["planned_at"], int(time.time())))
        last["failed"] |= not success
        config.save(root, doc)
    last["complete"] = True
    config.save(root, doc)
    report["incidents"] = events.summary(history)
    if last["failed"]:
        raise Error("monitor_delivery", "One or more destinations did not acknowledge delivery. Check monitor status, "
                    "the receiver, HTTPS trust and private URLs. Keep the previous checker running.")
    return report


def status(args, store, doc):
    last = doc["last"]
    settings = doc["settings"]
    age = int(time.time()) - last["scan"]
    if not last["scan"]:
        state = "never"
    elif not 0 <= age <= 150:
        state = "stale"
    elif not last["complete"]:
        state = "incomplete"
    elif last["failed"]:
        state = "delivery_failed"
    elif last["coverage"] != "coverage_complete":
        state = last["coverage"]
    else:
        state = "recent"
    return {"action": "status", "host": settings["host"], "timer": timer.status(store, args.unit_dir),
            "collector": state, "last": last, "kuma": bool(settings["kuma"]), "webhook": bool(settings["webhook"]),
            "incidents": events.summary(doc["history"])}


def execute(args):
    if args.action == "login":
        return {"action": "login", **signals.record_login(args)}
    if args.action == "setup":
        return plan(args, config.setup(args))[1]
    try:
        store = Store(args.state_dir, create=False)
    except FileNotFoundError:
        raise Error("monitor_missing", "No monitoring settings here. Start with buzz-server monitor setup.") from None
    root = store.root
    if args.action in ("enable", "disable"):
        with config.lock(root):
            if args.action == "enable":
                plan(args, config.load(root))
            return {"action": args.action, "timer": timer.change(
                store, args.unit_dir, args.action == "enable", getattr(args, "session", False))}
    with config.lock(root) if args.action == "send" else nullcontext():
        doc = config.load(root)
        if args.action in (None, "status"):
            return status(args, store, doc)
        history, report = plan(args, doc)
        if args.action == "send":
            return send(root, doc, history, report)
        return report


TIMER = {"active": "every minute, linger confirmed", "session": "every minute, may stop at logout",
         "inactive": "installed but inactive or disabled", "absent": "off", "unverified": "could not verify"}
STATE = {"never": "no runs yet", "stale": "stale or clock changed", "incomplete": "in progress or interrupted",
         "delivery_failed": "delivery failed", "recent": "recent, scan complete",
         "coverage_partial": "partial coverage", "coverage_missing": "missing coverage", "coverage_stale": "stale scan"}


def stamp(value):
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(value)) if value else "never"


def render(data):
    from .terminal import cue, paint, wrap
    terminal = sys.stdout.isatty()
    width = min(92, max(36, shutil.get_terminal_size().columns)) if terminal else 80

    action = data["action"]
    if action == "login":
        value = "cleared" if data["result"] == "clear" else data["result"]
        return cue(f"{data['id']} · Login observation {value}.\nCheck the effect with\n  buzz-server monitor preview",
                   "heading", width=width)
    if action == "disable":
        return cue("Monitoring timer removed. Settings and incident history kept.\n"
                   "Confirm your previous checker is still reporting.", "heading", width=width)
    if action == "enable":
        return cue(f"Monitoring {TIMER[data['timer']]}.\nBefore signing off, confirm a heartbeat "
                   "at your receiver and check\n  buzz-server monitor status", "heading", width=width)

    lines = []
    if action == "status":
        lines += [cue(data["host"], "heading", width=width),
                  cue(f"Collector      {STATE[data['collector']]}",
                      "ready" if data["collector"] == "recent" else "warning", width=width),
                  wrap(f"Timer          {TIMER[data['timer']]}", width=width),
                  f"Last scan      {stamp(data['last']['scan'])}"]
        if data["last"]["coverage"] and data["collector"] in ("delivery_failed", "stale"):
            lines.append("Coverage       " + signals.REASONS[data["last"]["coverage"]])
        if data["kuma"]:
            lines.append(f"Kuma accepted  {stamp(data['last']['heartbeat'])}")
    else:
        sent = action == "send"
        heading = "Check complete" if sent else "Preview only · nothing sent"
        lines.append(cue(f"{data['host']} · {heading}", "heading", width=width))
        lines.append(stamp(data['signals'][0]['observed_at']))
        tones = {"ok": "1;32", "warning": "1;33", "critical": "1;31", "unknown": "1;36", "unsupported": "2"}
        previous = ""
        for item in data["signals"]:
            if item["agent"] != previous:
                lines.append("\n" + cue(item["agent"] or "Host", "section", width=width))
                previous = item["agent"]
            state = paint(f"{item['status']:<12}", tones[item["status"]])
            reason = signals.REASONS[item["reason"]]
            if width < 62:
                lines.append(f"  {item['signal']:<10} {state}")
                lines.append(textwrap.fill(reason, width, initial_indent="    ", subsequent_indent="    "))
            else:
                lines.append(f"  {item['signal']:<10} {state} {reason}")
        lines.append("")
        if push := data["kuma"]:
            lines.append(f"Kuma Push      {push['status']}  {push['msg']}")
        if data["webhook"] is not None:
            lines.append(f"Webhook v1     {len(data['webhook'])} {'sent' if sent else 'due'}")
            for event in data["webhook"]:
                lines.append(f"  {event['event']:<10} {event['agent'] or data['host']} / {event['signal']}  {event['reason']}")
    counts = data["incidents"]
    lines.append(f"Incidents      {counts['open']} open")
    if any(item["signal"] == "login" for item in data.get("open_signals", [])):
        lines.append(wrap("After checking access, update any due reminder and run\n  buzz-server monitor login ID verified", width=width))
    if any(item["signal"] == "worker" for item in data.get("open_signals", [])):
        lines.append("Inspect affected workers with\n  buzz-server fleet --attention")
    has_webhook = data["webhook"] if action == "status" else data["webhook"] is not None
    if has_webhook:
        lines.append(f"Delivery       {counts['pending']} queued · {counts['exhausted']} exhausted · {counts['deferred']} deferred")
    if counts["exhausted"] or counts["deferred"]:
        lines.append(cue("Check the webhook receiver now. Compare missed transitions with\n  buzz-server fleet",
                         "warning", width=width))
    if action in ("setup", "preview"):
        lines += ["", cue("Next steps", "section", width=width),
                  "Inspect payloads locally\n  buzz-server --json monitor preview",
                  "Try one delivery\n  buzz-server monitor send",
                  "Schedule recurring checks\n  buzz-server monitor enable"]
    elif action == "status":
        if data["collector"] != "recent" or data["timer"] != "active":
            lines.append(cue("Check the receiver and timer before relying on alerts. Try one delivery\n"
                             "  buzz-server monitor send", "warning", width=width))
        else:
            lines.append("See current signals with\n  buzz-server monitor preview")
    return "\n".join(lines)
