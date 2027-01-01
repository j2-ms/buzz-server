"""The operator's setup conversation and shared line-oriented terminal prompts."""
from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
import re
import shutil
import sys
import textwrap
import time
from urllib.parse import urlsplit

from . import __version__, accounts, config
from .errors import Error
from .shared_cli import Answer, Command, Field, NextStep, Question, Renderer, Section
from .storage import Store, agent_id


ADMISSION_URL = "https://github.com/j2-ms/buzz-server/blob/main/docs/quickstart.md#admit-the-key-and-start"
_sudo_notice = ContextVar("sudo_notice", default=None)
_started = ContextVar("terminal_started", default=True)


@contextmanager
def session(*, verbose):
    """Separate steps within a job, without a blank line at the shell prompt."""
    token = _sudo_notice.set(None if verbose else True)
    started = _started.set(False)
    try:
        yield
    finally:
        _started.reset(started)
        _sudo_notice.reset(token)


def explain_sudo():
    if _sudo_notice.get() is not False:
        progress("Sudo may ask for your Linux password.")
        if _sudo_notice.get() is True:
            _sudo_notice.set(False)


def interactive():
    return all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))


def _decision_line():
    # Linux canonical mode returns one line per read. Keep its ending so a
    # disconnect or Ctrl+D after an affirmative fragment is never approval.
    return os.read(sys.stdin.fileno(), 4096)


def require_terminal():
    if not interactive():
        raise Error("interactive_required", "Open a private terminal for this step. "
                    "Keep input and output on the terminal and omit --json.")


def columns():
    return max(32, min(76, shutil.get_terminal_size().columns))


def renderer(stream=None, *, width=None, interactive=False):
    """Use a plain renderer unless the caller explicitly selects a terminal."""
    return Renderer(width=width or columns(), terminal=stream is not None and stream.isatty(),
                    interactive=interactive)


def steps(*items, stream=None, width=None):
    """Render complete commands, URLs or other copyable values without reflow."""
    return renderer(stream, width=width).render(Section(steps=items)).removesuffix("\n")


def literal_row(value):
    # The shared renderer withholds a whole unsafe literal. Removing control
    # characters could silently change the value the operator copies.
    return steps(NextStep("", literal=value)).removeprefix("  ")


class Guidance(Error):
    """A handled error with separate, trusted follow-up actions for people."""

    def __init__(self, code, detail, *actions):
        self.detail, self.actions = detail, actions
        # Scripts receive the same fixed text and commands at every width.
        super().__init__(code, "\n".join([detail, *(f"{a.title}\n  {a.literal}" for a in actions)]))


def copy_line(line):
    """Compatibility for older multiline messages. New rows specify their type."""
    return (line.lstrip().startswith(("buzz-server ", "buzz messages send ", "https://", "sha256sum ",
                                      "Reply in this thread with only this code "))
            or line.startswith("  ") and "/bin/buzz-server" in line
            or re.fullmatch(r"\s*[0-9a-f]{64}", line) is not None)


def wrap(text, *, width=None, hanging=0):
    """Preserve line breaks, indentation, public keys and copyable commands."""
    width = width or columns()
    lines = []
    for line in text.split("\n"):
        indent = line[:len(line) - len(line.lstrip())]
        if len(line) <= width or copy_line(line):
            lines.append(line)
        else:
            lines.append(textwrap.fill(line, width, subsequent_indent=indent + " " * hanging,
                                       break_long_words=False, break_on_hyphens=False))
    return "\n".join(lines)


# Use terminal foreground colors, never assume a background. The words and
# spacing have to stand on their own in a plain terminal or a captured log.
TONES = {"progress": "1;36", "success": "1;32", "warning": "1;33", "error": "1;31",
         "question": "1", "heading": "1", "section": "1;36", "ready": "1;32"}
SYMBOLS = {"progress": ("…", "..."), "success": ("✓", "+"), "warning": ("!", "!"),
           "error": ("×", "x"), "question": ("?", "?")}


def styled(stream):
    return (stream.isatty() and "NO_COLOR" not in os.environ
            and os.environ.get("TERM", "").lower() not in {"", "dumb", "unknown"})


def paint(text, tone="1", *, stream=None):
    stream = sys.stdout if stream is None else stream
    return f"\033[{tone}m{text}\033[0m" if styled(stream) else text


