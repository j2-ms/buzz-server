"""Terminal guidance and the v1 adoption result. Never render private configuration."""
from pathlib import Path

from . import config, pi, terminal
from .adoption_record import STEPS
from .adoption_reply import mention
from .recovery_cli import argument
from .storage import agent_id


def register(commands, parser):
    root = commands.add_parser("adopt", help="Move one standalone buzz-acp identity to a dedicated Pi account",
        description="Inspect the standalone worker on the source. Compare settings on the destination. Run one copy only.",
        epilog="See docs/adopt.md for transfer and exclusion.",
        examples=(("Check the original service", "buzz-server adopt inspect --help"),
                  ("Compare settings before transfer", "buzz-server adopt compare --help")))
    actions = root.add_subparsers(dest="action", required=True, parser_class=parser, metavar="STEP")

    def command(action, purpose):
        sub = actions.add_parser(action, help=purpose, description=purpose, allow_abbrev=False)
        sub.add_argument("id", type=agent_id, help="Local ID for this adoption")
        return sub

    inspect = command("inspect", "Check one running standalone buzz-acp system service on its original host")
    inspect.add_argument("--unit", metavar="NAME.service", required=True, help="Exact system service name, no patterns")
    inspect.add_argument("--expect-identity", metavar="PUBLIC_KEY", required=True, help="Independent agent hex key or npub")
    inspect.add_argument("--source", type=Path, metavar="FILE", help="Check an existing private source.json")
    inspect.add_argument("--profile", type=Path, metavar="FILE", help="Private JSON with the published name, about and avatar")
    grant = inspect.add_mutually_exclusive_group()
    grant.add_argument("--grant", type=Path, metavar="FILE", help="Original full auth tag in a private file")
    grant.add_argument("--no-grant", action="store_true", help="I independently confirmed this agent has no owner grant")
    inspect.add_argument("--prepare", type=Path, metavar="DIR", help="Write source.json and a separate review.json in a new private folder")
    compare = command("compare", "Compare the source review with independent Pi settings before transferring keys")
    compare.add_argument("--source", type=Path, metavar="FILE", required=True, help="Private review.json, never source.json or a key")
    compare.add_argument("--expect-identity", metavar="PUBLIC_KEY", required=True, help="Independent agent hex key or npub")
    compare.add_argument("--check", metavar="SHA256", required=True, help="Review checksum confirmed directly with the custodian")
    compare.add_argument("--config", type=Path, metavar="FILE", required=True, help="Your own approved Pi configuration")
    compare.add_argument("--inputs-check", metavar="SHA256", help="Separately require the approved local input set")

    for operation, purpose in (("preview", "Compare one private source with your Pi settings and check vacancy"),
                               ("stage", "Import the reviewed identity and install Pi stopped with autostart off")):
        sub = command(operation, purpose)
        sub.add_argument("--account", required=True, help="Vacant dedicated account holding ~/.buzz-server-adopt/ID/")
        sub.add_argument("--expect-identity", required=True, metavar="PUBLIC_KEY", help="Original agent public key, hex or npub")
        sub.add_argument("--channel", required=True, metavar="UUID", help="Existing test channel for both signed checks")
        sub.add_argument("--config", type=Path, required=True, help="Private Pi configuration with explicit sender policy")
        sub.add_argument("--inputs-check", metavar="SHA256", help="Require this exact set from inputs prepare or import")
        if operation == "stage":
            sub.add_argument("--trust-full-grant", action="store_true",
                             help="I trust this destination with full owner authority. Withdrawal cannot revoke the grant.")
            sub.add_argument("--approve", required=True, help="Matching preview code for this destination and prompt")
    command("status", "Read the local receipt and next step without sudo or network access")
    command("resume", "Recheck the interrupted step without repeating an uncertain start")
    abandon = command("abandon", "End an interrupted stage before Pi is ready. Keep private files and reservations.")
    abandon.add_argument("--attempt", metavar="TOKEN", help="Require this exact attempt from adopt status")
    abandon.add_argument("--transfer-retired", action="store_true",
                         help="Only while reserving. I secured or retired every transfer copy and independently "
                              "excluded the dedicated account. Release the reservation only after a vacancy check.")
    start = command("start", "Check the signed profile and start one trial with autostart off")
    start.add_argument("--source-excluded", action="store_true",
                       help="Required. I stopped the original, verified it is offline and prevented all other starts")
    start.add_argument("--access-ready", action="store_true", help="Required. I checked Pi access, model, permissions and relay admission")
    command("finish", "Verify the signed trial thread on the relay, then enable normal operation")
    command("exclude", "Stop Pi, remove its service and preserve all work for reconciliation")
    rollback = command("rollback", "Recheck destination exclusion and issue a fresh check for the original worker")
    rollback.add_argument("--destination-excluded", action="store_true",
                          help="Required. I independently fenced Pi and every copy except the original")
    command("verify-return", "Verify the original worker's fresh signed reply and retire the held Pi service")


