"""Guide a private Pi input review before any operator or agent state exists."""
import json
from shlex import quote
from urllib.parse import urlsplit

from . import config, inputs, terminal
from .storage import agent_id


def register(commands, parser):
    cmd = commands.add_parser("inputs", help="Prepare and check private Pi files offline",
                              description="Review the instructions and public settings for create or adopt. "
                              "No signing keys, provider credentials, sudo or network access.")
    actions = cmd.add_subparsers(dest="inputs_operation", required=True, parser_class=parser)
    prepare = actions.add_parser("prepare", allow_abbrev=False, help="Prepare a new private directory",
                                 description="Run inputs prepare scout for a guided review in a private terminal. "
                                 "Use --json with explicit file and relay options for automation. "
                                 "Supply file paths only. Never paste a prompt or a signing key.")
    prepare.add_argument("id", type=agent_id)
    prepare.add_argument("--for", choices=("create", "adopt"), dest="purpose", help="Intended operation (default create)")
    prepare.add_argument("--output", metavar="DIR", help="New directory (default ID-inputs)")
    group = prepare.add_mutually_exclusive_group()
    group.add_argument("--prompt", metavar="FILE", help="Approved private UTF-8 file, mode 0600")
    group.add_argument("--repository", metavar="DIR", help="Local clone of the approved instructions")
    prepare.add_argument("--branch", help="Local branch at the approved commit")
    prepare.add_argument("--commit", help="Full approved Git commit ID")
    prepare.add_argument("--file", action="append", default=[], help="Git path, repeat in approved order")
    prepare.add_argument("--add", action="append", default=[], metavar="FILE", help="Private addition, repeat in order")
    prepare.add_argument("--prompt-sha256", metavar="SHA256", help="Require this digest of the assembled bytes")
    prepare.add_argument("--relay", help="Community wss:// URL without credentials")
    prepare.add_argument("--owner", help="Owner's public key (npub or lowercase hex)")
    prepare.add_argument("--name", help="Public display name (default ID)")
    prepare.add_argument("--about", help="Public description (default empty)")
    prepare.add_argument("--avatar", help="Public HTTPS image URL (default empty)")
    prepare.add_argument("--senders", choices=config.SENDER_MODES, help="Who can message (default owner-only)")
    prepare.add_argument("--allowlist", metavar="FILE", help="Private file of public keys, one per line")
    prepare.add_argument("--sessions", choices=("channel", "thread"), help="Conversation scope (default channel)")
    prepare.add_argument("--memory", choices=("on", "off"), help="Automatic memory (default on)")
    for action, label in (("verify", "Check a prepared directory"), ("export", "Write a single private transfer file"),
                          ("import", "Check a transfer file and create local paths")):
        cmd = actions.add_parser(action, allow_abbrev=False, help=label, description=label + ". "
                                 "Compare SHA-256 over an independent, trusted channel.")
        cmd.add_argument("source", metavar="FILE" if action == "import" else "DIR")
        cmd.add_argument("--check", required=action == "import", metavar="SHA256",
                         help="Require the approved set digest")
        if action != "verify":
            cmd.add_argument("--output", required=True, metavar="DIR" if action == "import" else "FILE",
                             help="New name only. Keep the result private.")


def choice(label, options):
    while True:
        value = terminal.ask(f"{label} ({' / '.join(options)}, Enter for {options[0]})").strip()
        if not value or value in options:
            return value or None
        terminal.say("Choose one of the listed values.", kind="warning")


def guide(args):
    terminal.say(f"Prepare private Pi inputs for {args.id}", kind="heading")
    terminal.say("You'll review the public settings before saving. Enter paths to private files, "
                 "never their contents. This step won't reserve an account or contact Buzz.")
    if not args.purpose:
        args.purpose = choice("Next operation", ("create", "adopt")) or "create"
    adopting = args.purpose == "adopt"
    inputs.require(not adopting or args.senders != "selected",
                   "Adoption must preserve the original sender policy. Review a tighter policy after adoption.")
    if not args.prompt and not args.repository:
        source = choice("Read instructions from", ("file", "git"))
        if source == "git":
            args.repository = terminal.ask("Local clone directory", hidden=True)
        else:
            args.prompt = terminal.ask("Approved private file (path hidden)", hidden=True)
    if args.repository:
        args.branch = args.branch or terminal.ask("Local branch")
        args.commit = args.commit or terminal.ask("Full approved commit ID")
        if not args.file:
            args.file.append(terminal.ask("First file inside the clone"))
            while name := terminal.ask("Another Git file or Enter to continue"):
                args.file.append(name)
    if not args.add:
        while name := terminal.ask("Private addition (path hidden) or Enter to continue", hidden=True):
            args.add.append(name)
    if not args.relay:
        args.relay = terminal._relay()
    if not args.owner:
        args.owner = terminal._public_key(approved_owner=True)
    if args.name is None:
        args.name = terminal.ask(f"Public name (Enter for {args.id})").strip() or None
    if args.about is None:
        args.about = terminal.ask("Public description or Enter for none") or None
    if args.avatar is None:
        args.avatar = terminal.ask("Public HTTPS avatar URL or Enter for none") or None
    if args.senders is None:
        terminal.say("Owner-only and allowlist also accept agents with the same verified owner.")
        if adopting:
            terminal.say("Match the original worker's policy. You can tighten access after adoption.")
        else:
            terminal.say("Choose selected to allow just the owner and any keys you list.")
        modes = tuple(mode for mode in config.SENDER_MODES if not adopting or mode != "selected")
        args.senders = choice("Who may message the agent?", modes)
    if args.senders == "allowlist" and not args.allowlist:
        args.allowlist = terminal.ask("Private list of public keys (path hidden)", hidden=True)
    if args.senders == "selected" and not args.allowlist:
        args.allowlist = terminal.ask("Private list of other keys or Enter for just the owner", hidden=True) or None
    if args.sessions is None:
        terminal.say("A channel shares context across threads. Choose thread to keep them separate.")
        args.sessions = choice("Conversation scope", ("channel", "thread"))
    if args.memory is None:
        args.memory = choice("Automatic memory", ("on", "off"))
    if not args.output:
        args.output = terminal.ask("New private directory", args.id + "-inputs", hidden=True)


