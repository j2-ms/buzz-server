import argparse
import copy
import contextlib
from difflib import get_close_matches
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shlex
import shutil
import sys

from . import __version__, config, release, dependencies, enrollment, pi, shared_cli, terminal
from .errors import Error
from .identity import generate, operator_public_key
from .runtime import check_harness, configure_harness, prepare
from .shared_cli import Command, NextStep, Section
from .storage import Store, agent_id, atomic, private_dir, read_json, read_private
from .supervisor import PreexistingUnit, Systemd, service_warnings


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, examples=(), **kwargs):
        super().__init__(*args, **kwargs)
        # Keep argparse's usage and options plain, including on Python 3.14+.
        self.color = False
        self.examples = [NextStep(title, literal=command) for title, command in examples]
        # Suppress the child default so a parent's --verbose survives descent.
        self.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS,
                          help="Include checks, versions and other details")

    def _check_value(self, action, value):
        # Only suggest the help for a registered command. Never quote an
        # unknown argument, include its options or try to run a correction.
        if (isinstance(action.choices, dict) and value not in action.choices
                and re.fullmatch("[a-z][a-z-]{1,24}", value)):
            matches = get_close_matches(value, action.choices, n=2, cutoff=0.78)
            if len(matches) == 1:
                raise terminal.Guidance("usage", "I didn't recognize that command.",
                                        NextStep(f"Did you mean {matches[0]}?",
                                                 literal=f"{self.prog} {matches[0]} --help"))
        return super()._check_value(action, value)

    def parse_known_args(self, args=None, namespace=None):
        # Report unknown options at the command that received them, before
        # argparse passes them back to the top-level parser.
        parsed, extras = super().parse_known_args(args, namespace)
        if extras and self.prog != "buzz-server":
            self.error("unknown arguments")
        return parsed, extras

    def error(self, message):
        # argparse includes user-supplied values in its errors. Keep only the
        # trusted command path and known parameter names.
        missing = "the following arguments are required: "
        if self.prog == "buzz-server status" and message == missing + "id":
            raise terminal.Guidance("usage", "Choose one agent by ID.",
                                    NextStep("Example", literal="buzz-server status scout"),
                                    NextStep("See all agents", literal="buzz-server list"))
        if message.startswith(missing) and message.endswith("_operation"):
            detail = "Choose an action."
        elif message.startswith(missing) and "{" not in message:
            detail = "Missing " + message.removeprefix(missing) + "."
        else:
            detail = "I couldn't match those arguments."
        raise terminal.Guidance("usage", detail, NextStep("See how to use it", literal=f"{self.prog} --help"))

    def _help(self, stream=None):
        width = max(32, shutil.get_terminal_size().columns)
        view = terminal.renderer(stream, width=width)
        if self.prog != "buzz-server":
            body = super().format_help()
            if self.examples:
                body += "\n" + view.render(Section(steps=self.examples))
            return body
        blocks = ["usage: buzz-server [OPTIONS] COMMAND ...\n"]
        for section, others in HELP:
            blocks.append(view.render(section) + terminal.wrap("  Also try " + others, width=width) + "\n")
        blocks.append(view.render(
            Section(text=("Replace scout with your ID.", "For help with a job, add --help."),
                    commands=[Command("buzz-server status --help")]),
            Section(text=("Use --verbose for details or --json before a command for scripts.",
                          "Set --state-dir and --unit-dir before the command to override paths."))))
        return "\n".join(blocks)

    def format_help(self):
        return self._help()

    def print_help(self, file=None):
        stream = sys.stdout if file is None else file
        print(self._help(stream if terminal.interactive() else None), end="", file=stream)


HELP = (
    (Section("Get started", commands=(
        Command("buzz-server setup", "Create or continue a Pi agent"),
        Command("buzz-server", "See where you left off"),
    )), "prepare, doctor, inputs, create"),
    (Section("Who can reply?", commands=(
        Command("buzz-server fleet", "See who needs attention"),
        Command("buzz-server status scout", "See active instructions and access"),
        Command("buzz-server check scout", "Verify a new reply in Buzz"),
    )), "list, show"),
    (Section("Change an agent", commands=(
        Command("buzz-server senders scout", "Review or change who can wake it"),
        Command("buzz-server stop scout", "Stop now and after reboot"),
        Command("buzz-server start scout", "Start now and after reboot"),
        Command("buzz-server restart scout", "Check the stop, then start again"),
    )), "prompt, profile, configure, delete, owner, hold, release, limits"),
    (Section("Fix a problem", commands=(
        Command("buzz-server status scout --verbose", "Inspect service and reply details"),
        Command("buzz-server inference connect scout", "Test a direct Pi connection"),
    )), "logs, diagnostics, account-plan, iron, dependencies"),
    (Section("Maintain or recover", commands=(
        Command("buzz-server update", "Install the latest stable CLI"),
    )), "version (-v), licenses, install, uninstall, worker, monitor, charter, maintain, recover, adopt, move, purge"),
)


UPDATE_OFFERS = (
    "When enabled, some commands can offer a verified update before running. "
    "Offers require terminal stdin, stdout and stderr and your consent. The first eligible command "
    "checks when due, at most once every 24 hours even if the check fails or you decline. Help and "
    "version stay offline for quick use. JSON and redirected runs skip offers to avoid interrupting "
    "scripts. An explicit update always checks, regardless of the offer preference or daily limit."
)
DOCTOR_SCOPE = "Worker startup, provider access, credentials, relay access and Buzz replies were not checked."
FIRST_REPLY_URL = "https://github.com/j2-ms/buzz-server/blob/main/docs/quickstart.md#first-reply"


