"""Operator prompts and safe, structured recovery summaries."""
from pathlib import Path
import shlex

from .recovery_deployment import add_route_options
from .recovery_record import STEPS
from .storage import agent_id
from .terminal import Report


def register(commands, parser):
    root = commands.add_parser("recover", help="Back up or move a dedicated Pi agent, one host at a time",
        description="Run locally on each host. You handle encrypted transfer, host fencing and fresh sign-ins.",
        epilog="Capture the source or use your existing configuration. See docs/recover.md.",
        examples=(("Capture a private copy on the source", "buzz-server recover capture scout --output review"),))
    actions = root.add_subparsers(dest="action", required=True, parser_class=parser, metavar="STEP")

    def command(name, help_text):
        sub = actions.add_parser(name, help=help_text, description=help_text)
        sub.add_argument("id", type=agent_id, help="Keep the original agent ID on both hosts")
        return sub

    check = command("check", "Check destination readiness and account vacancy with sudo before downtime")
    check.add_argument("--account", required=True, help="Existing dedicated account on this host")
    capture = command("capture", "Save the current Pi configuration and fallback prompt for private operator review")
    capture.add_argument("--output", required=True, type=Path, help="New private directory under a trusted parent")
    for name, purpose in (("preview", "Check source coverage with operator sudo, without stopping the agent"),
                          ("backup", "Stop and hold the source, then write two private backups")):
        sub = command(name, purpose)
        sub.add_argument("--config", type=Path, required=True, help="Reviewed private config referencing the fallback prompt")
        sub.add_argument("--approved-prompt", type=Path, help="Original operator file for an active approved snapshot")
        if name == "backup":
            sub.add_argument("--approve", required=True, help="Code from the matching source preview")
    for name, purpose in (("rehearse", "Check both backups offline on a clean host without installing a service"),
                          ("restore", "Install the verified Pi agent stopped with autostart off")):
        sub = command(name, purpose)
        sub.add_argument("--account", required=True, help="Existing dedicated account on this host")
        sub.add_argument("--backup", type=Path, required=True, help="Private operator.json from the source")
        if name == "restore":
            sub.add_argument("--approve", required=True, help="Code from rehearsal on this destination")
            add_route_options(sub)
        else:
            sub.add_argument("--check", required=True, help="Check code from the trusted source receipt")
    command("status", "Read the private receipt and next action without sudo or network access")
    command("resume", "Reconcile an interrupted action without replaying an uncertain start")
    start = command("start", "Start a trial with autostart off after fencing all other copies")
    side = start.add_mutually_exclusive_group(required=True)
    side.add_argument("--source-excluded", action="store_true", help="The source and all other copies cannot run")
    side.add_argument("--destination-excluded", action="store_true", help="After rollback, the destination and all copies cannot run")
    start.add_argument("--access-ready", action="store_true",
                       help="I verified provider and model setup and any required proxy authorization and egress controls")
    start.add_argument("--accept-trial-state", metavar="CODE",
                       help="Retry only after reviewing changed sessions or work from a previous trial")
    finish = command("finish", "Read back a fresh signed thread and enable autostart only after verification")
    finish.add_argument("--events", type=Path, help="Check a private signed [mention, reply] JSON pair instead of querying the relay")
    command("exclude", "Stop and hold the destination, then write private evidence for rollback")
    retire = command("retire", "End the rollback window and permanently retire the held copy")
    retire.add_argument("--proof", type=Path, required=True, help="Authenticated complete.json from the active host")
    retire.add_argument("--confirm-complete", required=True, action="store_true",
                        help="I verified the other host completed recovery and no longer need this rollback path")
    rollback = command("rollback", "Restore the source stopped, after excluding the destination")
    rollback.add_argument("--proof", type=Path, required=True, help="Authenticated excluded.json from the destination")
    rollback.add_argument("--destination-excluded", required=True, action="store_true",
                          help="I excluded the destination and all other copies, including snapshots")
    offline = command("return", "Return the source stopped after a backup that stayed offline")
    offline.add_argument("--never-transferred", required=True, action="store_true",
                         help="I verified no copy left the source or was restored, and the backup is secured offline")


def argument(path):
    return shlex.quote(str(path)) if str(path).isprintable() else "FILE"


def report(backup, *, receipt=None, step=None, approval=None, account=None, args=None):
    ident = backup["id"]
    if receipt:
        step = receipt.step
        account = receipt.record["account"]
    protected = backup["iron_required"]
    data = {"id": ident, "identity": backup["identity"], "harness": "pi", "step": step,
            "iron_required": protected, "approved_snapshot": backup["snapshot"] is not None,
            "state": {key: backup["data"][key] for key in ("files", "bytes", "sessions")}}
    if "limits" in backup:
        data["requested_limits"] = backup["limits"]
    if approval:
        data["approval"] = approval
    if account:
        data["account"] = account
    if receipt:
        record = receipt.record
        data.update(role=record["role"], attempt=record["attempt"], last_verified=STEPS[step],
                    updated_at=record["updated_at"], receipt=str(receipt.folder / "receipt.json"))
        if step == "saved":
            data.update(operator_backup=str(receipt.folder / "operator.json"), check=record["backup"][:24],
                        agent_backup="~/.buzz-server-recovery/" + record["attempt"])
        if step == "excluded":
            data["proof"] = str(receipt.folder / "excluded.json")
        if step == "trial":
            data.update(challenge=record["trial"]["challenge"], invocation=record["trial"]["invocation"])
        if step == "complete":
            data["reply_event"] = record["reply"]
            data["proof"] = str(receipt.folder / "complete.json")
    data["next"] = next_action(data, args)
    return data