def report(plan, *, approval=None, receipt=None, args=None, stopped=False):
    ident = plan["id"]
    step = receipt.step if receipt else "preview"
    data = {"id": ident, "step": step, "identity": plan["identity"], "account": plan["account"],
            "channel": plan["channel"], "source_harness": plan["source_harness"], "harness": "pi",
            **config.bridge_options(plan["config"]),
            "owner": plan["config"]["owner"], "sender_policy": config.sender_summary(plan["config"])}
    if receipt is None:
        data.update(approval=approval, vacant=True, reserved=False,
                    carries=["identity", "relay_url", "owner", "profile", "sender_policy"],
                    stays=["original_prompt", "working_files", "sessions", "memory", "tools", "provider_credentials"],
                    required=["pi_prompt", "fresh_pi_access", "source_exclusion", "signed_reply"])
    else:
        record = receipt.record
        data.update(receipt=str(receipt.path), attempt=receipt.attempt, destination=plan["host"], updated_at=record["updated_at"],
                    last_verified=STEPS[step])
        if step in {"trial", "returning"} and not stopped:
            check = record["trial"] if step == "trial" else record["return_check"]
            data.update(challenge=check["challenge"], request=mention(check["challenge"]))
            data["owner_command"] = (f"buzz messages send --channel {data['channel']} --mention {data['identity']} "
                                     f"--content '{data['request']}'")
        if step == "complete":
            data["reply_event"] = record["reply"]
        elif step == "returned":
            data["reply_event"] = record["return_reply"]
        if step in {"excluded", "returning", "retiring", "returned"}:
            data.update(service_removed=True, managed_restart_blocked=True, data_retained=True)
        if step in {"abandoning", "abandoned"}:
            note = record["abandonment"]
            data.update(interrupted_step=note["origin"], reserved=receipt.reserved)
            if step == "abandoned":
                data.update(service_removed=True, data_retained=True, managed_restart_blocked=receipt.reserved,
                            transfer_removed=False, original_started=False)
        if stopped:
            data["stop_requested"] = True
    if "grant_sha256" in plan:
        data.update(owner_grant={"state": "permanent", "scope": "full"}, warning=(
            "Full ownership is permanent. Other agents may treat signed messages as owner instructions. "
            "Withdrawal stops Pi but does not revoke the signed grant."))
        if receipt is None:
            data["carries"].append("full_owner_grant")
            data["required"].extend(["trust_full_grant", "owner_attestation"])
    data["next"] = next_action(data, args)
    return data