def parser():
    p = Parser(prog="buzz-server", usage="buzz-server [--verbose] [--json] COMMAND ...")
    p.set_defaults(verbose=False)
    p.add_argument("-v", "--version", action="version", version=__version__,
                   help="Show the installed version offline")
    p.add_argument("--json", action="store_true", help="Versioned JSON response, including errors")
    p.add_argument("--state-dir", default=str(Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "buzz-server"))
    p.add_argument("--unit-dir", default=str(Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "systemd/user"))
    commands = p.add_subparsers(dest="operation", prog="buzz-server", parser_class=Parser)
    setup = commands.add_parser("setup", help="Create or continue a dedicated Pi agent",
                                description="Use a private terminal and a separate, existing Linux account. "
                                "Choose a direct connection to an OpenAI-compatible model, get instructions for "
                                "Iron Proxy or decide later. Approve creation, the model test and startup separately.",
                                examples=(
                                    ("Start with your agent ID and account", "buzz-server setup scout --account buzz-scout"),
                                    ("Continue an approved setup with the same ID", "buzz-server setup scout"),
                                    ("If you lost the connection during startup", "buzz-server status scout"),
                                    ("Explore Iron Proxy", "buzz-server iron --help"),
                                ))
    setup.add_argument("id", nargs="?", type=agent_id, help="Short agent ID, like scout")
    setup.add_argument("--account", help="Existing dedicated Linux login for the agent")
    setup.add_argument("--instructions", metavar="FILE", help="Private UTF-8 instructions for a new agent")
    commands.add_parser("prepare", help="Prepare host tools for Pi",
                        description="Check Node, Pi and pi-acp. Install missing tools only with approval. "
                        "This does not create accounts or start agents.",
                        examples=(("Inspect without installing", "buzz-server --json prepare"),))
    check = commands.add_parser("check", help="Check a new reply from a running dedicated agent",
                                description="Follow a test mention from your Buzz device. Check the signed thread "
                                "with your permission or record what you saw.",
                                examples=(("Start or resume a thread check", "buzz-server check scout"),))
    check.add_argument("id", type=agent_id)
    senders = commands.add_parser("senders", help="Review or change who can wake one agent",
                                  description="Change only the receiving agent's sender policy. Enter public keys "
                                  "privately and review the restart before approval. A stopped agent stays stopped.",
                                  examples=(("Review who can wake scout", "buzz-server senders scout"),
                                            ("Read the saved policy without changes", "buzz-server --json status scout")))
    senders.add_argument("id", type=agent_id, help="Receiving agent's ID")
    from . import adoption_cli, charter_cli, fleet, iron, maintenance_cli, monitor, move, recovery
    charter_cli.register(commands, Parser)
    maintenance_cli.register(commands, Parser)
    recovery.register(commands, Parser)
    adoption_cli.register(commands, Parser)
    fleet.register(commands, Parser)
    monitor.register(commands, Parser)
    iron.register(commands, Parser)
    from . import inputs_cli, limits, purge
    inputs_cli.register(commands, Parser)
    limits.register(commands, Parser)
    purge.register(commands, Parser)
    move.add_commands(commands, Parser)
    commands.add_parser("version", help="Show the embedded version offline")
    commands.add_parser("licenses", help="Read the bundled license offline",
                        description="Show the shared CLI source revision and Apache License 2.0 without a network request.")
    sub = commands.add_parser("install", help="Install this verified release artifact in a private prefix")
    sub.add_argument("--prefix", required=True)
    choice = sub.add_mutually_exclusive_group()
    choice.add_argument("--install-dependencies", action="store_true", help="Acquire missing pinned runtime tools privately")
    choice.add_argument("--skip-dependencies", action="store_true", help="Suppress optional runtime tool prompt")
    sub = commands.add_parser("update", help="Check now and apply a verified stable CLI upgrade",
                              description="Update the management CLI without restarting workers.", epilog=UPDATE_OFFERS,
                              examples=(("Check for and install a stable update now", "buzz-server update"),
                                        ("Enable offers without checking now", "buzz-server update --auto on"),
                                        ("An example that can offer an update before starting scout",
                                         "buzz-server start scout")))
    sub.add_argument("--prefix", help="Installed prefix; defaults to this installation")
    sub.add_argument("--auto", choices=("on", "off"), help="Change the interactive offer preference without checking now")
    sub = commands.add_parser("uninstall", help="Stop and remove same-account units and uninstall the CLI, retaining private data")
    sub.add_argument("--prefix", help="Installed prefix; defaults to this installation")
    doctor = commands.add_parser("doctor", allow_abbrev=False, help="Check the host or an agent's Linux account",
                                 description="Check local requirements without starting an agent. "
                                 "Only --check-access uses sudo.",
                                 examples=(("Check the shared Pi installation",
                                            "buzz-server doctor --account buzz-scout --harness pi"),))
    checks = doctor.add_mutually_exclusive_group()
    checks.add_argument("--config", help="Private agent JSON; check its configured absolute Goose path")
    checks.add_argument("--account", help="Check an existing dedicated account and system manager instead of the operator user manager")
    doctor.add_argument("--harness", choices=("pi",), help="Also verify host-installed Pi, pi-acp and Node with --account")
    doctor.add_argument("--check-access", action="store_true",
                        help="With --account NAME --harness pi, use sudo to check launcher permissions as that account")
    commands.add_parser("list", help="List managed agents and observed service state",
                        description="List managed agents and their local service state. If the inventory is incomplete, "
                        "use fleet to inspect the gaps.",
                        examples=(("See readable entries and gaps", "buzz-server fleet"),))
    agent_commands = {
        "create": "Create an agent with a new identity and leave it stopped",
        "configure": "Replace an agent's configuration, restarting it if running",
        "show": "Show an agent's identity, configuration summary and service state",
        "status": "Show an agent's requested and observed service state",
        "start": "Start now and enable automatic starts after reboot",
        "restart": "Verify the stop, then start now and enable automatic starts after reboot",
        "stop": "Stop now and turn off automatic starts after reboot",
        "hold": "Stop one agent, verify its service is gone and block starts until released",
        "release": "Restore a held agent's service, leaving it stopped",
        "logs": "Show sanitized lifecycle events",
        "delete": "Stop and remove an agent from management, retaining private data",
    }
    for op, help_text in agent_commands.items():
        detail = ""
        if op in {"stop", "restart"}:
            detail = " Wait for active work to finish first. Stopping can interrupt a reply or a tool."
            if op == "restart":
                detail += (" A stopped agent will start too. A hold blocks restart. Dedicated accounts use "
                           "operator sudo. If the stop cannot be verified, no start is requested.")
        example = ("For a guided Pi setup through the first reply", "buzz-server setup") if op == "create" else (
            "Example", f"buzz-server {op} scout" + (" --config ~/scout.json" if op == "configure" else ""))
        sub = commands.add_parser(op, help=help_text, description=help_text + "." + detail, examples=(example,))
        sub.add_argument("id", type=agent_id)
        if op in ("create", "configure"):
            sub.add_argument("--config", required=(op == "configure"), help="Private JSON configuration file; configure replaces the complete config")
        if op == "create":
            sub.add_argument("--account", help="Existing dedicated unprivileged account; authorize fixed system tools through explicit sudo")
            sub.add_argument("--harness", choices=tuple(config.HARNESS_NAMES),
                              help="Guided dedicated creation only. Defaults to host-installed Pi. Use --harness goose for bundled Goose.")
            sub.add_argument("--expect-identity", help="Require a restored dedicated agent key matching this Buzz public key")
            sub.add_argument("--inputs-check", metavar="SHA256", help="Require this exact set from inputs prepare or import")
        if op == "logs":
            sub.add_argument("--lines", type=int, default=30)
    enrollment.register(commands, Parser)
    profile = commands.add_parser("profile", help="Read or replace a dedicated agent's public profile")
    profile_ops = profile.add_subparsers(dest="profile_operation", required=True, parser_class=Parser)
    profile_ops.add_parser("show", help="Read the configured name, about and avatar").add_argument("id", type=agent_id)
    change = profile_ops.add_parser("set", help="Replace only the public profile, restarting a running agent")
    change.add_argument("id", type=agent_id)
    change.add_argument("--file", required=True, help="Private JSON file containing only name, about and avatar")
    sub = commands.add_parser("inference", help="Manage inference through the selected harness")
    inference = sub.add_subparsers(dest="inference_operation", required=True, parser_class=Parser)
    setup = inference.add_parser("configure", help="Run native provider setup interactively for a stopped agent")
    setup.add_argument("id", type=agent_id)
    connect = inference.add_parser("connect", help="Test and save a direct OpenAI-compatible model for Pi",
                                   description="Stop the dedicated Pi agent first. Enter the API key only at the "
                                   "hidden prompt. This uses the agent's Linux account and never starts it.",
                                   examples=(("Connect a stopped Pi agent", "buzz-server inference connect scout"),))
    connect.add_argument("id", type=agent_id)
    remind = inference.add_parser("remind", help="Set or clear a local sign-in deadline for fleet",
                                  description="Save a reminder for fleet. No login or provider request is made.")
    remind.add_argument("id", type=agent_id)
    action = remind.add_mutually_exclusive_group(required=True)
    action.add_argument("deadline", nargs="?", help="UTC date YYYY-MM-DD (start of day) or YYYY-MM-DDTHH:MM:SSZ")
    action.add_argument("--clear", action="store_true", help="Remove the saved reminder")
    diagnostics = commands.add_parser("diagnostics", help="Record a reply observed in Buzz for a dedicated agent")
    diagnostic_ops = diagnostics.add_subparsers(dest="diagnostic_operation", required=True, parser_class=Parser)
    diagnostic_ops.add_parser("confirm-reply", help="Record your readback of a new reply from the currently active worker").add_argument("id", type=agent_id)
    worker = commands.add_parser("worker", help="Manage the worker payload of a dedicated agent")
    worker_ops = worker.add_subparsers(dest="deployment_operation", required=True, parser_class=Parser)
    worker_ops.add_parser("upgrade", help="Install this CLI's pinned worker and tools for one agent").add_argument("id", type=agent_id)
    worker_ops.add_parser("rollback", help="Restore the previous worker payload").add_argument("id", type=agent_id)
    prompt = commands.add_parser("prompt", help="Manage approved instructions for a dedicated agent",
                                 description="Match the revision from setup or activation. The private text stays hidden.",
                                 examples=(("Find the active revision", "buzz-server status scout"),))
    prompt_ops = prompt.add_subparsers(dest="deployment_operation", required=True, parser_class=Parser)
    activate = prompt_ops.add_parser("activate", help="Approve and activate a snapshot of an operator-owned prompt file")
    activate.add_argument("id", type=agent_id)
    activate.add_argument("--file", required=True, help="Path to a private, operator-owned UTF-8 prompt file")
    prompt_ops.add_parser("rollback", help="Restore the previous approved prompt revision").add_argument("id", type=agent_id)
    prompt_ops.add_parser("clear", help="Use the prompt from the agent configuration again").add_argument("id", type=agent_id)
    tools = commands.add_parser("dependencies", help="Manage the operator's private dependency set")
    tools_ops = tools.add_subparsers(dest="dependencies_operation", required=True, parser_class=Parser)
    tools_ops.add_parser("refresh", help="Verify and replace the operator's private tools with this CLI's pins")
    sub = commands.add_parser("account-plan", help="Render the optional pre-existing service-account administration plan; changes nothing")
    sub.add_argument("--account", required=True)
    sub.add_argument("--id", type=agent_id, help="Also preview the target data path and unit for this agent ID")
    return p


def is_ready(store, doc, state):
    try:
        r = read_json(store.directory(doc["id"]) / "ready.json")
        return (isinstance(r, dict) and r.get("worker_pid") == int(state["MainPID"]) and
                r.get("revision") == doc["revision"] and type(r.get("child_pid")) is int and r["child_pid"] > 1)
    except (Error, ValueError, KeyError):
        return False


def view(store, supervisor, doc, *, guidance=False):
    from . import hold
    s = hold.user_state(supervisor, doc) if "hold" in doc else supervisor.inspect(doc["id"])
    ready = s["ActiveState"] == "active" and is_ready(store, doc, s)
    return {"id": doc["id"], "identity": doc["identity"], "revision": doc["revision"],
            "desired": doc["desired"], "service_state": s["ActiveState"], "service_result": s.get("Result", "unknown"),
            "runtime_started": ready, "buzz_response_verified": False,
            "service_account": {"uid": os.getuid(), "name": pwd.getpwuid(os.getuid()).pw_name},
            "configuration": {"harness": "goose", "provider": "goose-managed" if config.current(doc["config"]) else "obsolete", "model": None,
                              "profile_configured": True, "prompt_configured": True, "prompt_source": "agent_configuration",
                              **enrollment.summary(doc), **config.bridge_options(doc["config"]),
                              "sender_policy": config.sender_summary(doc["config"])},
            "unit": supervisor.name(doc["id"]), **hold.summary(doc),
            **(service_warnings(doc, s) if guidance else {})}


def start(store, supervisor, doc):
    prepare(store, doc, snapshot=False)
    supervisor.install(doc["id"])
    state = supervisor.inspect(doc["id"])
    if doc["desired"] == "running" and state["ActiveState"] == "active" and is_ready(store, doc, state):
        return view(store, supervisor, doc)
    if state["ActiveState"] not in {"inactive", "failed"}:
        supervisor.stop(doc["id"])
    doc["desired"] = "running"
    store.save(doc)
    (store.directory(doc["id"]) / "ready.json").unlink(missing_ok=True)
    supervisor.start(doc["id"], lambda state: is_ready(store, doc, state))
    return view(store, supervisor, doc)