def cue(text, kind, *, stream=None, width=None):
    """Style a logical message, including its wraps. Never decorate copy lines."""
    stream = sys.stdout if stream is None else stream
    if not styled(stream):
        return wrap(text, width=width)
    symbol = ""
    if kind in SYMBOLS:
        mark, fallback = SYMBOLS[kind]
        try:
            mark.encode(getattr(stream, "encoding", None) or "ascii")
        except UnicodeError:
            mark = fallback
        if os.environ.get("TERM", "").lower().startswith(("linux", "vt")):
            mark = fallback
        symbol = mark + " "
    # Break the text into logical lines *before* wrapping. Control sequences
    # never take up columns or leak onto a following command or prompt.
    lines = []
    for index, line in enumerate(text.split("\n")):
        if line and not copy_line(line) and (index == 0 or kind in {"warning", "error"}):
            prefix = symbol if index == 0 else ""
            message = wrap(prefix + line, width=width, hanging=len(prefix))
            lines.append(paint(message, TONES[kind], stream=stream))
        else:
            lines.append(wrap(line, width=width))
    return "\n".join(lines)


class Report:
    """Line-oriented results with optional section headings and field labels."""

    def __init__(self, title, kind="heading"):
        self.terminal = interactive()
        self.lines = []
        self.line(title, kind)

    def line(self, text, kind=None, *, literal=False):
        if literal:
            text = literal_row(text)
        elif self.terminal:
            text = cue(text, kind) if kind else wrap(text)
        self.lines.append(text)

    def command(self, command):
        self.lines.append(renderer().render(Section(commands=[Command(command)])).removesuffix("\n"))

    def step(self, title, value):
        self.action(NextStep(title, literal=value))

    def action(self, step):
        self.lines.append(steps(step, stream=sys.stdout if self.terminal else None))

    def section(self, title):
        self.lines.append("")
        self.lines.append(renderer(sys.stdout if self.terminal else None).render(Section(title)).removesuffix("\n"))

    def rows(self, messages):
        for text, kind in messages:
            self.line(text, kind)

    def field(self, label, value, *, literal=False):
        if not self.terminal:
            self.lines.append(f"{label}: {literal_row(value) if literal else value}")
        elif literal:
            self.lines.append(paint(label))
            self.line(value, literal=True)
        else:
            self.lines.append(renderer(sys.stdout).render(Section(fields=[Field(label, str(value))])).removesuffix("\n"))

    def __str__(self):
        return "\n".join(self.lines)


def say(text="", *, literal=False, kind=None):
    if not text and not _started.get():
        return
    _started.set(True)
    if kind:
        text = cue(text, kind)
    elif not literal:
        text = wrap(text)
    print(text, flush=True)


def say_step(title, value):
    say(steps(NextStep(title, literal=value), stream=sys.stdout), literal=True)


def choices(options):
    """Keep each short answer next to its explanation, even when that wraps."""
    width = max(map(len, options)) + 2
    for label, detail in options.items():
        row = wrap(f"  {label:<{width}}{detail}", hanging=width)
        say(row.replace(label, paint(label), 1), literal=True)


def notice(text, *, kind="progress"):
    """Write to stderr when requested by a command, preserving plain redirected output."""
    if sys.stderr.isatty():
        _started.set(True)
        text = cue(text, kind, stream=sys.stderr)
    print(text, end=" " if kind == "question" else "\n", file=sys.stderr, flush=True)


def progress(text, *, kind="progress"):
    if interactive():
        notice(text, kind=kind)


def install_consent(*, default=False):
    """An empty, completed line can accept the stated default. EOF never does."""
    line = _decision_line()
    answer = line.strip().lower()
    return line.endswith(b"\n") and (answer in (b"y", b"yes") or default and not answer)


def _question(label):
    gap = "\n" if _started.get() else ""
    _started.set(True)
    print(gap + cue(label, "question"), end=" ", flush=True)


def _private_line(label):
    # Never use input(), readline history or getpass's echoing fallback here.
    # Change echo *before* the prompt. Flush pasted extra lines on return so
    # they cannot also approve a later question.
    import termios
    require_terminal()
    try:
        fd = sys.stdin.fileno()
        original = termios.tcgetattr(fd)
        mode = original.copy()
        mode[3] |= termios.ICANON
        mode[3] &= ~(termios.ECHO | termios.ECHONL)
        try:
            termios.tcsetattr(fd, termios.TCSAFLUSH, mode)
            _question(label)
            value = os.read(fd, 4096)
        finally:
            termios.tcsetattr(fd, termios.TCSAFLUSH, original)
            print(flush=True)
    except (termios.error, OSError, ValueError):
        raise Error("private_input", "Could not read privately. Use a private Linux terminal and retry.") from None
    if not value.endswith(b"\n"):
        raise KeyboardInterrupt
    if len(value) >= 4096:
        raise Error("private_input", "That line was too long for the terminal. Use a shorter value or a private file.")
    try:
        return value[:-1].decode("utf-8")
    except UnicodeError:
        raise Error("private_input", "Use a terminal with UTF-8 text.") from None


