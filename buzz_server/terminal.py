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
from .storage import Store, agent_id


_sudo_notice = ContextVar("sudo_notice", default=None)


@contextmanager
def session(*, verbose):
    """Explain sudo once per job. Every authorization still runs as usual."""
    token = _sudo_notice.set(None if verbose else True)
    try:
        yield
    finally:
        _sudo_notice.reset(token)


def explain_sudo():
    if _sudo_notice.get() is not False:
        progress("Sudo may ask for your Linux password.")
        if _sudo_notice.get() is True:
            _sudo_notice.set(False)


def interactive():
    return all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))


def require_terminal():
    if not interactive():
        raise Error("interactive_required", "Open a private terminal for this step. "
                    "Keep input and output on the terminal and omit --json.")


def wrap(text, *, width=None):
    """Preserve line breaks, indentation, public keys and copyable commands."""
    width = width or max(32, min(76, shutil.get_terminal_size().columns))
    lines = []
    for line in text.split("\n"):
        indent = line[:len(line) - len(line.lstrip())]
        if len(line) <= width or line.lstrip().startswith("buzz-server "):
            lines.append(line)
        else:
            lines.append(textwrap.fill(line, width, subsequent_indent=indent,
                                       break_long_words=False, break_on_hyphens=False))
    return "\n".join(lines)


def say(text="", *, literal=False):
    print(text if literal else wrap(text), flush=True)


def progress(text):
    if interactive():
        print(wrap(text), file=sys.stderr, flush=True)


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
            print(wrap(label), end=" ", flush=True)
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


def ask(label, default=None, *, hidden=False):
    suffix = f" [{default}]" if default is not None else ""
    try:
        if hidden:
            value = _private_line(label + suffix)
        else:
            value = input(wrap(label + suffix) + " ")
    except EOFError:
        raise KeyboardInterrupt from None
    return default if not value and default is not None else value


def confirm(label):
    while True:
        answer = ask(label + " [y/N]").strip().lower()
        if answer in ("y", "yes"):
            return True
        if answer in ("", "n", "no"):
            return False
        say("Enter y for yes or press Enter for no.")


def _choose_id(args):
    from . import fleet
    if args.id:
        return args.id
    report = fleet.home(args)
    pending = report["setups"]
    if not report["complete"] and not pending and report["warnings"] != ["state_missing"]:
        raise Error("inventory_incomplete", "I couldn't check the whole fleet. Check this login and "
                    "run buzz-server fleet before choosing an ID.")
    if pending and not args.account and not args.instructions:
        for ident, step in pending.items():
            if confirm(f"{step} {ident}?"):
                args.resuming = True
                return ident
        if not report["complete"]:
            raise Error("inventory_incomplete", "Finish the interrupted setup or check buzz-server fleet.")
    elif not report["complete"] and report["warnings"] != ["state_missing"]:
        raise Error("inventory_incomplete", "Check buzz-server fleet and finish any interrupted setup first.")
    elif report["warnings"] == ["state_missing"]:
        say("No state directory here. If you already have agents, check your login before continuing.")
    if report["agents"]:
        say("Add an agent with its own Linux account, Buzz key and model access.")
    else:
        say("Let's get a reply in Buzz. Ctrl+C pauses.")
    default = None if report["agents"] else "scout"
    if args.account:
        guess = args.account.removeprefix("buzz-")
        if re.fullmatch("[a-z][a-z0-9-]{0,39}", guess):
            default = guess
    while True:
        try:
            return agent_id(ask("Short ID for terminal commands", default).strip())
        except Error as exc:
            say(str(exc))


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
            problems.append(pi_tools.describe(tools, verbose=verbose))
        raise Error("prerequisite_missing", "\n".join(problems))
    if not tools["ready"]:
        if not pi_tools.prepare(verbose=verbose, state_dir=state_dir):
            raise Error("setup_paused", "Host installation declined. No agent was started.")
    elif verbose:
        say(pi_tools.describe(tools, verbose=True))
    if user != accounts.account(account):
        accounts.refused()
    return user