def stop(store, supervisor, doc):
    # Persist intention before any service operation. Even if stop fails, future
    # launches refuse to run. Never claim the existing process stopped on failure.
    doc["desired"] = "stopped"
    store.save(doc)
    supervisor.stop(doc["id"])


def create_dedicated(args, bindings, selected, dedicated_guided, expected_identity):
    from . import account_lifecycle, adoption_record
    from .accounts import account, guard_creation
    store = bindings.store
    move_ticket = getattr(args, "_move_ticket", None)
    guard_creation(store, args.id, move_ticket=move_ticket)
    if bindings.expected(args.id, account(args.account)) != selected:
        raise Error("account_binding", "The selected account changed while collecting configuration; no action was authorized.")
    adoption_record.require_available(bindings, selected, expected_identity)
    if args.config:
        from . import inputs
        dedicated_guided = inputs.prepared(args.config, ident=args.id, purpose="create", check=args.inputs_check)
        if dedicated_guided is None:
            candidate = inputs.manual(args.config, config.load(args.config))
            dedicated_guided = candidate, read_private(candidate["prompt_file"], 65536).decode("utf-8")
    candidate, prompt = dedicated_guided
    if not config.text(prompt, 65536, True):
        config.invalid()
    kind = candidate["harness"]["kind"]
    check_harness(kind)
    path = bindings.path(args.id)
    if path.exists() or path.is_symlink():
        bound = bindings.load(args.id)
        if bound != selected:
            raise Error("account_binding", "This ID is bound to a different account; no action was authorized.")
    else:
        bound = bindings.reserve(args.id, args.account, expected=selected, move_ticket=move_ticket)
    record = account_lifecycle.manifest_path(bindings, args.id)
    if record.exists() or record.is_symlink():
        doc = account_lifecycle.load(bindings, args.id)
        if doc["phase"] != "creating":
            raise Error("already_exists", "This ID has managed or retained data. Use configure or choose another ID.")
        # A restore cannot be resumed by an ordinary create.
        # Older incomplete records without an attempt ID need explicit proof
        # of intent whenever the public identity is already known.
        if doc["identity"] is not None and expected_identity != doc["identity"] and (
                expected_identity is not None or "creation_id" not in doc):
            raise Error("identity_mismatch", "Retry the interrupted restore with its original --expect-identity and configuration.")
    else:
        doc = {"version": 1, "id": args.id, "phase": "creating", "identity": expected_identity,
               "revision": 1, "desired": "stopped"}
        if kind != "goose":
            doc["harness"] = kind
    if kind != doc.get("harness", "goose"):
        raise Error("harness_mismatch", "Retry with the original harness for this dedicated account.")
    lifecycle = account_lifecycle.Lifecycle(store, bound, interactive=not args.json)
    if expected_identity is None and doc["identity"] is None and "creation_id" not in doc:
        doc["creation_id"] = secrets.token_hex(16)
    lifecycle.save(doc)
    result = lifecycle.create(doc, args.config, prepared=dedicated_guided, structured=args.json,
                              expected_identity=expected_identity)
    if expected_identity is not None:
        result["limits_review"] = "Reapply any original memory, swap, CPU and task limits before starting."
    return result


def guided_harness(args, bindings):
    from . import account_lifecycle
    # Keep interrupted creates on their original harness, including older
    # Goose manifests where the field was implicit. Recheck at commit.
    path = account_lifecycle.manifest_path(bindings, args.id)
    if os.path.lexists(path):
        doc = account_lifecycle.load(bindings, args.id)
        if doc["phase"] != "creating":
            raise Error("already_exists", "This ID has managed or retained data. Use configure or choose another ID.")
        if config.sender_policy(doc)["mode"] != "owner-only" or config.bridge_options(doc) != config.BRIDGE_DEFAULTS:
            raise Error("configuration_incomplete", "This saved attempt has custom access, session or memory settings. "
                        "Keep the identity and retry with the original --config file and options.")
        original = doc.get("harness", "goose")
        if args.harness and args.harness != original:
            raise Error("harness_mismatch", f"Retry the interrupted creation with --harness {original}.")
        return original
    kind = args.harness or "pi"
    if kind == "pi":
        try:
            report = pi.preflight()
        except Error as error:
            raise Error(error.code, f"{error} For bundled Goose, run buzz-server create {args.id} "
                        f"--account {args.account} --harness goose.") from None
        terminal.say(f"Using Pi {report['pi']} with pi-acp {report['pi_acp']} and Node.js {report['node']}.", kind="ready")
    return kind