def next_action(data, args):
    ident, step = data["id"], data["step"]
    cmd = "buzz-server adopt "
    if step == "preview":
        trust = " --trust-full-grant" if "owner_grant" in data else ""
        check = f" --inputs-check {args.inputs_check}" if getattr(args, "inputs_check", None) else ""
        return ("Review the settings and Pi prompt. To install stopped, run\n"
                f"  {cmd}stage {ident} --account {data['account']} --expect-identity {data['identity']} "
                f"--channel {data['channel']} --config {argument(args.config.absolute())}{check} --approve {data['approval']}{trust}")
    if step in {"reserving", "importing", "installing"}:
        abandon = f"{cmd}abandon {ident} --attempt {data['attempt']}"
        end = (f"To end staging, keep both workers offline and check\n  buzz-server --json status {ident}\n"
               f"If stderr reports error.code adoption_active, run\n  {abandon}\n"
               f"If stdout reports data.phase ready, use the return procedure beginning with\n  {cmd}exclude {ident}\n"
               "For any other result, keep both offline and investigate."
               if step == "installing" else
               f"To end staging before Pi is ready, keep both workers offline and run\n  {abandon}")
        return ("The ID, account and Buzz key stay reserved. Restore the approved inputs and continue with\n"
                f"  {cmd}resume {ident}\n{end}\n"
                "Keep partial files. See docs/adopt.md#after-an-interruption.")
    if step == "abandoning":
        return ("Keep both workers offline. Recheck destination exclusion and finish abandoning this attempt with\n"
                f"  {cmd}abandon {ident} --attempt {data['attempt']}")
    if step == "abandoned":
        access = ("The ID, account and Buzz key stay reserved. Secure or retire any transfer and managed copies, "
                  "including grants, partial files and backups." if data["reserved"] else
                  "The unused ID, account and Buzz key reservation was released. No import was authorized.")
        return (f"{access}\nNo private files were removed. Neither worker was started. "
                "Independently exclude all destination copies before relying on the original. "
                "If uncertain, keep both offline.")
    if step == "staged" or data.get("stop_requested"):
        setup = (f"Review any trial work before retrying. Confirm Pi stopped with\n  buzz-server status {ident}"
                 if data.get("stop_requested") else f"If Pi needs setup, sign in and choose a model with\n  buzz-server inference configure {ident}")
        return (f"{setup}\nCheck model and relay access. Finish active turns. Stop the original worker, verify it is offline "
                f"and independently block restarts and other copies. Then run\n  {cmd}start {ident} --source-excluded --access-ready\n"
                f"To abandon the trial, run\n  {cmd}exclude {ident}")
    if step == "starting":
        return (f"Keep the source offline. Check\n  buzz-server status {ident}\nObserve without starting again with\n"
                f"  {cmd}resume {ident}\nIf startup failed, stop before retrying\n  buzz-server stop {ident}")
    if step in {"trial", "returning"}:
        if args is None:
            other = "the original worker" if step == "trial" else "Pi"
            return (f"Keep {other} excluded. Before sending a request, recheck the recorded step with\n"
                    f"  {cmd}resume {ident}\nIf exclusion is uncertain, keep both workers offline.")
        if step == "trial":
            first = "Keep the source offline. Pi can already answer messages."
            action = f"To verify and enable autostart, run\n  {cmd}finish {ident}\nTo roll back, run\n  {cmd}exclude {ident}"
        else:
            if args.action == "rollback":
                first = ("Keep Pi excluded. Start only the original standalone worker using its original supervisor. "
                         "If already running, leave it running.")
            else:
                first = (f"Keep Pi excluded. If the source is still offline, run this and follow only the new instructions\n"
                         f"  {cmd}rollback {ident} --destination-excluded\n"
                         "Use the command below only if the original worker is already running.")
            action = f"To verify the original worker's reply, run\n  {cmd}verify-return {ident}"
        return (f"{first}\nOn the owner's device, check the relay and send once in a new thread. "
                f"Skip this if already sent.\n  {data['owner_command']}\n"
                f"Wait for one reply containing only the code. {action}")
    if step == "complete":
        transfer = " and source.json" if "owner_grant" in data else ""
        return (f"Keep the original worker excluded. Check Pi with\n  buzz-server status {ident}\n"
                f"In {data['account']}'s home, secure or retire the transfer copy at ~/.buzz-server-adopt/{ident}/identity.key{transfer} "
                "and any backups. Keep Pi's managed key intact and the original host's key available for rollback.\n"
                f"If you need to return to the original, first run\n  {cmd}exclude {ident}")
    if step == "excluded":
        return ("Keep the source stopped. Review retained Pi work and independently prevent all destination copies "
                f"from running. If exclusion is certain, run\n  {cmd}rollback {ident} --destination-excluded")
    if step == "returned":
        return ("Keep Pi offline. Reconcile retained work privately and revoke unused access. "
                "The dedicated account, keys, sign-ins and sessions remain.")
    if step in {"enabling", "retiring"}:
        return f"Keep the other worker excluded. Recheck the interrupted step with\n  {cmd}resume {ident}"
    return f"Keep both workers offline if exclusion is uncertain. Continue with\n  {cmd}resume {ident}"


def render(data):
    step = data["step"]
    if step in {"inspect", "compare"}:
        from . import adoption_source
        return adoption_source.render(data)
    title = data.get("last_verified", "Preview passed · destination vacant · no reservation")
    if data.get("stop_requested"):
        title = "Stop requested · verify the service before retrying"
    report = terminal.Report(f"{data['id']} · {title}", "warning" if data.get("stop_requested") else "heading")
    report.line(f"Standalone {config.HARNESS_NAMES[data['source_harness']]} → Pi as {data['account']}")
    report.field("Buzz key", data["identity"], literal=True)
    if step == "preview":
        report.field("Owner", data["owner"], literal=True)
        report.field("Channel", data["channel"], literal=True)
        report.field("Senders", terminal.sender_access(data["sender_policy"]))
        report.line(f"Pi sessions by {data['session_policy']}")
        report.line(f"Automatic core memory injection {'on' if data['memory_enabled'] else 'off'}")
        report.section("What changes")
        report.line("Matched the transferred key and source record against your key, relay, owner, profile and sender policy.")
        report.line("The original prompt, files, memory, sessions, tools and credentials stay behind.")
        report.line("Pi uses your new prompt and needs fresh sign-in. The live profile check happens before startup.")
        report.line(pi.WARNING, "warning")
    if "owner_grant" in data:
        report.line(data["warning"], "warning")
        if step == "preview":
            report.line("Proceed only if you trust this host, account and Pi tools with that authority.")
    if "reply_event" in data:
        report.field("Signed reply", data["reply_event"], literal=True)
    if "receipt" in data:
        report.section("Receipt")
        report.field("Attempt", data["attempt"], literal=True)
        report.field("Destination fingerprint", data["destination"][:16], literal=True)
        report.line("Last recorded on this host. Check the service and other copies separately.")
    report.section("Next steps")
    report.line(data["next"])
    return report