def _public_key(*, optional=False):
    from .identity import operator_public_key
    say("Copy your public key from your Buzz profile. Keep the private key on your device.")
    while True:
        label = "Your public key (npub or hex, hidden)" + (" or Enter to skip" if optional else "")
        raw = ask(label, hidden=True).strip()
        if optional and not raw:
            return None
        value = operator_public_key(raw)
        if value:
            return value
        say("Use the full npub or 64 lowercase hex characters. Never paste an nsec.")


def _relay():
    while True:
        value = ask("Community relay URL (wss://…)").strip()
        try:
            if config.url(value, ("wss", "ws")) and value.isprintable():
                config.validate_relay_transport(value)
                return value
        except Error:
            pass
        say("Use a wss:// relay address without credentials, query or fragment.")


def _name(ident):
    while True:
        value = ask("Name people will see in Buzz", ident).strip()
        if value.isprintable() and 0 < len(value) <= 100:
            return value
        say("Choose a name on one line, up to 100 characters.")


def _instructions(ident, source=None):
    from .account_deployment import read_prompt
    while True:
        if not source:
            say("What should this agent do? Type one private line, or press Enter to use a file.")
            value = ask("Instructions (hidden)", hidden=True)
            if not value:
                source = ask(f"Private file, for example ~/{ident}.txt").strip()
                if not source:
                    source = None
                    continue
        if source:
            try:
                value = read_prompt(Path(source).expanduser()).decode("utf-8")
            except (Error, ValueError, OSError, RuntimeError):
                say("Choose a private file you own, up to 64 KiB, with UTF-8 text and Unix line endings. "
                    "Only you should have access. You can also type one private line.")
                source = None
                continue
        if value.strip() and config.text(value, 65536) and len(value.encode()) <= 65536:
            return value, Path(source).name if source else None
        say("Use non-empty UTF-8 instructions up to 64 KiB.")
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
        say(f"\nReview {binding.id} · {name} in Buzz")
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
        say(f"If SSH drops, resume with\n  buzz-server setup {binding.id}")
        answer = ask("Create this agent? [y/N/back]").strip().lower()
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
                say("Use n for name, k for key, r for relay or i for instructions.")
        else:
            say("Type y to create, back to edit, or press Enter to cancel.")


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
        raise Error("setup_unavailable", f"{args.id} was deleted. Its private data is still reserved. "
                    "Choose a new ID and a separate Linux account with buzz-server setup.")
    if doc["phase"] != "ready":
        raise Error("setup_unavailable", f"{args.id} has an unfinished change. Check buzz-server fleet {args.id}.")
    if doc.get("harness") != "pi":
        raise Error("setup_unavailable", f"{args.id} already uses {doc.get('harness', 'goose')}. "
                    f"Run buzz-server status {args.id} to see what it needs. "
                    "For a new Pi agent, choose another ID with buzz-server setup.")
    account_lifecycle.guard_edits(doc, "setup")
    iron.guard(args, doc)
    if "iron" in doc:
        raise Error("iron_required", "This agent requires Iron. Keep provider access on the proxy. "
                    f"Check buzz-server status {args.id}.")
    manager = account_lifecycle.Lifecycle(bindings.store, binding, doc=doc, interactive=True)
    manager.deployment.guard(None)
    if expected is not None and (binding, doc, manager.deployment.record) != expected:
        raise Error("setup_changed", f"{args.id} changed during setup. Review buzz-server status {args.id}.")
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