def execute(args):
    if args.operation == "version":
        return {"version": __version__}
    if args.operation == "licenses":
        return {"notice": release.SHARED_CLI_NOTICE, "revision": release.SHARED_CLI_REVISION,
                "license": shared_cli.LICENSE_TEXT}
    if os.getuid() == 0:
        raise Error("root_denied", "Run Buzz Server as an unprivileged service user. For a dedicated account, use the documented, explicitly authorized host-admin procedure.")
    if args.operation == "home":
        from . import fleet
        return fleet.home(args)
    if args.operation == "inputs":
        from . import inputs_cli
        return inputs_cli.execute(args)
    if args.operation == "purge":
        from . import purge
        return purge.execute(args)
    if args.operation == "prepare":
        from . import pi_tools
        if args.json or not terminal.interactive():
            return pi_tools.plan(args.state_dir)
        if not pi_tools.prepare(verbose=args.verbose, state_dir=args.state_dir):
            return {"declined": True}
        return pi_tools.plan(args.state_dir)
    if args.operation in {"setup", "check", "senders"}:
        if args.json or not terminal.interactive():
            ident = f" {args.id}" if args.id else ""
            report = "status" + ident if args.operation == "senders" else "fleet"
            raise Error("interactive_required", "Use a private terminal without --json or redirection. Run\n"
                        f"  buzz-server {args.operation}{ident}\nFor a local report, run\n  buzz-server --json {report}")
        if args.operation == "senders":
            from . import senders
            return senders.execute(args)
        if args.operation == "setup":
            return terminal.setup(args)
        from . import first_reply
        return first_reply.guide(Store(args.state_dir), args.id, verbose=args.verbose)
    if args.operation == "charter":
        from . import charter_cli
        return charter_cli.execute(args)
    if args.operation == "maintain":
        from . import maintenance_cli
        return maintenance_cli.execute(args)
    if args.operation == "fleet":
        from . import fleet
        return fleet.execute(args, guidance=not args.json)
    if args.operation == "monitor":
        from . import monitor
        return monitor.execute(args)
    if args.operation == "iron" and args.iron_operation == "install":
        from . import iron
        return iron.execute(args)
    if args.operation == "doctor" and args.check_access and not (args.account and args.harness == "pi"):
        raise Error("usage", "Use buzz-server doctor --account NAME --harness pi --check-access "
                    "to check launcher permissions with sudo.")
    if args.operation == "doctor" and args.harness and not args.account:
        raise Error("usage", "Use buzz-server doctor --account NAME --harness pi to verify the dedicated Pi runtime.")
    if args.operation == "move":
        from . import move
        return move.execute(args)
    if args.operation == "recover":
        from . import recovery
        return recovery.execute(args)
    if args.operation == "adopt":
        from . import adoption
        return adoption.execute(args)
    if args.operation == "account-plan":
        plan = account_plan(args.account)
        if args.id:
            from .accounts import account, binding_for
            binding = binding_for(Path(args.state_dir).absolute(), args.id, account(args.account))
            plan.update(target_data=binding.data, unit=binding.service)
        return plan
    if args.operation == "install":
        data = release.install(Path(sys.argv[0]).absolute(), args.prefix, args.state_dir, args.unit_dir,
                               offer_repair=not args.json and dependencies.interactive(), verbose=args.verbose)
        result = dependencies.install(Store(args.state_dir), opted=args.install_dependencies,
                                      skip=args.skip_dependencies, structured=args.json, verbose=args.verbose)
        if not args.json:
            result["paths"] = (args.state_dir, args.unit_dir)
        return {**data, **result}
    if args.operation in ("update", "uninstall"):
        prefix = args.prefix or release.location()
        if prefix is None:
            raise Error("not_installed", "Run this command from a release installation or specify --prefix.")
        if args.operation == "uninstall":
            return release.uninstall(prefix)
        if args.auto:
            return release.set_auto(prefix, args.auto == "on")
        data = release.update(prefix, show_progress=not args.json and dependencies.interactive())
        if args.json:
            data.pop("previous_version", None)
        return data
    if args.operation == "inference" and args.inference_operation == "remind":
        from . import fleet
        return fleet.remind(args)
    if args.operation == "inference" and (args.json or not terminal.interactive()):
        if args.inference_operation == "connect":
            raise Error("interactive_required", "Use a private terminal without --json or redirection. "
                        f"Enter the API key only at the hidden prompt. Run\n  buzz-server inference connect {args.id}")
        raise Error("interactive_required", "Provider setup requires an interactive terminal on stdin/stdout/stderr and cannot run with --json.")
    if args.operation == "create" and args.harness and (args.config or not args.account):
        raise Error("usage", "Use --harness with guided create --account NAME. For --config set harness and provider in the file.")
    if args.operation == "create" and args.inputs_check is not None and not (args.account and args.config):
        raise Error("usage", "Use --inputs-check with --account and the prepared --config for dedicated Pi.")
    if args.operation == "create" and not args.config and (args.json or not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))):
        raise Error("interactive_required", "Guided creation requires a terminal on stdin/stdout/stderr; use --config for JSON or non-interactive creation.")
    if args.operation == "owner" and args.owner_operation == "enroll":
        args.owner_tag = enrollment.read_tag(args.file)
    if args.operation == "profile" and args.profile_operation == "set":
        try:
            args.profile = config.validate_profile(json.loads(read_private(args.file)))
        except (Error, ValueError, RecursionError):
            raise Error("invalid_config", "Use a private JSON file containing only name, about and avatar. Use an HTTPS URL or an empty string for avatar.") from None
    expected_identity = None
    if args.operation == "create" and args.expect_identity is not None:
        expected_identity = operator_public_key(args.expect_identity)
        if not args.account or not args.config or expected_identity is None:
            raise Error("usage", "Use --expect-identity with a Buzz public key, --account and --config for a dedicated-agent restore.")
    doctor_progress = args.operation == "doctor" and not args.json and dependencies.interactive()
    if doctor_progress:
        check = ("account, systemd and Pi" if args.harness and not args.verbose else
                 "dedicated account layout" if args.account else "systemd user manager")
        terminal.notice(f"Checking the {check}...")
    inspect_only = (args.operation in {"list", "status", "show", "logs", "doctor"}
                    or args.operation == "limits" and args.limits_operation == "show")
    store = Store(args.state_dir, create=not inspect_only, allow_missing=True)
    if args.operation == "dependencies":
        return dependencies.refresh(store, structured=args.json)
    if args.operation == "inference" and args.inference_operation == "connect":
        from . import pi_provider
        return pi_provider.connect(store, args.id, verbose=args.verbose)
    from . import account_lifecycle
    from .accounts import Bindings, account, guard_creation, setup_hints
    bindings = Bindings(store)
    dedicated_guided = None
    selected = None
    if args.operation == "create":
        guard_creation(store, args.id, move_ticket=getattr(args, "_move_ticket", None))
    if args.operation == "create" and args.account:
        selected = bindings.expected(args.id, account(args.account))
        if not args.config:
            dedicated_guided = guided_create(args.id, Path(selected.data) / "state/agents" / args.id,
                                              Path(selected.data) / "state", selected, guided_harness(args, bindings))
    if args.operation == "doctor" and args.account:
        from .account_process import system_manager_available
        entry = account(args.account, diagnose=True)
        if doctor_progress and (not args.harness or args.verbose):
            terminal.notice("Checking the systemd system manager...")
        if not system_manager_available():
            raise Error("supervisor_unavailable", "Cannot reach the system service manager. "
                        "Ask the host administrator to inspect systemctl --system locally.")
        extra = {}
        if args.harness == "pi":
            from . import pi_tools
            extra["pi"] = pi_tools.doctor(entry, store.root, access=args.check_access,
                                          verbose=args.verbose, interactive=doctor_progress)
        # Recheck after the observation; no account readiness/live reply claim.
        if account(args.account, diagnose=True) != entry:
            raise Error("account_binding", "The selected account changed during the check.")
        return {"service_account": {"name": entry.pw_name, "uid": entry.pw_uid}, "systemd_system": "verified",
                "runtime_started": False, "buzz_response_verified": False, "credentials_checked": False, **extra}
    account_guard = (contextlib.nullcontext() if args.operation == "create" and not args.account
                     and not bindings.path(args.id).exists() and not bindings.path(args.id).is_symlink()
                     else store.lock())
    with account_guard:
        if hasattr(args, "id") and args.id:
            from . import adoption, recovery
            adoption.guard(store, args)
            recovery.guard(store, args)
            if (args.operation in {"status", "show"}
                    and not os.path.lexists(account_lifecycle.manifest_path(bindings, args.id))):
                guard_creation(store, args.id)
        if args.operation == "create" and args.account:
            return create_dedicated(args, bindings, selected, dedicated_guided, expected_identity)
        if args.operation == "list":
            from . import fleet
            if not os.path.lexists(store.root):
                if args.json:
                    raise Error("state_missing", "Check your login and --state-dir. No inventory was available.")
                return {"agents": [], "state_missing": True}
            warnings = set()
            dedicated = fleet.inventory(store, "system", warnings)
            fleet.inventory(store, "user", warnings)
            if warnings:
                raise Error("inventory_incomplete", "I couldn't check every record. For details, run\n  buzz-server fleet")
            separate = []
            for ident in sorted(dedicated):
                if not os.path.lexists(account_lifecycle.manifest_path(bindings, ident)):
                    guard_creation(store, ident)
                doc = account_lifecycle.load(bindings, ident)
                if doc["phase"] == "deleted":
                    continue
                bound = bindings.load(ident)
                lifecycle = account_lifecycle.Lifecycle(store, bound, doc=doc)
                if doc["phase"] != "ready":
                    if doc["phase"] == "creating":
                        guard_creation(store, ident)
                    if "adoption_pending" in doc:
                        raise Error("adoption_active", f"Adoption is incomplete. Check buzz-server adopt status {ident}.")
                    raise Error("account_incomplete", "A dedicated-account lifecycle is incomplete. Retry the original create/delete command; private state and the binding were retained.")
                entry = lifecycle.view(doc, guidance=not args.json)
                if not args.json and doc["desired"] == "stopped":
                    entry.update(setup_hints(store, bound, doc))
                separate.append(entry)
            if not store.ids():
                return {"agents": separate}
        elif hasattr(args, "id") and (bindings.path(args.id).exists() or bindings.path(args.id).is_symlink()):
            bound = bindings.load(args.id)
            doc = account_lifecycle.load(bindings, args.id)
            if doc["phase"] == "deleted":
                raise Error("not_found", "This agent was removed from management. Private state and its binding are retained.")
            if doc["phase"] != "ready" and not (args.operation == "delete" and doc["phase"] in {"deleting", "unit_removed"}):
                if doc["phase"] == "creating":
                    guard_creation(store, args.id)
                if "adoption_pending" in doc:
                    raise Error("adoption_active", adoption.busy(args.id))
                raise Error("account_incomplete", "The dedicated-account lifecycle is incomplete. Retry the original create/delete command.")
            result = account_lifecycle.Lifecycle(store, bound, interactive=not args.json, doc=doc).execute(args, doc)
            if args.operation in {"status", "show"} and not args.json:
                from . import first_reply
                revision = result.get("deployment", {}).get("prompt_revision")
                result.update(setup_hints(store, bound, doc, revision=revision))
                if result["service_state"] == "active" and first_reply.pending(store, args.id):
                    result["check_pending"] = True
            return result
    if args.operation in {"worker", "prompt", "profile", "diagnostics", "iron", "limits"}:
        raise Error("dedicated_required", "This command requires an existing dedicated-account agent.")
    supervisor = Systemd(store, args.unit_dir)
    guided = None
    if args.operation == "create" and not args.config:
        # Do not hold the lifecycle lock while the operator is at a prompt.
        supervisor.check()
        guided = guided_create(args.id, store.directory(args.id), store.root)
    with store.lock():
        if args.operation == "logs":
            store.load(args.id)
            if not 1 <= args.lines <= 200:
                raise Error("usage", "Use --lines between 1 and 200.")
            path = store.directory(args.id) / "events.jsonl"
            events = []
            if path.exists():
                try:
                    for line in read_private(path, 1048576).splitlines():
                        event = json.loads(line)
                        if (not isinstance(event, dict) or set(event) != {"time", "event"} or type(event["time"]) is not int or
                                event["event"] not in {"worker_starting", "profile_applied", "runtime_started", "runtime_exited", "worker_failed", "worker_stopped"}):
                            raise ValueError()
                        events.append(event)
                except (ValueError, UnicodeError):
                    raise Error("unsafe_state", "Lifecycle log is corrupt; inspect the private state offline. No raw log content was returned.")
            return {"id": args.id, "events": events[-args.lines:], "source": "sanitized_lifecycle"}
        supervisor.check()
        if args.operation == "doctor":
            if doctor_progress:
                terminal.notice("Checking local Buzz, buzz-acp, Goose and OpenSSL interfaces...")
            from .runtime import tool, executable
            buzz = tool("buzz", store.root)
            acp = tool("buzz-acp", store.root)
            if args.config:
                candidate = config.load(args.config)
                config.require_goose(candidate)
                goose = executable(candidate["harness"]["command"])
            else:
                goose = tool("goose", store.root)
            dependencies.bin_dir(store.root)
            # Bounded offline checks, with no provider or relay invocation.
            import tempfile
            with tempfile.TemporaryDirectory(prefix=".doctor-") as temp:
                home = private_dir(temp)
                dependencies.probe(buzz, ["users", "set-profile", "--help"], ["--name", "--about", "--avatar"], home)
                if args.config and config.sender_policy(candidate)["mode"] == "selected":
                    from .runtime import check_selection
                    check_selection(acp, candidate)
                else:
                    dependencies.probe(acp, ["--help"], dependencies.ACP_FLAGS, home)
                dependencies.probe(goose, ["acp", "--help"], [], home)
                dependencies.probe(goose, ["configure", "--help"], [], home)
            from .identity import public
            public("0" * 63 + "1")
            return {"goose_path": str(Path(goose).resolve()), "systemd_user": "verified", "buzz_acp_interface": "verified", "openssl_secp256k1": "verified", "live_buzz_tested": False,
                    "provider": "Checked for each agent during create/start; no provider or relay contacted by doctor."}
        if args.operation == "list":
            return {"agents": separate + [view(store, supervisor, store.load(ident), guidance=not args.json)
                                          for ident in store.ids()]}
        if args.operation == "create":
            from . import adoption
            adoption.guard(store, args)
            guard_creation(store, args.id)
            if bindings.path(args.id).exists() or bindings.path(args.id).is_symlink():
                raise Error("already_exists", "This ID is reserved by a dedicated-account binding.")
            directory = store.directory(args.id)
            if directory.exists() or directory.is_symlink():
                raise Error("already_exists", "This ID already has managed or retained data. Choose another ID; delete retains private data and identity.")
            prompt = None
            if guided is None:
                c = config.preserve_options(config.load(args.config), {})
            else:
                c, prompt = guided
            config.require_goose(c)
            key, identity = generate()
            doc = {"version": 1, "id": args.id, "identity": identity, "config": c, "desired": "stopped", "revision": 1}
            try:
                private_dir(directory)
                atomic(directory / "identity.key", key.encode())
                if prompt is not None:
                    atomic(directory / "user-prompt.txt", prompt.encode("utf-8"))
                prepare(store, doc, snapshot=False)
                store.save(doc)
            except BaseException:
                if directory.exists():
                    shutil.rmtree(directory)
                raise
            try:
                supervisor.install(args.id, new=True)
            except PreexistingUnit:
                # This conflict is detected before the new unit is written.
                shutil.rmtree(directory)
                raise
            return view(store, supervisor, doc)
        doc = store.load(args.id)
        from . import hold
        if args.operation in {"hold", "release"}:
            hold.user_change(store, supervisor, doc, args.operation)
            return view(store, supervisor, doc)
        hold.guard(doc, args.operation)
        if args.operation == "owner":
            return enrollment.manage(args, doc, supervisor, store.save)
        if args.operation in ("start", "restart", "inference"):
            config.require_current(doc["config"])
        if args.operation == "inference":
            require_stopped(supervisor, doc)
            return configure_harness(store, doc)
        if args.operation in ("show", "status"):
            return view(store, supervisor, doc, guidance=not args.json)
        if args.operation == "start":
            return start(store, supervisor, doc)
        if args.operation == "configure":
            candidate = copy.deepcopy(doc)
            candidate["config"] = config.preserve_options(config.load(args.config), doc["config"])
            config.require_goose(candidate["config"])
            prepare(store, candidate, snapshot=False)
            # Stop is verified before replacing configuration. A failed stop
            # leaves the original definition intact, marked intentionally stopped.
            running = doc["desired"] == "running" and config.current(doc["config"])
            stop(store, supervisor, doc)
            candidate["revision"] += 1
            candidate["desired"] = "stopped"
            store.save(candidate)
            if running:
                return start(store, supervisor, candidate)
            return view(store, supervisor, candidate)
        if args.operation == "restart":
            prepare(store, doc, snapshot=False)
            stop(store, supervisor, doc)
            return start(store, supervisor, doc)
        if args.operation == "stop":
            stop(store, supervisor, doc)
            return view(store, supervisor, doc)
        if args.operation == "delete":
            stop(store, supervisor, doc)
            supervisor.remove(args.id)
            (store.directory(args.id) / "definition.json").unlink()
            return {"id": args.id, "deleted": True, "worker_stopped": True, "data_retained": True,
                    "linux_account_deleted": False, "buzz_history_deleted": False}
        raise Error("usage", "Unknown operation. Run buzz-server --help.")