def next_action(data, args=None):
    step, ident = data["step"], data["id"]
    cmd = "buzz-server recover "
    if step == "preview":
        option = " --approved-prompt " + argument(args.approved_prompt) if data["approved_snapshot"] else ""
        return (f"Finish active turns. To stop and hold this source, run\n"
                f"  {cmd}backup {ident} --config {argument(args.config)}{option} --approve {data['approval']}")
    if step == "saved":
        return ("Keep the source excluded. Transfer the two backups separately over authenticated encrypted channels.\n"
                f"On the clean host, run\n  {cmd}rehearse {ident} --account ACCOUNT --backup operator.json --check {data['check']}\n"
                f"After successful cutover, see how to close the rollback window\n  {cmd}retire --help")
    if step == "rehearsed":
        route = (" --proxy URL --destination HOST --ca FILE --egress-restricted --iron-authorized"
                 if data["iron_required"] else "")
        return (f"To install stopped, run\n  {cmd}restore {ident} --account {data['account']} "
                f"--backup {argument(args.backup)} --approve {data['approval']}{route}")
    if step in ("restored", "rolled_back"):
        other = "source" if step == "restored" else "destination"
        setup = ("Check fresh Iron authorization and direct egress restrictions. Keep provider credentials on Iron."
                 if data["iron_required"] else f"Check Pi access and model selection with\n  buzz-server inference configure {ident}")
        return (f"{setup}\nAfter excluding the {other} and all other copies, run\n"
                f"  {cmd}start {ident} --{other}-excluded --access-ready")
    if step == "starting":
        return (f"Check the service\n  buzz-server status {ident}\n"
                f"To observe without starting again, run\n  {cmd}resume {ident}\n"
                f"If startup failed, stop before retrying recover start\n  buzz-server stop {ident}")
    if step == "trial":
        route = (f"\nAfter matching the fresh request in Iron, run\n  buzz-server iron verify {ident} --confirm {data['invocation']}"
                 if data["iron_required"] else "")
        return (f"As the owner, mention only this agent in Buzz and send\n  Reply in this thread with only this code {data['challenge']}\n"
                f"Wait for the reply.{route}\nTo check the signed thread and enable autostart, run\n  {cmd}finish {ident}")
    if step == "excluded":
        return (f"Keep the destination fenced. Send excluded.json back privately. On the source, run\n"
                f"  {cmd}rollback {ident} --proof excluded.json --destination-excluded")
    if step == "complete":
        return ("Keep the other host fenced. When the rollback window closes, return complete.json privately.\n"
                f"On the held host, run\n  {cmd}retire {ident} --proof complete.json --confirm-complete")
    if step == "retired":
        return ("Keep this copy offline. Secure retained keys, sessions and backups and review external access.\n"
                f"To remove it from management while retaining private data, run\n  buzz-server delete {ident}")
    if step == "returned":
        return f"Keep all backups offline. When ready, run\n  buzz-server start {ident}"
    return f"Keep both copies offline. Continue the interrupted step with\n  {cmd}resume {ident}"


def render(data):
    ident, step = data["id"], data["step"]
    if step == "checked":
        return (f"{ident} · Destination available under {data['account']} · Pi prerequisites checked\n"
                "No reservation made. Keep this account empty. Check transfer, fencing and rollback access.\n"
                f"On the source, run\n  buzz-server recover capture {ident} --output review")
    if step == "captured":
        return (f"{ident} · Review the private config.json and prompt.txt before approving them.\n"
                f"Next, run\n  {data['next']}")
    title = data.get("last_verified") or {"preview": "Ready for backup · no downtime yet",
                                        "rehearsed": "Rehearsal passed · nothing installed"}[step]
    counts = data["state"]
    details = ["Pi", "Iron required" if data["iron_required"] else "direct provider setup",
               "approved snapshot" if data["approved_snapshot"] else "configured prompt"]
    report = Report(f"{ident} · {title}")
    report.line(" · ".join(details))
    report.field("Buzz key", data["identity"], literal=True)
    report.line(f"{counts['files']:,} files · {counts['sessions']:,} Pi sessions · {counts['bytes']:,} bytes")
    if "requested_limits" in data:
        from .limits import summary
        report.field("Requested limits", summary(data["requested_limits"]))
    if step == "preview":
        report.section("Backup contents")
        report.line("Includes the Buzz identity, configuration, visible work and supported Pi sessions.")
        report.line("Excludes hidden work, sign-ins, settings, extensions and other harness state.")
        report.line("Review work and sessions for secrets. Backup stops the agent and blocks managed restarts.", "warning")
    if step == "saved":
        report.section("Backups")
        report.field("Operator", argument(data["operator_backup"]), literal=True)
        report.field("Agent", data["agent_backup"], literal=True)
        report.line("Keep identity.key under the dedicated account. Both backups are private and unencrypted.", "warning")
    if step == "excluded":
        report.field("Proof", argument(data["proof"]), literal=True)
        report.line("The account, keys, sessions, work and external access remain.")
    if step == "complete":
        report.field("Signed reply", data["reply_event"], literal=True)
        report.field("Proof", argument(data["proof"]), literal=True)
    if "receipt" in data:
        report.line(f"Last recorded on this {data['role']}. Check live state separately with\n  buzz-server status {ident}")
    report.section("Next steps")
    report.line(data["next"])
    return report