def _start(store, args, snapshot, record, manager):
    from . import first_reply
    binding, doc, _ = snapshot
    say(f"\nNext, admit {args.id} in Buzz if your community requires it.")
    say("Give the community administrator this agent public key for regular membership.")
    say(doc["identity"])
    say("Instructions for the relay administrator:\n"
        "  https://github.com/j2-ms/buzz-server/blob/main/docs/quickstart.md#admit-the-key-and-start")
    say(f"Still waiting? Press Enter to stay stopped. After admission, run\n  buzz-server setup {args.id}")
    if not confirm(f"Ready to publish the profile, start {args.id} and enable it after reboot?"):
        return {"message": f"{args.id} stays stopped. Continue with\n  buzz-server setup {args.id}"}
    manager.commands.authenticate()
    with store.lock():
        manager, current = _current(accounts.Bindings(store), args, snapshot)
        manager.supervisor.require_disabled(manager.supervisor.inspect())
        if (accounts.setup_record(store, binding.id) != record or not _recent(record, binding, current)
                or not _check_saved(manager, current, record)):
            raise Error("provider_changed", "The connection changed or its test expired. "
                        "Let's check the model again before starting.")
        result = manager.start(current)
        accounts.note_setup(store, current, "done")
    if not result["runtime_started"]:
        raise Error("start_unverified", f"I couldn't confirm local readiness. Run buzz-server status {args.id}.")
    say(f"{args.id} is running.")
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
        _guard(store, args)
        record = accounts.setup_record(store, ident)
        creating = record and record["phase"] == "creating"
        exists = os.path.lexists(bindings.path(ident))
        if os.path.lexists(store.directory(ident)):
            raise Error("already_exists", f"{ident} already has data under this login. Check buzz-server fleet.")
        if (exists or record) and args.instructions:
            raise Error("already_exists", f"Continuing keeps the original instructions. Omit --instructions. "
                        f"To change them separately, see buzz-server prompt activate --help.")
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
                    action = (f"Retry with buzz-server start {ident} or cancel with buzz-server stop {ident}."
                              if report["service_state"] == "inactive" else f"Check buzz-server status {ident}.")
                    raise Error("start_unverified", f"{ident} was asked to run but isn't ready. {action}")
            else:
                manager.supervisor.require_disabled(manager.supervisor.inspect())
    if exists and not creating and doc["desired"] == "running":
        say(f"{ident} is already running. No settings changed.")
        return first_reply.guide(store, ident, verbose=args.verbose)
    if creating:
        accounts.check_setup_worker(record)
        account = record["binding"]["account"]
        if args.account and args.account != account:
            accounts.refused()
    elif exists:
        account = selected.account
    else:
        suggested = "buzz-" + ident if len(ident) <= 27 else None
        if not args.account:
            say("Use the separate login your host administrator set up for this agent.")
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
            return {"message": "Discarded. No agent created."}
    elif creating:
        if binding.document() != record["binding"]:
            accounts.refused()
        if not getattr(args, "resuming", False) and not confirm(
                f"Continue creating {ident} as {account} with the same approved instructions?"):
            return {"message": f"Paused. Continue with buzz-server setup {ident}"}
    if not exists or creating:
        with store.lock():
            _guard(store, args)
            if not creating:
                record = accounts.approve_setup(bindings, binding, *choices)
            manager, doc = accounts.setup_creation(bindings, binding, record, reserve=True)
            expected = doc, manager.deployment.record
        with recovery_deployment.prepare_pi(manager, doc, record) as files:
            with store.lock():
                _guard(store, args)
                accounts.publish_setup(bindings, binding, record, expected, files)
                manager, doc = _current(bindings, args)
                snapshot = (manager.binding, doc, manager.deployment.record)
        say(f"{ident} is saved and stopped. Its Buzz key is ready.")
        say(f"Approved instructions · {manager.deployment.report(False)['prompt_revision']}")
        say(f"Match this revision later with\n  buzz-server status {ident}")
    else:
        revision = manager.deployment.report(False)["prompt_revision"]
        source = f"approved snapshot {revision}" if revision else "configured instructions"
        policy = config.sender_summary(doc)["mode"]
        say(f"{ident} is stopped. Keeping its key, {source} and {policy} access.")
        say(f"Pi can run commands and change files as {account} without asking.")
    reuse = False
    if _recent(record, binding, doc):
        manager.commands.authenticate()
        with store.lock():
            manager, doc = _current(bindings, args, snapshot)
            reuse = accounts.setup_record(store, ident) == record and _check_saved(manager, doc, record)
        if reuse:
            say("This model answered in the last 15 minutes. Its settings are unchanged.")
        else:
            say("The saved connection changed. Let's check the model again.")
    if not reuse:
        record = {}
        pi_provider.connect(store, ident, expected=snapshot, verbose=args.verbose, admission=record)
        say("The model answered. Connection saved privately.")
        if not _recent(record, binding, doc):
            raise Error("provider_changed", "I couldn't confirm the saved connection. The agent stays stopped.")
    return _start(store, args, snapshot, record, manager)