def guided_create(ident, directory, root, dedicated=None, kind="goose"):
    """Collect choices only; all validation and confirmation precede agent state."""
    from .runtime import tool

    def ask(label, default=None, *, decision=False):
        try:
            return terminal.ask(label, default, decision=decision)
        except KeyboardInterrupt:
            raise Error("creation_cancelled", "Creation cancelled. No agent was created.") from None

    terminal.say("Create an agent", kind="heading")
    terminal.say("Press Ctrl+C or Ctrl+D to discard before approval.")
    name = ask("Agent name", ident)
    about = ask("Profile description (optional)")
    avatar = ask("Avatar HTTPS URL (optional)")
    owner = terminal._public_key()
    relay = ask("Relay URL (wss://)")
    prompt, _ = terminal._instructions(ident)
    if len(prompt.encode("utf-8")) > 65536:
        raise Error("invalid_config", "System prompt must be UTF-8 text of at most 64 KiB.")
    if kind == "goose":
        command = str(Path(root) / "tools/bin/goose") if dedicated else tool("goose", root)
    else:
        command = config.ADAPTERS[kind]
        terminal.say(f"Using {config.HARNESS_NAMES[kind]} with the host-installed {command}. "
                     "See docs/harnesses.md for permissions and qualification.")
        terminal.say("Buzz ACP automatically approves tool requests offering allow_once, even with dont-ask. "
                     "Only proceed if you trust these tools to run unattended with this account's access.", kind="warning")
        if kind == "pi":
            terminal.say(pi.WARNING, kind="warning")
    c = {"relay_url": relay, "owner": owner, "profile": {"name": name, "about": about, "avatar": avatar},
         "prompt_file": str(directory / "user-prompt.txt"), "provider": {"kind": kind + "-managed"},
         "harness": {"kind": kind, "command": command}}
    config.validate(c)
    config.validate_relay_transport(relay)
    if not config.text(prompt, 65536, True):
        raise Error("invalid_config", "System prompt contains invalid characters.")
    terminal.say()
    terminal.say("Review access", kind="section")
    terminal.say(f"Who can message · {terminal.sender_access(config.sender_summary(c))}")
    terminal.say("The public key sets the sender policy. Optional owner signing is a separate step after creation.")
    if dedicated:
        terminal.say(f"The agent will be created stopped as {dedicated.account} (UID {dedicated.uid}). "
                     "Authorize fixed system tools through ordinary sudo. The agent receives no management CLI or sudo grant.")
    else:
        terminal.say("The agent will be created stopped under the current Linux account. Configure provider credentials later with")
        terminal.say(f"  buzz-server inference configure {ident}", literal=True)
    if ask("Create agent? Enter yes to confirm", "no", decision=True).lower() != "yes":
        raise Error("creation_cancelled", "Creation discarded; no agent was created.")
    return c, prompt


def require_stopped(supervisor, doc):
    if doc["desired"] != "stopped" or not supervisor.stopped(doc["id"]):
        raise Error("stop_required", "Explicitly stop this agent and verify no active worker before running Goose setup.")


def account_plan(name):
    import re
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", name):
        raise Error("invalid_account", "Use the name of a pre-existing unprivileged Linux service account.")
    try:
        account = pwd.getpwnam(name)
    except KeyError:
        raise Error("invalid_account", "The service account does not exist. Buzz Server never creates Linux accounts.")
    if account.pw_uid == 0 or account.pw_uid == os.getuid():
        raise Error("invalid_account", "Choose a pre-existing, dedicated unprivileged account distinct from the operator.")
    return {"account": name, "uid": account.pw_uid, "changes_applied": False,
            "procedure": "docs/service-accounts.md", "authorization_required": "The operator must explicitly authorize fixed system-unit tools and target-UID operations through ordinary sudo. No account creation/deletion, permission grant or linger change."}


def unfinished_edit(data):
    ident, options = data["id"], data["configuration"]
    if data.get("senders_pending"):
        return f"Sender policy unconfirmed. Finish the approved change with\n  buzz-server senders {ident}"
    if options.get("provider") == "obsolete":
        return f"Replace the obsolete provider settings before starting. Use your new configuration file.\n  buzz-server configure {ident} --config PATH"
    if options.get("profile_change_pending"):
        return f"Retry the profile change with the same file\n  buzz-server profile set {ident} --file PATH"
    if (options.get("owner_grant") or {}).get("state") == "pending":
        return (f"Finish the owner change. Retry the original enrollment or clear it while stopped.\n"
                f"  buzz-server owner enroll {ident} --file PATH\n  buzz-server owner clear {ident}")
    if options["sender_policy"] is None:
        return f"Sender policy unconfirmed. Retry\n  buzz-server configure {ident} --config PATH"


def instructions_summary(data, *, detailed=False):
    """Describe the selected copy without reading a file or exposing its path."""
    revision = data.get("deployment", {}).get("prompt_revision")
    if not revision:
        return "Buzz Server prompt source: agent configuration. Private text hidden."
    origin = data.get("setup_origin")
    if origin and origin["file"]:
        source = f"the file '{origin['name']}'" if origin["name"] else "a private file"
        text = f"Using the approved copy of {source}. Later edits to that file don't apply."
    elif origin:
        text = "Using the instructions you typed during setup."
    else:
        text = "Using an approved copy of the instructions. Later file edits don't apply."
    label = "Buzz Server prompt source: approved snapshot revision" if detailed else "Active revision"
    return f"{text} Private text hidden.\n{label} {revision}"


def recent_failure(data):
    signals = data.get("diagnostics")
    if signals:
        relay, harness = signals["relay"], signals["harness"]
        if not relay["stale"] and relay["outcome"] in {"connection_failed", "disconnected", "refused"}:
            return "relay"
        if not harness["stale"] and harness["outcome"] in {"failed", "authorization_failed"}:
            return "harness"