def ask(label, default=None, *, hidden=False, decision=False):
    suffix = f" [{default}]" if default is not None else ""
    try:
        if hidden:
            value = _private_line(label + suffix)
        else:
            # Return to Python between the terminal write and the blocking
            # read. Ctrl+C arriving as the prompt appears must be handled
            # before a C-level input(prompt) could block waiting for a line.
            _question(label + suffix)
            if decision:
                line = _decision_line()
                if not line.endswith(b"\n"):
                    raise KeyboardInterrupt
                value = line[:-1].decode("utf-8", errors="replace")
            else:
                value = input("")
    except EOFError:
        raise KeyboardInterrupt from None
    return default if not value and default is not None else value


def confirm(label):
    while True:
        answer = ask(label + " [y/N]", decision=True).strip().lower()
        if answer in ("y", "yes"):
            return True
        if answer in ("", "n", "no"):
            return False
        say("Enter y for yes or press Enter for no.", kind="warning")


def review(question):
    """Only a complete yes to this review lets the caller recheck and act."""
    view = renderer(sys.stdout, interactive=interactive())
    answer = view.ask(question, sys.stdout, _decision_line)
    if answer is Answer.INTERRUPTED:
        raise KeyboardInterrupt
    if answer is Answer.NOT_ASKED:
        raise Error("interactive_required", "I couldn't show the review. Use a private terminal and retry.")
    return answer is Answer.YES


def _new_answers(args):
    if getattr(args, "setup_step", None) != "collect":
        args.setup_step = "collect"
        say("Setup saves your answers when you approve creation. Until then, Ctrl+C discards them.")


DISCARDED = "Setup answers discarded. No agent created. Any installed host tools stay in place."


def resume(ident):
    return NextStep(f"Continue setting up {ident}", literal=f"buzz-server setup {ident}")


def check_start(ident):
    return NextStep(f"Check {ident} before retrying", literal=f"buzz-server status {ident}")


def cancel_start(ident):
    return NextStep("To cancel startup and disable automatic starts", literal=f"buzz-server stop {ident}")


def paused(ident, phase):
    report = Report(accounts.setup_summary(ident, phase))
    report.action(resume(ident))
    return report


def interrupted_setup(args):
    """Only describe confirmed steps. Approval and start can lose their acknowledgement."""
    step, ident = getattr(args, "setup_step", None), args.id
    if step == "collect":
        command = "buzz-server setup" + (f" {ident}" if ident else "")
        return Guidance("interrupted", DISCARDED, NextStep("Start again", literal=command))
    if not ident:
        return Guidance("interrupted", "Setup interrupted.", NextStep("Check saved steps", literal="buzz-server"))
    if step == "creating":
        return Guidance("interrupted", accounts.setup_summary(ident, step), resume(ident))
    if step in {"connect", "admit"}:
        return Guidance("interrupted", "Last confirmed before the pause\n" + accounts.setup_summary(ident, step),
                        resume(ident))
    if step == "check":
        return Guidance("interrupted", "Reply check paused.",
                        NextStep("Continue the same check", literal=f"buzz-server check {ident}"))
    if step == "start":
        return Guidance("interrupted", "I couldn't confirm the start.", check_start(ident))
    if step == "saving":
        try:
            store = Store(args.state_dir, create=False)
            if accounts.pending_approval(store, ident, accounts.setup_record(store, ident)):
                return Guidance("interrupted", accounts.setup_summary(ident, "creating"), resume(ident))
        except (Error, OSError, TypeError, ValueError, KeyError, RecursionError):
            pass
        return Guidance("interrupted", "I couldn't confirm that setup was saved.",
                        NextStep(f"Check {ident} before retrying", literal="buzz-server fleet"))
    return Guidance("interrupted", "Setup interrupted.",
                    NextStep(f"Check the saved state for {ident}", literal=f"buzz-server status {ident}"))