def report(doc, directory, action, *, output=None):
    settings, ident = doc["config"], doc["id"]
    check = inputs.checksum(inputs.encode(doc))
    prompt = doc["prompt"].encode()
    path = str(directory / inputs.CONFIG)
    if doc["purpose"] == "adopt":
        command = (f"buzz-server adopt compare {ident} --source REVIEW_FILE --check SHA256 --expect-identity PUBLIC_KEY "
                   f"--inputs-check {check} --config {quote(path)}")
    else:
        command = f"buzz-server create {ident} --account ACCOUNT --inputs-check {check} --config {quote(path)}"
    if action == "export":
        command = f"buzz-server inputs import FILE --output {ident}-inputs --check {check}"
    data = {"action": action, "id": ident, "purpose": doc["purpose"], "config_path": path,
            "profile": settings["profile"], "owner": settings["owner"], "relay_host": urlsplit(settings["relay_url"]).hostname,
            "sender_policy": config.sender_summary(settings), **config.bridge_options(settings),
            "origin": doc["origin"], "defaults": doc["defaults"], "check": check,
            "prompt_sha256": inputs.checksum(prompt), "prompt_bytes": len(prompt),
            "next": command, "unchecked": ["account", "identity", "provider", "relay", "service", "reply"]}
    if output:
        data["transfer_file"] = str(output)
    if doc["purpose"] == "adopt":
        data["unchecked"].extend(["source", "adopt_preview"])
    return data


def execute(args):
    action = args.inputs_operation
    if action == "prepare":
        guided = not args.json and terminal.interactive()
        if guided:
            guide(args)
        output = inputs.absolute(args.output or args.id + "-inputs")
        doc = inputs.prepare(args, output)
        if guided:
            preview = terminal.Report("Review before saving")
            review(preview, report(doc, output, action))
            preview.section("New directory")
            preview.line(f"  {output}", literal=True)
            terminal.say()
            terminal.say(str(preview), literal=True)
            if not terminal.confirm("Save these private files?"):
                return {"action": action, "declined": True}
        inputs.publish(doc, output)
        return report(doc, output, action)
    source = inputs.absolute(args.source)
    if action == "import":
        doc = inputs.unpack(source, args.check)
        output = inputs.absolute(args.output)
        inputs.publish(doc, output)
        return report(doc, output, action)
    doc = inputs.verify(source, args.check)
    if action == "export":
        output = inputs.absolute(args.output)
        inputs.export(doc, output)
        return report(doc, source, action, output=output)
    return report(doc, source, action)


def review(summary, data):
    def setting(key, text):
        return f"{text} ({'default' if key in data['defaults'] else 'chosen'})"

    profile = data["profile"]
    policy = data["sender_policy"]
    senders = terminal.sender_access(policy)
    about = json.dumps(profile["about"], ensure_ascii=False) if profile["about"] else "none"
    origin = data["origin"]
    prompt = "local file" if origin["kind"] == "local" else f"{origin['files']} Git file(s) at {origin['commit']}"
    summary.section(f"Pi for {data['purpose']}")
    summary.field("Agent", data["id"], literal=True)
    summary.field("Relay host", data["relay_host"], literal=True)
    summary.field("Owner", data["owner"], literal=True)
    summary.field(setting("name", "Public name"), profile["name"], literal=True)
    summary.field(setting("about", "About"), about, literal=True)
    summary.field(setting("avatar", "Avatar"), profile["avatar"] or "none", literal=True)
    summary.field("Senders", setting("sender_policy", senders))
    summary.field("Scope", setting("session_policy", data["session_policy"]))
    summary.field("Auto memory", setting("memory_enabled", "on" if data["memory_enabled"] else "off"))
    summary.section("Private instructions")
    summary.line(f"{prompt}, {origin['additions']} additions, {data['prompt_bytes']} bytes")
    summary.field("Instructions SHA-256", data["prompt_sha256"], literal=True)
    summary.field("Whole set SHA-256", data["check"], literal=True)


def render(data):
    if data.get("declined"):
        return "Stopped before saving. No files were created."
    action = data["action"]
    title = {"prepare": "Private inputs saved", "import": "Private inputs imported",
             "verify": "Private files and checksums match", "export": "Private transfer file saved"}[action]
    summary = terminal.Report(title, "success")
    summary.line("  " + data.get("transfer_file", data["config_path"]), literal=True)
    review(summary, data)
    summary.section("Next")
    summary.line("No account, identity, provider, relay, service or reply checked.")
    if action == "export":
        summary.line("Transfer the file privately. Confirm the whole-set SHA-256 separately. Replace FILE on arrival.", "warning")
    elif data["purpose"] == "adopt":
        summary.line("Replace REVIEW_FILE, SHA256 and PUBLIC_KEY with the independently confirmed values. "
                     "You still need adopt preview.")
    else:
        summary.line("Replace ACCOUNT with the existing dedicated Linux login.")
    summary.command(data["next"])
    return summary