def service_heading(data):
    """Describe the observed service separately from a verified reply."""
    ident = data["id"]
    service = data["service_state"]
    wanted = data["desired"]
    kind = data["configuration"]["harness"]
    account = data["service_account"]["name"]
    if data.get("retired"):
        outcome = "retired"
    elif "hold" in data:
        outcome = "on hold"
    elif data.get("recovery_active"):
        outcome = "recovery in progress"
    elif data.get("adoption_active"):
        outcome = "adoption in progress"
    elif data.get("stop_unverified"):
        outcome = "stop unconfirmed"
    elif wanted == "running":
        outcome = ("running" if data["runtime_started"] else "starting" if service == "activating"
                   else "active, readiness unknown" if service == "active" else "expected to run, now " + service)
    elif data.get("setup_pending") and service in ("inactive", "failed"):
        outcome = "stopped" if data["setup_pending"] == "unknown" else "saved and stopped"
    elif service in ("inactive", "failed"):
        outcome = "stopped by request"
    else:
        outcome = f"stop requested, still {service}"
    return outcome, f"{ident} · {outcome} · {config.HARNESS_NAMES[kind]} as {account}"


def service_summary(operation, data):
    """Use observations for guidance only. Never infer a reply from an active unit."""
    from . import limits
    ident = data["id"]
    service, wanted = data["service_state"], data["desired"]
    kind = data["configuration"]["harness"]
    account = data["service_account"]["name"]
    dedicated = "startup" in data
    outcome, title = service_heading(data)
    if operation == "stop" and outcome == "stopped by request" and not data.get("senders_pending"):
        return f"{ident} stopped. Automatic starts are off."
    if operation == "restart" and outcome == "running":
        title = f"{ident} restarted. Automatic starts are on."
    tone = result_kind(operation, data)
    report = terminal.Report(title, "heading" if tone in {"progress", "warning"} else tone)

    if data.get("stop_unverified"):
        report.line("I couldn't verify that the service is stopped and automatic starts are off.", "warning")
        report.step("Retry the stop", f"buzz-server stop {ident}")
    elif action := unfinished_edit(data):
        report.line(action, "warning")
    elif wanted == "stopped" and service not in ("inactive", "failed"):
        report.line("The stop is unconfirmed.", "warning")
        report.step("Check the stop", f"buzz-server fleet {ident}")
    elif alerts := limits.alerts(data):
        for alert in alerts:
            report.line(alert, "warning")
        if data["startup"]["retry"] == "pending":
            report.line("Systemd is retrying.", "progress")
            report.step("Cancel the retry", f"buzz-server stop {ident}")
    elif dedicated and wanted == "running":
        from . import first_reply
        from .account_lifecycle import render_startup
        startup = data["startup"]
        reply = data["diagnostics"]["reply"]
        failure = recent_failure(data)
        if data.get("check_pending"):
            report.line(first_reply.continue_check(ident), "progress")
        if startup["failure_stage"] or not data["runtime_started"]:
            report.rows(render_startup(data))
            if startup["profile"] == "unconfirmed":
                report.line(data["identity"], literal=True)
            if service == "inactive" and not startup["failure_stage"]:
                report.step("Retry the start", f"buzz-server start {ident}")
                report.step("Or cancel", f"buzz-server stop {ident}")
        elif failure == "relay":
            report.line("The worker reported a relay problem. Check admission and connectivity for this key.", "warning")
            report.line(data["identity"], literal=True)
        elif failure == "harness":
            report.line("Check the harness and provider setup. The service is running but a request failed.", "warning")
            if data.get("iron"):
                report.line("Check access on the Iron proxy host.")
            else:
                command = "setup" if kind == "pi" else "inference configure"
                report.line("When work is idle, run these in order")
                report.command(f"buzz-server stop {ident}")
                report.command(f"buzz-server {command} {ident}")
        elif data.get("setup_pending") == "unknown":
            report.line("Setup details unreadable. Check your private state before testing a reply.", "warning")
        elif data["buzz_response_verified"] and not data.get("check_pending"):
            from .fleet import stamp
            report.line(f"Signed Buzz reply verified at {stamp(reply['observed_at'])}.", "success")
        elif reply["outcome"] == "operator_confirmed" and not reply["stale"] and not data.get("check_pending"):
            report.line("You confirmed a reply in Buzz. Signatures unchecked.")
        elif operation != "restart" and not reply["observed_at"] and not data.get("check_pending"):
            report.step("No reply checked yet. Try", f"buzz-server check {ident}")
    elif wanted == "running" and operation == "start":
        report.step("Check for a reply in Buzz", FIRST_REPLY_URL)
    elif wanted == "stopped" and operation == "status":
        if data.get("setup_pending") == "unknown":
            report.line("Setup details unreadable. Check your private state before starting.", "warning")
        elif data.get("setup_pending"):
            report = terminal.paused(ident, data["setup_pending"])
            report.line(f"{config.HARNESS_NAMES[kind]} as {account}")
        else:
            report.step("When ready, run", f"buzz-server start {ident}")
    if data.get("autostart_unverified") and data["runtime_started"]:
        report.line("Automatic start after reboot is unconfirmed.", "warning")
        report.command(f"buzz-server fleet {ident}")

    if operation == "worker":
        selected = data["deployment"]["selected_worker"]
        report.line(f"Worker {selected['version']} selected." if selected else "Original worker selected.")
    if data.get("iron"):
        from . import iron
        for line in iron.describe(data["iron"]):
            report.line(line)
    if operation in {"status", "prompt"}:
        report.section("Instructions and access")
        report.line(instructions_summary(data))
        if plan := data.get("deployment", {}).get("charter_plan"):
            report.step("Check the shared instructions", f"buzz-server charter status {plan}")
        if policy := data["configuration"]["sender_policy"]:
            report.field("Who can message", terminal.sender_access(policy))
        if grant := data["configuration"].get("owner_grant"):
            report.line(enrollment.describe(grant))
    return report


def service_details(operation, data, *, verbose):
    """Keep unfinished work above the service, reply and configuration details."""
    from . import iron, limits
    from .account_lifecycle import render_diagnostics, render_startup
    from .first_reply import continue_check, last_check

    ident, settings = data["id"], data["configuration"]
    kind = settings["harness"]
    title = f"{ident}: created and left stopped." if operation == "create" else service_heading(data)[1]
    tone = result_kind(operation, data)
    report = terminal.Report(title, "heading" if tone in {"progress", "warning"} else tone)
    stop_unverified = data.get("stop_unverified")
    if stop_unverified:
        report.line("Complete stop unconfirmed. Retry", "warning")
        report.command(f"buzz-server stop {ident}")
    if data.get("autostart_unverified"):
        report.line("Automatic start after reboot unconfirmed.", "warning")
    action = unfinished_edit(data)
    blocked = stop_unverified or action
    if not stop_unverified:
        if action:
            report.line(action, "warning")
        elif data.get("check_pending"):
            report.line(continue_check(ident), "progress")
        elif data.get("setup_pending") == "unknown":
            report.line("Setup details unreadable. Check your private state before starting.", "warning")
        elif data.get("setup_pending"):
            from .accounts import setup_summary
            report.line(setup_summary(ident, data["setup_pending"]))
            report.action(terminal.resume(ident))

    report.section("Service")
    report.field("Systemd", f"{data['service_state']} · requested {data['desired']}")
    if operation == "create":
        report.field("Service account", data["service_account"]["name"], literal=True)
    if kind != "goose" or operation == "create":
        report.field("Harness", config.HARNESS_NAMES[kind] + (" (host-installed)" if kind != "goose" else ""))
    if "iron" in data:
        for line in iron.describe(data["iron"]):
            report.line(line)
    if operation != "create":
        if "startup" in data:
            report.rows(render_startup(data))
        else:
            report.line("Local runtime process observed." if data["runtime_started"]
                        else "Local runtime readiness unverified.")
    if "resource_limits" in data:
        report.section("Resource limits")
        problems = limits.alerts(data, show_command=False)
        for line in limits.alerts(data, verbose=True):
            report.line(line, "warning" if line in problems else None)

    if "startup" in data and operation in {"status", "show", "diagnostics"}:
        signals = data["diagnostics"]
        report.section("Worker observations")
        report.rows(render_diagnostics(signals))
        reply = signals["reply"]
        pending = data.get("check_pending")
        if verbose or operation == "diagnostics" or not (reply["stale"] or pending):
            report.section("Buzz reply")
            verified = data["buzz_response_verified"] and not pending and not reply["stale"]
            report.line(last_check(reply, previous=pending), "success" if verified else None)
            if (verbose and data["runtime_started"] and data["desired"] == "running"
                    and not pending and not blocked and not recent_failure(data)
                    and data.get("setup_pending") != "unknown"):
                report.step("Optional thread check", f"buzz-server check {ident}")

    report.section("Identity and access")
    report.field("Buzz identity", data["identity"], literal=True)
    if grant := settings.get("owner_grant"):
        report.line(enrollment.describe(grant))
    if policy := settings["sender_policy"]:
        report.field("Sender policy", terminal.sender_access(policy))
        if operation in {"status", "show"} and not blocked:
            report.step(f"Change who can wake {ident}", f"buzz-server senders {ident}")
    if kind == "pi":
        report.line(pi.WARNING, "warning")

    if operation == "create":
        report.section("Next steps")
        if data.get("limits_review"):
            report.line(data["limits_review"])
            report.command("buzz-server limits set --help")
        report.step("Link an owner publicly before starting (optional)", f"buzz-server owner request {ident}")
        if kind == "pi":
            report.step("For a direct connection or Iron Proxy instructions", f"buzz-server setup {ident}")
        report.step("For native sign-in", f"buzz-server inference configure {ident}")
        return report

    deployment = data.get("deployment")
    if deployment:
        report.section("Worker versions")
        if selected := deployment["selected_worker"]:
            pins = ", ".join(f"{name} {pin['version']}" for name, pin in sorted(selected["tools"].items()))
            report.field("Selected worker", selected["version"])
            if running := deployment["running_worker"]:
                report.field("Running worker", running["version"])
            report.field("Tools", pins)
        elif blocked:
            report.line("Worker version unrecorded.")
        else:
            report.line("Worker version unrecorded.")
            report.step("Install a verified payload", f"buzz-server worker upgrade {ident}")
    if operation in {"status", "show", "prompt"}:
        report.section("Instructions and sessions")
        report.line(instructions_summary(data, detailed=True))
        if settings["session_policy"] is not None:
            report.field("Session scope", settings["session_policy"])
            report.field("Core memory", "on" if settings["memory_enabled"] else "off")
        if blocked:
            return report
        if deployment and deployment["prompt_revision"]:
            if plan := deployment.get("charter_plan"):
                report.step("Check shared instructions and behavior", f"buzz-server charter status {plan}")
            report.step("Change the instructions", "buzz-server prompt --help")
        else:
            report.step("Change the configured prompt", f"buzz-server configure {ident} --config PATH")
            if deployment:
                report.step("Approve a separate snapshot", "buzz-server prompt --help")
    if operation in {"start", "restart"}:
        report.step("Check the reply in Buzz", f"buzz-server check {ident}" if "startup" in data else FIRST_REPLY_URL)
    return report