def _choose_id(args):
    from . import fleet
    if args.id:
        return args.id
    report = fleet.home(args)
    pending = report["setups"]
    if not report["complete"] and not pending and report["warnings"] != ["state_missing"]:
        raise Error("inventory_incomplete", "I couldn't check the whole fleet. Before choosing an ID, "
                    "check this login and run\n  buzz-server fleet")
    if pending and not args.account and not args.instructions:
        for ident, step in pending.items():
            action = {"creating": "Continue the approved setup for", "connect": "Connect a model for",
                      "admit": "Continue before starting"}[step]
            if confirm(f"{action} {ident}?"):
                args.resuming = True
                return ident
        if not report["complete"]:
            raise Error("inventory_incomplete", "Finish the interrupted setup or check\n  buzz-server fleet")
    elif not report["complete"] and report["warnings"] != ["state_missing"]:
        raise Error("inventory_incomplete", "Finish any interrupted setup first. Check\n  buzz-server fleet")
    elif report["warnings"] == ["state_missing"]:
        say("No state directory here. If you already have agents, check your login before continuing.")
    if report["agents"]:
        say("Add an agent with its own Linux account, Buzz key and model access.")
    else:
        say("Let's get a reply in Buzz.", kind="heading")
    _new_answers(args)
    default = None if report["agents"] else "scout"
    if args.account:
        guess = args.account.removeprefix("buzz-")
        if re.fullmatch("[a-z][a-z0-9-]{0,39}", guess):
            default = guess
    while True:
        try:
            return agent_id(ask("Short ID for terminal commands", default).strip())
        except Error as exc:
            say(str(exc), kind="warning")


def _missing_tools(fresh):
    tools = ["sudo", "env", "openssl", "python3"]
    if fresh:
        tools += ["cmp", "dpkg-deb", "install", "ln", "mv", "rm", "sync"]
    return [name for name in tools if not os.access("/usr/bin/" + name, os.X_OK)]


def _check_host(account, *, state_dir, fresh, verbose):
    from . import account_process, dependencies, pi_tools
    progress("Checking the account, services and Pi…")
    problems = []
    try:
        user = accounts.account(account, diagnose="setup")
    except Error as exc:
        problems.append(str(exc))
    if fresh:
        try:
            dependencies.supported()
        except Error as exc:
            problems.append(str(exc))
    if missing := _missing_tools(fresh):
        problems.append("Ask the host administrator to provide these tools in /usr/bin for your login.\n  "
                        + ", ".join(missing))
    if not account_process.system_manager_available():
        problems.append("Ask the host administrator to check systemd, the service manager on this host.")
    tools = pi_tools.plan(state_dir)
    if tools["blocked"] or problems:
        if not tools["ready"]:
            problems.append(pi_tools.describe(tools, verbose=verbose, retry=False))
        raise Error("prerequisite_missing", "\n".join(problems))
    if not tools["ready"]:
        if not pi_tools.prepare(verbose=verbose, state_dir=state_dir):
            raise Error("setup_paused", "Host installation declined. No agent was started.")
    elif verbose:
        say(pi_tools.describe(tools, verbose=True), kind="success")
    elif fresh:
        say("Shared Pi tools already installed.", kind="success")
    if user != accounts.account(account):
        accounts.refused()
    return user


def sender_access(policy):
    """The configured Buzz owner may be someone other than the Linux operator."""
    count = policy["allowlist_count"]
    keys = "key" if count == 1 else "keys"
    who = {"owner-only": "the configured owner and verified same-owner agents",
           "selected": (f"the configured owner plus {count} explicit {keys}" if count else
                        "just the configured owner (0 explicit keys)"),
           "allowlist": f"the configured owner, verified same-owner agents and {count} listed {keys}",
           "anyone": "any eligible sender in joined channels"}
    return f"{policy['mode']} · {who[policy['mode']]}"


def _public_key(*, optional=False, approved_owner=False):
    from .identity import operator_public_key
    if approved_owner:
        say("Use the owner's public key you approved independently. This can be someone else's Buzz profile. "
            "Keep all private keys on their original devices.")
    else:
        say("Copy your public key from your Buzz profile. Keep the private key on your device.")
    while True:
        label = ("Owner's" if approved_owner else "Your") + " public key (npub or hex, hidden)"
        if optional:
            label += " or Enter to skip"
        raw = ask(label, hidden=True).strip()
        if optional and not raw:
            return None
        value = operator_public_key(raw)
        if value:
            return value
        say("Use the full npub or 64 lowercase hex characters. Never paste an nsec.", kind="warning")


def _relay():
    while True:
        value = ask("Community relay URL (wss://…)").strip()
        try:
            if config.url(value, ("wss", "ws")) and value.isprintable():
                config.validate_relay_transport(value)
                return value
        except Error:
            pass
        say("Use a wss:// relay address without credentials, query or fragment.", kind="warning")


def _name(ident):
    while True:
        value = ask("Name people will see in Buzz", ident).strip()
        if value.isprintable() and 0 < len(value) <= 100:
            return value
        say("Choose a name on one line, up to 100 characters.", kind="warning")


def _instructions(ident, source=None):
    from .account_deployment import read_prompt
    while True:
        if not source:
            say("What should this agent do? Type one private line, or press Enter to use a file.")
            value = ask("Instructions (hidden)", hidden=True)
            if not value:
                source = ask(f"Private file (hidden), for example ~/{ident}.txt", hidden=True).strip()
                if not source:
                    source = None
                    continue
        if source:
            try:
                value = read_prompt(Path(source).expanduser()).decode("utf-8")
            except (Error, ValueError, OSError, RuntimeError):
                say("Choose a private file you own, up to 64 KiB, with UTF-8 text and Unix line endings. "
                    "Only you should have access. You can also type one private line.", kind="warning")
                source = None
                continue
        if value.strip() and config.text(value, 65536) and len(value.encode()) <= 65536:
            return value, Path(source).name if source else None
        say("Use non-empty UTF-8 instructions up to 64 KiB.", kind="warning")
        source = None


def _previous(store):
    # Offer only the operator's public choices, never another account's access.
    root = store.root / "setup"
    if not os.path.lexists(root):
        return None
    from . import account_lifecycle
    from .storage import private_dir
    bindings = accounts.Bindings(store)
    choices = set()
    with store.lock():
        for path in private_dir(root, create=False).glob("*.json"):
            try:
                record = accounts.setup_record(store, path.stem)
                if not record or record["phase"] == "creating" or "owner" not in record:
                    continue
                doc = account_lifecycle.load(bindings, path.stem)
                if (doc["phase"] != "ready" or "retired" in doc or "hold" in doc
                        or any(k.endswith("_pending") for k in doc)
                        or not _matches(record, bindings.load(path.stem), doc)):
                    continue
                # A hostname alone is ambiguous for communities with separate paths.
                if urlsplit(record["relay"]).path not in ("", "/"):
                    continue
                choices.add((record["owner"], record["relay"]))
            except (Error, OSError, ValueError):
                continue
    if len(choices) == 1:
        owner, relay = choices.pop()
        if confirm(f"Use your public owner key {owner[:8]}…{owner[-4:]} and {relay} again?"):
            return owner, relay


def _collect(args, store, binding):
    name = _name(binding.id)
    owner, relay = _previous(store) or (_public_key(), _relay())
    prompt, filename = _instructions(binding.id, args.instructions)
    while True:
        say()
        say(f"Review {binding.id} · {name} in Buzz", kind="heading")
        say(f"  Pi can run commands and change files as {binding.account} without asking.")
        say(f"  On {urlsplit(relay).netloc}, only you ({owner[:6]}…{owner[-4:]}) and your verified agents can direct it.")
        label = accounts.file_label(filename)
        origin = accounts.setup_origin({"file": filename is not None, "name": label})
        say(f"  Save {origin} privately ({len(prompt.encode()):,} bytes).")
        if label:
            say("  Status will show this filename and the approved revision.")
        say(f"  Use sudo to install worker {__version__} and verified tools. Leave it stopped.")
        if args.verbose:
            say("Missing worker tools come from pinned Buzz and Goose releases on GitHub. "
                "The system service runs as the dedicated login. No new Linux account or sudo grant.")
        say_step("After approval, resume this same agent with", f"buzz-server setup {binding.id}")
        answer = ask("Create this agent? [y/N/back]", decision=True).strip().lower()
        if answer in ("y", "yes"):
            return name, owner, relay, prompt, filename
        if answer in ("", "n", "no"):
            return None
        if answer in ("back", "b"):
            field = ask("Change [n]ame, [k]ey, [r]elay or [i]nstructions?").strip().lower()
            if field in ("name", "n"):
                name = _name(name)
            elif field in ("key", "k"):
                owner = _public_key()
            elif field in ("relay", "r"):
                relay = _relay()
            elif field in ("instructions", "i"):
                prompt, filename = _instructions(binding.id)
            else:
                say("Use n for name, k for key, r for relay or i for instructions.", kind="warning")
        else:
            say("Type y to create, back to edit, or press Enter to cancel.", kind="warning")