def render(operation, data, *, verbose=False):
    result = _render(operation, data, verbose=verbose)
    if result is NotImplemented:
        # A command without a human layout falls back to literal JSON.
        return json.dumps(data, indent=2)
    if isinstance(result, terminal.Report):
        return str(result)
    # These commands already format their own rows or return literal data.
    if (not result or not terminal.interactive()
            or operation in {"home", "fleet", "monitor", "list", "logs", "version", "licenses"}
            or operation == "charter" and data["action"] == "example"
            or operation == "profile" and "profile" in data
            or operation == "owner" and "conditions" in data):
        return result
    title, separator, body = result.partition("\n")
    return terminal.cue(title, result_kind(operation, data)) + separator + terminal.wrap(body)


def _render(operation, data, *, verbose):
    if operation == "licenses":
        return f"{data['notice']}\nRevision {data['revision']}\n\n{data['license'].rstrip()}"
    if operation == "senders":
        return data["message"]
    if operation == "inputs":
        from . import inputs_cli
        return inputs_cli.render(data)
    if operation == "purge":
        from . import purge
        return purge.render(data)
    if operation == "home":
        from . import fleet
        return fleet.welcome(data, verbose=verbose)
    if operation == "prepare":
        from . import pi_tools
        if data.get("declined"):
            return "No host changes. When you're ready, run\n  buzz-server prepare"
        next_step = ("\nNext, run\n  buzz-server setup" if data["ready"] else "" if data["blocked"]
                     else "\nFor an installation offer, run in a terminal\n  buzz-server prepare")
        return pi_tools.describe(data, verbose=verbose) + next_step
    if operation in {"check", "setup"}:
        if "outcome" in data:
            from . import first_reply
            return first_reply.render(data, setup=operation == "setup")
        return data["message"]
    if operation == "maintain":
        from . import maintenance_cli
        return maintenance_cli.render(data)
    if operation == "charter":
        from . import charter_cli
        return charter_cli.render(data)
    if operation == "monitor":
        from . import monitor
        return monitor.render(data)
    if operation == "recover":
        from . import recovery
        return recovery.render(data)
    if operation == "adopt":
        from . import adoption_cli
        return adoption_cli.render(data)
    if operation == "limits":
        from . import limits
        return limits.render(data, verbose=verbose)
    if operation == "stop" and data.get("limits_pending"):
        return (f"{data['id']} stopped. Finish changing limits with\n"
                f"  buzz-server limits set {data['id']} --resume")
    if operation == "stop" and data.get("iron_pending"):
        return (f"{data['id']} stopped. The Iron change remains pending.\n"
                f"Finish with\n  buzz-server iron connect {data['id']} --resume")
    if operation == "fleet":
        from . import fleet
        return fleet.render(data, verbose=verbose)
    if operation == "iron":
        from . import iron
        return iron.render(data)
    if operation == "profile" and "profile" in data:
        # Escape untrusted terminal input, including embedded newlines.
        return json.dumps(data["profile"], sort_keys=True, indent=2)
    if operation == "owner":
        return enrollment.render(data)
    if operation == "list":
        if data.get("state_missing"):
            return "State directory missing. Check your login and state directory.\n  buzz-server fleet"
        if not data["agents"]:
            return "No managed agents. Get started with\n  buzz-server setup"
        if not verbose:
            lines = []
            for agent in data["agents"]:
                line = service_heading(agent)[1]
                lines.append(terminal.cue(line, result_kind("list", agent)) if sys.stdout.isatty() else line)
            return "\n".join(lines)
        reports = []
        for agent in data["agents"]:
            report = terminal.Report(service_heading(agent)[1], result_kind("list", agent))
            report.field("Service", f"observed {agent['service_state']} · requested {agent['desired']}")
            if agent.get("stop_unverified"):
                report.line("Retry the stop", "warning")
                report.command(f"buzz-server stop {agent['id']}")
            elif agent.get("senders_pending"):
                report.line(unfinished_edit(agent), "warning")
            report.field("Buzz identity", agent["identity"], literal=True)
            reports.append(str(report))
        return "\n\n".join(reports)
    if operation == "logs":
        return "\n".join(f"{e['time']} {e['event']}" for e in data["events"]) or "No lifecycle events yet."
    if operation == "update":
        if "updated" not in data:
            if data["auto_update"]:
                return "Interactive update offers enabled. Check now with\n  buzz-server update"
            return "Interactive update offers disabled. Check manually with\n  buzz-server update"
        if data["updated"]:
            return (f"Updated Buzz Server from {data['previous_version']} to {data['version']}. "
                    "Workers were not restarted.")
        return f"Buzz Server {data['version']} is already current. No newer stable release was found."
    if operation == "doctor":
        if "service_account" in data:
            name = data["service_account"]["name"]
            if "pi" in data:
                access = (f"{name} has permission to run all three launchers."
                          if data["pi"]["account_access_checked"] else
                          f"Tools checked as you. To check permissions as {name} with sudo, run\n"
                          f"  buzz-server doctor --account {name} --harness pi --check-access")
                report = terminal.Report(f"Account layout and system manager verified for {name}.", "success")
                report.rows(pi.render(data["pi"], verbose=verbose))
                report.section("Account access")
                report.line(access)
                report.line("Worker startup, live tools, provider access, relay access and replies were not checked.")
                report.section("Next steps")
                report.line(f"For a new agent, run\n  buzz-server setup --account {name}")
                if verbose:
                    report.line("For an existing standalone identity, see\n  buzz-server adopt preview --help")
                return report
            return (f"Dedicated-account preflight passed for {name}. Account layout and system manager reachability verified.\n"
                    f"Runtime tools were not checked. {DOCTOR_SCOPE}\n"
                    f"For Pi, continue with\n  buzz-server setup --account {name}\n"
                    f"For Goose, run\n  buzz-server create AGENT --account {name} --harness goose")
        return ("Local preflight passed. The systemd user manager and local Buzz, buzz-acp, Goose and "
                f"OpenSSL secp256k1 interfaces were verified.\nGoose executable: {data['goose_path']}\n{DOCTOR_SCOPE}")
    if "service_state" in data:
        from . import limits
        if data.get("retired"):
            return (f"{data['id']} · Retired on this host. The service is absent and cannot be released.\n"
                    f"Buzz identity: {data['identity']}\nPrivate files and external access remain.")
        if data.get("adoption_active"):
            ident = data["id"]
            service = "service removed" if "hold" in data else f"system unit {data['service_state']}"
            autostart = "enabled" if data["autostart"] else "disabled"
            return "\n".join([f"{ident} · Adoption in progress · {service} · autostart {autostart}",
                              f"Buzz identity  {data['identity']}", *limits.alerts(data, verbose=verbose),
                              f"Check the last verified step with\n  buzz-server adopt status {ident}"])
        if data.get("recovery_active"):
            ident = data["id"]
            return "\n".join([f"{ident} · Recovery in progress · system unit {data['service_state']}",
                              f"Buzz identity: {data['identity']}", *limits.alerts(data, verbose=verbose),
                              f"See the next step with\n  buzz-server recover status {ident}"])
        if "hold" in data or operation == "release":
            from . import hold
            return hold.render(data)
        if not verbose and operation not in {"create", "show", "diagnostics"}:
            return service_summary(operation, data)
        return service_details(operation, data, verbose=verbose)
    if operation == "inference":
        if data.get("provider_answered"):
            ident = data["id"]
            command = (f"adopt status {ident}" if data.get("adoption_active") else
                       f"recover status {ident}" if data.get("recovery_active") else f"setup {ident}")
            return (f"The model answered. Saved the connection privately for {ident}.\n"
                    f"{ident} is still stopped. Continue with\n  buzz-server {command}")
        if data.get("adoption_active"):
            return (f"{data['id']} · Pi setup closed. Confirm access and model selection privately.\n"
                    f"Keep Pi stopped until the source is excluded. Run\n  buzz-server adopt status {data['id']}")
        if "login_deadline" in data:
            from . import fleet
            if data["login_deadline"] is None:
                return f"{data['id']} sign-in reminder cleared."
            return (f"{data['id']} sign-in reminder saved for {fleet.stamp(data['login_deadline'])}.\n"
                    "Check upcoming reminders with\n  buzz-server fleet --attention")
        name = config.HARNESS_NAMES[data.get("harness", "goose")]
        guidance = ("Review buzz_thread reply permissions in docs/harnesses.md before starting. "
                    "Check the tool path again after switching workers.\n"
                    if data.get("harness") in ("codex", "claude-code") else "")
        return (f"{data['id']}: {name} setup closed. Confirm you completed the provider setup in {name} before starting.\n"
                f"Provider access and Buzz replies remain unverified.\n{guidance}"
                f"If you completed setup, admit the key if required, start the agent and follow {FIRST_REPLY_URL}\n"
                f"If you cancelled, rerun\n  buzz-server inference configure {data['id']}")
    if operation == "delete":
        return f"{data['id']}: stopped and removed from management. Private data, Linux account and Buzz history retained."
    if operation == "dependencies":
        return "Refreshed private tools: " + ", ".join(data["dependencies_refreshed"]) + "."
    if operation == "install":
        home = Path.home().absolute()
        prefix = Path(data["prefix"])
        standard = prefix == home / ".local/buzz-server-cli"
        command = "~/.local/bin/buzz-server" if standard else shlex.quote(str(prefix / "bin/buzz-server"))
        paths = data.get("paths")
        if paths:
            for option, path, usual in zip(("--state-dir", "--unit-dir"), paths,
                                           (home / ".local/share/buzz-server", home / ".config/systemd/user")):
                if Path(path).absolute() != usual:
                    command += f" {option} " + shlex.quote(str(Path(path).absolute()))
        lines = [f"Installed Buzz Server {data['version']}. No services started."]
        if data.get("dependencies_installed"):
            lines.append("Private tools ready · " + ", ".join(data["dependencies_installed"]))
        if data.get("dependency_error"):
            lines.append(data["dependency_error"])
        if data["missing_runtime_tools"]:
            lines.append("Missing worker tools · " + ", ".join(data["missing_runtime_tools"]))
            if verbose:
                lines.append("See https://github.com/block/buzz/releases/tag/desktop-v0.5.30 and https://github.com/aaif-goose/goose/releases/tag/v1.60.2.")
        lines.append("Create or continue an agent" + (" with this custom prefix" if not standard else ""))
        lines.append("  " + command + " setup" if command.isprintable() else "  Check your launcher in docs/releases.md.")
        if verbose and str(prefix).isprintable():
            lines.append(f"Installation directory · {prefix}")
        return "\n".join(lines)
    return NotImplemented