def _guard(store, args):
    from . import adoption, recovery
    adoption.guard(store, args)
    recovery.guard(store, args)


def _current(bindings, args, expected=None):
    """Always compare operator data again after time away from the terminal."""
    from . import account_lifecycle, iron
    _guard(bindings.store, args)
    binding = bindings.load(args.id)
    doc = account_lifecycle.load(bindings, args.id)
    if doc["phase"] == "deleted":
        raise Error("setup_unavailable", f"{args.id} was deleted.\nIts private data is still reserved. "
                    "Choose a new ID and a separate Linux account with\n  buzz-server setup")
    if doc["phase"] != "ready":
        raise Error("setup_unavailable", f"{args.id} has an unfinished change. Check\n  buzz-server fleet {args.id}")
    if doc.get("harness") != "pi":
        raise Error("setup_unavailable", f"{args.id} already uses {doc.get('harness', 'goose')}. "
                    f"See what it needs with\n  buzz-server status {args.id}\n"
                    "For a new Pi agent, choose another ID with\n  buzz-server setup")
    account_lifecycle.guard_edits(doc, "setup")
    iron.guard(args, doc)
    if "iron" in doc:
        raise Error("iron_required", "This agent requires Iron. Keep provider access on the proxy. "
                    f"Check\n  buzz-server status {args.id}\n"
                    "Follow the Iron guide for startup and verification\n"
                    "  https://github.com/j2-ms/buzz-server/blob/main/docs/iron.md#start-and-verify-traffic")
    manager = account_lifecycle.Lifecycle(bindings.store, binding, doc=doc, interactive=True)
    manager.deployment.guard(None)
    if expected is not None and (binding, doc, manager.deployment.record) != expected:
        raise Error("setup_changed", f"{args.id} changed during setup. Review\n  buzz-server status {args.id}")
    return manager, doc


def _matches(record, binding, doc):
    return (record and record["identity"] == doc["identity"] and record["revision"] == doc["revision"]
            and record["binding"] == binding.document())


def _recent(record, binding, doc):
    return (_matches(record, binding, doc) and record["phase"] == "admit"
            and 0 <= time.time() - record["tested"] < 900)


def _check_saved(manager, doc, record):
    from . import pi_provider
    # The stamp contains file metadata only. The observation does not contact
    # the provider and cannot grant permission to start the service.
    return pi_provider.request(manager, doc) == ("saved", record["stamp"])


def _model_access(ident):
    say()
    say(f"How should {ident} access its model?", kind="section")
    for label, detail in (
            ("1. Direct connection", "Store this agent's API key locally."),
            ("2. Iron Proxy", "Keep the API key on a separate host."),
            ("3. Decide later", "Leave the agent stopped for now.")):
        say("  " + label, kind="heading")
        say("     " + detail)
    while True:
        choice = ask("Your choice", "1").strip().lower()
        if choice in ("1", "direct", "direct connection"):
            return "direct"
        if choice in ("2", "iron", "iron proxy"):
            return "iron"
        if choice in ("3", "later", "decide later"):
            return "later"
        say("Choose 1 for direct, 2 for Iron or 3 to decide later.", kind="warning")


def _iron_steps(binding):
    ident = binding.id
    report = Report(f"{ident} is saved and stopped. Iron Proxy is not configured yet.")
    report.line("Keep the agent stopped. If you start it before connecting Iron, "
                "it can still use a saved direct connection.", "warning")
    report.line("  https://github.com/j2-ms/buzz-server/blob/main/docs/iron.md", literal=True)
    report.section("1. Prepare the proxy")
    report.line("Ask the proxy administrator to set the provider key and access rules. "
                "Get the proxy address, provider hostname, public CA and key placeholder.")
    report.section(f"2. Prepare the agent account · {binding.account}")
    report.line("Ask the host administrator to verify the public CA and test that direct provider access is blocked.")
    report.line("Skip direct sign-in. Use only the placeholder in Pi. Connecting Iron does not remove saved API keys.")
    report.step("Find the agent's data directory", f"buzz-server account-plan --account {binding.account} --id {ident}")
    report.section("3. Connect and check")
    report.line("Follow the guide to connect while stopped. Use --egress-restricted only after testing the block.")
    report.command(f"buzz-server iron connect {ident} --help")
    report.command(f"buzz-server status {ident}")
    report.line("Start only after status shows Iron required and you have checked community admission.")
    report.line(f"  {ADMISSION_URL}", literal=True)
    report.line("Once running, match a fresh model request to the proxy audit before confirming traffic.")
    report.command(f"buzz-server iron verify {ident}")
    return report


def _confirm_stopped(store, args, snapshot, record):
    """Recheck after a choice before reporting a safe pause."""
    with store.lock():
        manager, _ = _current(accounts.Bindings(store), args, snapshot)
        manager.supervisor.require_disabled(manager.supervisor.inspect())
        if accounts.setup_record(store, args.id) != record:
            raise Error("setup_changed", f"Setup changed while you were away. Check\n  buzz-server status {args.id}")


def _start(store, args, snapshot, record, manager):
    from . import first_reply
    binding, doc, _ = snapshot
    args.setup_step = "admit"
    say()
    say(f"{args.id} is saved and stopped.", kind="heading")
    say("Open community? Go straight to the start question. Starting does not grant membership.")
    say("If approval is required or you're unsure, ask the community administrator. "
        "Replace [community name] in this request and share only the agent's public details.")
    # Do not copy an arbitrary profile name (mentions, commands or markup)
    # or infer a community name from its potentially private relay address.
    label = accounts.file_label(record.get("name")) or "this agent"
    say()
    say(f"Please add {label} to [community name] as a regular member.\nAgent public key")
    say(literal_row(doc["identity"]), literal=True)
    say()
    say_step("For the relay administrator", ADMISSION_URL)
    say_step("Find the key later under Buzz identity", f"buzz-server show {args.id}")
    say()
    question = Question(
        review=Section(text=f"Starting {args.id} keeps the same key and instructions.",
                       steps=[NextStep("Return after admission", literal=f"buzz-server setup {args.id}")]),
        prompt=f"Ready to publish the profile, start {args.id} and enable it after reboot?",
        on_enter=f"exit with {args.id} stopped",
    )
    if not review(question):
        _confirm_stopped(store, args, snapshot, record)
        return {"message": paused(args.id, "admit")}
    manager.commands.authenticate()
    with store.lock():
        manager, current = _current(accounts.Bindings(store), args, snapshot)
        manager.supervisor.require_disabled(manager.supervisor.inspect())
        if (accounts.setup_record(store, binding.id) != record or not _recent(record, binding, current)
                or not _check_saved(manager, current, record)):
            raise Error("provider_changed", "The connection changed or its test expired. "
                        "Let's check the model again before starting.")
        args.setup_step = "start"
        result = manager.start(current)
        accounts.note_setup(store, current, "done")
    if not result["runtime_started"]:
        raise Guidance("start_unverified", "I couldn't confirm local readiness.", check_start(args.id))
    args.setup_step = "check"
    say(f"{args.id} is running.", kind="success")
    say()
    return first_reply.guide(store, args.id, owner=record.get("owner"), name=record.get("name"), verbose=args.verbose)