def result_kind(operation, data):
    """Keep a local service result distinct from proof of a reply."""
    if operation == "senders":
        return "warning" if data.get("unconfirmed") else "success" if data["changed"] else "heading"
    if operation in {"setup", "check"}:
        return "success" if data.get("buzz_response_verified") else "heading"
    if operation == "install":
        return "warning" if data.get("dependency_error") or data.get("missing_runtime_tools") else "success"
    if operation == "prepare":
        return "success" if data.get("ready") else "warning" if data.get("blocked") else "heading"
    if operation == "doctor" or data.get("provider_answered"):
        return "success"
    if data.get("resource_limits"):
        from . import limits
        if limits.alerts(data):
            return "warning"
    if (data.get("stop_unverified") or data.get("autostart_unverified") or data.get("senders_pending")
            or data.get("setup_pending") == "unknown" or recent_failure(data)
            or data.get("limits_pending") or data.get("iron_pending")
            or data.get("desired") == "running" and not data.get("runtime_started")):
        return "warning"
    if data.get("check_pending"):
        return "progress"
    if operation in {"stop", "start", "restart"} and "service_state" in data:
        return "success"
    if operation in {"status", "show", "list"} and data.get("runtime_started"):
        return "ready"
    return "heading"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv and not terminal.interactive():
        print(__version__)
        return 0
    structured = "--json" in argv
    operation = "unknown"
    try:
        args = parser().parse_args(argv)
        if args.operation is None:
            if args.json or not terminal.interactive():
                raise terminal.Guidance("usage", "Choose a command.", NextStep("See all commands", literal="buzz-server --help"))
            args.operation = "home"
        operation = args.operation
        structured = args.json
        prefix = release.location()
        ordinary = operation not in ("install", "update", "uninstall", "version", "licenses", "account-plan")
        # Never delay a stop or interrupt inspection, setup or a reply check.
        if operation in release.OFFER_COMMANDS:
            release.before_command(prefix, operation, structured,
                                   sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty(),
                                   args.state_dir, args.unit_dir, argv)
        guard = release.locked(prefix, shared=True) if prefix and ordinary else contextlib.nullcontext()
        with guard, terminal.session(verbose=args.verbose):
            if prefix and ordinary:
                m = release.manifest(prefix)
                release.binding(m, args.state_dir, args.unit_dir)
            data = execute(args)
        if structured:
            print(json.dumps({"schema_version": 1, "operation": operation, "ok": True, "data": data}, sort_keys=True))
        else:
            message = render(operation, data, verbose=args.verbose)
            if message:
                if operation in {"setup", "check", "senders"} and terminal.interactive():
                    print()
                print(message)
            if operation in ("doctor", "status") and os.path.lexists(Path(args.unit_dir) / release.RETIRED_UNIT):
                terminal.notice(f"Warning: {release.RETIRED_UNIT} is still installed and may keep restarting. "
                                "Follow\n  https://github.com/j2-ms/buzz-server/blob/main/docs/desktop.md#already-upgraded",
                                kind="warning")
        return 0
    except KeyboardInterrupt:
        code, message = "interrupted", "Interrupted. Check the current state with\n  buzz-server fleet"
        if operation == "update" and not args.auto:
            message = "Update interrupted. Check the active version with the same launcher before retrying."
            location = args.prefix or release.location()
            if location:
                path = str(Path(location).absolute() / "bin/buzz-server")
                if path.isprintable():
                    message += f"\n  {shlex.quote(path)} --version"
        if operation == "prepare":
            message = "Some tools may already be installed. Continue with\n  buzz-server prepare"
        if operation == "inputs":
            if args.inputs_operation == "export":
                message = ("Export interrupted. If the new file exists, compare its SHA-256 with the approved "
                           "set before transferring it. Otherwise retry with a new name.\n  sha256sum -- FILE")
            else:
                message = ("Interrupted. If the prepared directory exists, check it before retrying. "
                           "Existing files won't be replaced.\n  buzz-server inputs verify DIR")
        if operation == "purge":
            from . import purge
            message = ("Local removal interrupted. Keep the agent offline. Check what remains with\n"
                       f"  {purge.command(args, 'preview')}")
        if operation == "setup":
            message = terminal.interrupted_setup(args)
        if operation == "check":
            message = f"Reply check interrupted. Continue with\n  buzz-server check {args.id}"
        if operation == "senders":
            message = f"Review interrupted. Check the saved policy with\n  buzz-server status {args.id}"
    except Error as e:
        code, message = e.code, e
    except (OSError, UnicodeError, ValueError, TypeError, KeyError):
        code, message = "local_failure", "Local state or prerequisite operation failed. Check private file ownership, permissions, free space and the documented configuration; no raw diagnostic content is returned."
    if structured:
        print(json.dumps({"schema_version": 1, "operation": operation, "ok": False, "error": {"code": code, "message": str(message)}}, sort_keys=True), file=sys.stderr)
    else:
        heading = "Error"
        actions = []
        if isinstance(message, terminal.Guidance):
            actions.extend(message.actions)
            message = message.detail
        else:
            message = str(message)
        if operation == "doctor":
            heading = "Dedicated-account preflight failed" if args.account else "Local preflight failed"
            message += f"\nPreflight did not complete. {DOCTOR_SCOPE}"
        elif operation == "update":
            heading = "Could not change interactive update offers" if args.auto else "Buzz Server update failed"
        elif operation == "setup" and args.id and code == "stop_unverified":
            message = f"I couldn't confirm that {args.id} is stopped and automatic starts are off."
            actions.append(NextStep("Check the service before resuming", literal=f"buzz-server status {args.id}"))
        elif (operation == "setup" and not actions and getattr(args, "setup_step", None) == "start"
              and code in {"account_command_failed", "local_failure", "start_unverified"}):
            # A failed acknowledgement doesn't tell us whether the service started.
            message = f"I couldn't confirm that {args.id} started."
            actions.append(terminal.check_start(args.id))
        elif operation == "setup" and args.id and f"buzz-server setup {args.id}" not in message and code in {
                "prerequisite_missing", "setup_paused", "provider_changed", "account_command_failed", "private_input",
                "local_failure", "stage_failed", "setup_progress", "dependency_refused"}:
            account = args.account if re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", args.account or "") else None
            if code == "account_command_failed" and account:
                actions.append(NextStep("To check Pi permissions with sudo, run",
                                        literal=f"buzz-server doctor --account {account} --harness pi --check-access"))
            option = f" --account {account}" if account and code in {"prerequisite_missing", "setup_paused"} else ""
            retry = "When the account and host are ready, run" if code == "prerequisite_missing" else "To continue, run"
            actions.append(NextStep(retry, literal=f"buzz-server setup {args.id}{option}"))
        elif code == "not_found":
            message = "I couldn't find that agent here."
            actions.append(NextStep("Check your login and run", literal="buzz-server fleet"))
        line = f"{heading} [{code}]: {message}"
        if operation != "logs" and sys.stderr.isatty():
            if code in {"interrupted", "inference_cancelled"}:
                print(file=sys.stderr)
            kind = "warning" if code in {"interrupted", "inference_cancelled", "account_incomplete"} else "error"
            line = terminal.cue(line, kind, stream=sys.stderr)
        if actions:
            line += "\n\n" + terminal.steps(*actions, stream=sys.stderr)
        print(line, file=sys.stderr)
    return 1