def setup(args):
    """Follow one binding from an approved plan to a fresh thread, never auto-start."""
    from . import account_lifecycle, adoption, first_reply, pi_provider, recovery_deployment
    require_terminal()
    if args.instructions == "":
        raise Error("invalid_config", "Choose a private file for --instructions, or omit it to type a line.")
    args.id = ident = _choose_id(args)
    store = Store(args.state_dir)
    bindings = accounts.Bindings(store)
    with store.lock():
        accounts.guard_purge(store.root, ident)
        accounts.guard_move(store, ident)
        _guard(store, args)
        record = accounts.setup_record(store, ident)
        creating = record and record["phase"] == "creating"
        exists = os.path.lexists(bindings.path(ident))
        if exists or record:
            args.setup_step = None
        if os.path.lexists(store.directory(ident)):
            raise Error("already_exists", f"{ident} already has data under this login. Check\n  buzz-server fleet")
        if (exists or record) and args.instructions:
            raise Error("already_exists", "Continuing keeps the original instructions. Omit --instructions. "
                        "To change them separately, see\n  buzz-server prompt activate --help")
        if exists:
            selected = bindings.load(ident)
            if args.account and selected.account != args.account:
                accounts.refused()
            if record and record["phase"] == "connect" and account_lifecycle.load(bindings, ident)["phase"] == "creating":
                creating = True
        elif not creating and (record or os.path.lexists(account_lifecycle.manifest_path(bindings, ident))):
            accounts.refused()
        if exists and not creating:
            manager, doc = _current(bindings, args)
            snapshot = (selected, doc, manager.deployment.record)
            if doc["desired"] == "running":
                report = manager.view(doc)
                if not report["runtime_started"]:
                    actions = ((NextStep("Retry startup", literal=f"buzz-server start {ident}"), cancel_start(ident))
                               if report["service_state"] == "inactive" else (check_start(ident),))
                    raise Guidance("start_unverified", f"{ident} was asked to run but isn't ready.", *actions)
            else:
                manager.supervisor.require_disabled(manager.supervisor.inspect())
    if exists and not creating and doc["desired"] == "running":
        args.setup_step = "check"
        say(f"{ident} is already running. No settings changed.", kind="heading")
        say()
        return first_reply.guide(store, ident, verbose=args.verbose)
    if creating:
        args.setup_step = "creating"
        accounts.check_setup_worker(record)
        account = record["binding"]["account"]
        if args.account and args.account != account:
            accounts.refused()
    elif exists:
        account = selected.account
    else:
        _new_answers(args)
        suggested = "buzz-" + ident if len(ident) <= 27 else None
        if not args.account:
            say("Use the separate login your host administrator confirmed for this agent.")
            if suggested:
                say(f"{suggested} is an example. Press Enter only if that's the login they confirmed.")
        account = args.account or ask("Existing Linux account", suggested).strip()
    args.account = account
    user = _check_host(account, state_dir=store.root, fresh=not exists or creating, verbose=args.verbose)
    binding = bindings.expected(ident, user)
    if exists and selected != binding:
        accounts.refused()
    if not exists and not creating:
        with store.lock():
            adoption.unshared(bindings, binding, None)
        choices = _collect(args, store, binding)
        if choices is None:
            discarded = Report(DISCARDED)
            discarded.step("Start again", f"buzz-server setup {ident}")
            return {"message": discarded}
    elif creating:
        if binding.document() != record["binding"]:
            accounts.refused()
        if not getattr(args, "resuming", False) and not confirm(
                f"Continue creating {ident} as {account} with the same approved instructions?"):
            return {"message": paused(ident, "creating")}
    if not exists or creating:
        with store.lock():
            _guard(store, args)
            if not creating:
                args.setup_step = "saving"
                record = accounts.approve_setup(bindings, binding, *choices)
                args.setup_step = "creating"
            manager, doc = accounts.setup_creation(bindings, binding, record, reserve=True)
            expected = doc, manager.deployment.record
        with recovery_deployment.prepare_pi(manager, doc, record) as files:
            with store.lock():
                _guard(store, args)
                accounts.publish_setup(bindings, binding, record, expected, files)
                manager, doc = _current(bindings, args)
                snapshot = (manager.binding, doc, manager.deployment.record)
        args.setup_step = "connect"
        say(f"{ident} is saved and stopped. Its Buzz key is ready.", kind="success")
        say(f"Approved instructions · {manager.deployment.report(False)['prompt_revision']}")
        say_step("Match this revision later", f"buzz-server status {ident}")
    else:
        revision = manager.deployment.report(False)["prompt_revision"]
        source = f"approved snapshot {revision}" if revision else "configured instructions"
        say(f"{ident} is stopped. Keeping its key and {source}.", kind="heading")
        say(f"Who can message · {sender_access(config.sender_summary(doc))}")
        say(f"Pi can run commands and change files as {account} without asking.")
    reuse = False
    if _recent(record, binding, doc):
        manager.commands.authenticate()
        with store.lock():
            manager, doc = _current(bindings, args, snapshot)
            manager.supervisor.require_disabled(manager.supervisor.inspect())
            reuse = accounts.setup_record(store, ident) == record and _check_saved(manager, doc, record)
        if reuse:
            say("This model answered in the last 15 minutes. Its settings are unchanged. "
                "No new test needed.", kind="success")
        else:
            say("The saved connection changed. Let's check the model again.", kind="warning")
    elif _matches(record, binding, doc) and record["phase"] == "admit":
        say("I couldn't confirm a test in the last 15 minutes. Review the connection before another test.", kind="warning")
    if not reuse:
        args.setup_step = "connect"
        access = _model_access(ident)
        if access != "direct":
            _confirm_stopped(store, args, snapshot, record)
            if access == "iron":
                return {"message": _iron_steps(binding)}
            return {"message": paused(ident, "connect")}
        record = {}
        pi_provider.connect(store, ident, expected=snapshot, verbose=args.verbose, admission=record)
        say("The model answered. Connection saved privately.", kind="success")
        if not _recent(record, binding, doc):
            raise Error("provider_changed", "I couldn't confirm the saved connection. The agent stays stopped.")
    return _start(store, args, snapshot, record, manager)
