"""Attended changes to one receiving agent's sender policy."""
import os
import re

from . import account_lifecycle, accounts, adoption, cli, config, hold, iron, recovery, resource_limits, terminal
from .errors import Error
from .identity import operator_public_key
from .storage import Store, write_json
from .supervisor import service_warnings


def describe(policy):
    return terminal.sender_access(config.sender_summary({"sender_policy": policy}))


def choose(owner):
    terminal.say()
    terminal.say("Who can wake this agent in a joined channel?", kind="section")
    terminal.choices({
        "selected": "Owner plus the keys you enter. Enter none for just the owner.",
        "owner-only": "Owner and all verified same-owner agents.",
        "allowlist": "Owner, verified same-owner agents and the keys you enter.",
        "anyone": "Any eligible sender.",
    })
    terminal.say()
    terminal.say("The owner is the configured Buzz account. Direct messages still have a separate access check.")
    while True:
        mode = terminal.ask("Mode or Enter to cancel").strip().lower()
        if not mode:
            return None
        if mode in config.SENDER_MODES:
            break
        terminal.say("Choose selected, owner-only, allowlist or anyone.", kind="warning")
    keys = []
    if mode == "selected" and owner is None:
        # A target report must never choose the principal we subsequently
        # trust for a signed thread. Guided setup already pins this key.
        terminal.say("This agent has no saved operator record of the owner's key. "
                     "Confirm the existing owner before selecting senders.")
        owner = terminal._public_key(approved_owner=True)
    if mode in {"selected", "allowlist"}:
        terminal.say("Replace the entire list. Paste one public key at a time (npub or lowercase hex). "
                     "Leave out the owner. Never paste a private key.")
        while True:
            value = terminal.ask(f"Public key {len(keys) + 1} (hidden) or Enter to finish", hidden=True).strip()
            if not value:
                break
            key = operator_public_key(value)
            if key is None or key == owner or key in keys or len(keys) >= 128:
                raise Error("invalid_config", "No settings changed. Use up to 128 distinct public keys, "
                            "leaving out the owner. Use a full npub or 64 lowercase hex characters.")
            keys.append(key)
        if mode == "allowlist" and not keys:
            raise Error("invalid_config", "No settings changed. Allowlist needs at least one public key. "
                        "Choose selected with no extra keys for just the owner.")
    policy = {"mode": mode, "allowlist": keys}
    config.require_sender_policy({"owner": owner, "sender_policy": policy})
    return policy, owner


def review(doc, owner):
    ident = doc["id"]
    before = config.sender_policy(doc.get("config", doc))
    pending = doc.get("sender_policy_pending")
    terminal.say(f"Sender access for {ident}", kind="heading")
    if pending:
        terminal.say("The last change was interrupted. Access is unconfirmed. "
                     "You can finish only the approved change.", kind="warning")
        policy, owner = pending["sender_policy"], pending["owner"]
        terminal.say("Last confirmed · " + describe(before))
    else:
        terminal.say("Now · " + describe(before))
        choice = choose(owner)
        if choice is None:
            return None
        policy, owner = choice
    terminal.say()
    terminal.say("After approval · " + describe(policy), kind="section")
    old, new = set(before["allowlist"]), set(policy["allowlist"])
    if old != new:
        terminal.say(f"Explicit keys · {len(new - old)} added, {len(old - new)} removed.")
    elif not pending and before["mode"] == policy["mode"]:
        terminal.say("This already matches the saved policy.")
        return None
    if policy["mode"] == "selected":
        terminal.say("Even agents with the same verified owner need their own entry.")
    elif policy["mode"] == "anyone":
        terminal.say("Anyone eligible in a joined channel could trigger work and model costs.", kind="warning")
    if doc["desired"] == "running":
        terminal.say(f"I'll stop {ident}, save the change and start it again. "
                     "Wait for active work to finish first.", kind="warning")
    elif pending and pending["previous_desired"] == "running":
        terminal.say(f"{ident} was set to run before the interruption. "
                     "This retry leaves it stopped until you start it separately.", kind="warning")
    else:
        terminal.say(f"{ident} will stay stopped.")
    terminal.say("Only this agent's sender policy changes. The owner and any ownership grant stay the same.")
    if terminal.confirm("Apply this sender policy?"):
        return policy, owner


def current(store, args):
    """Read under the state lock. Recreate this snapshot after all user input."""
    ident = args.id
    adoption.guard(store, args)
    recovery.guard(store, args)
    bindings = accounts.Bindings(store)
    note = None
    if os.path.lexists(bindings.path(ident)):
        binding = bindings.load(ident)
        doc = account_lifecycle.load(bindings, ident)
        if doc["phase"] != "ready" or "retired" in doc:
            raise Error("account_incomplete", f"Check the agent before changing access\n  buzz-server fleet {ident}")
        account_lifecycle.guard_edits(doc, "senders")
        iron.guard(args, doc)
        manager = account_lifecycle.Lifecycle(store, binding, doc=doc, interactive=True)
        manager.deployment.guard(None)
        state = manager.supervisor.inspect()
        if doc.get("harness") == "pi":
            record = accounts.setup_record(store, ident)
            revision = doc["revision"] - int("sender_policy_pending" in doc)
            if (record and record["identity"] == doc["identity"] and record["revision"] == revision
                    and record["binding"] == binding.document()):
                note = record
        selection = binding, manager.deployment.record
    else:
        doc = store.load(ident)
        hold.guard(doc, "senders")
        config.require_current(doc["config"])
        manager = cli.Systemd(store, args.unit_dir)
        manager.check()
        state = manager.inspect(ident)
        selection = None
    if service_warnings(doc, state).get("stop_unverified"):
        raise Error("stop_unverified", f"Confirm the stop and turn off automatic starts first\n  buzz-server stop {ident}")
    service = tuple(state.get(k) for k in ("ActiveState", "UnitFileState", "MainPID", "InvocationID"))
    return manager, (doc, selection, note, service)


def principal(doc, note):
    return (doc.get("config", {}).get("owner") or doc.get("selected_owner") or doc.get("enrolled_owner")
            or (note or {}).get("owner"))


def set_policy(settings, policy):
    if policy["mode"] == "owner-only":
        settings.pop("sender_policy", None)
    else:
        settings["sender_policy"] = policy


def dedicated(manager, doc, note, policy, owner):
    ident = doc["id"]
    running = doc["desired"] == "running"
    pending = doc.get("sender_policy_pending")
    manager.require_senders(doc, policy=policy)
    manager.deployment.validate(manager.supervisor)
    if running:
        resource_limits.require_available(manager.supervisor.limits)
    request = {"identity": doc["identity"], "owner": owner, "sender_policy": policy,
               "previous": config.sender_policy(doc), "options": config.bridge_options(doc),
               "harness": doc.get("harness", "goose"), "revision": doc["revision"] + (0 if pending else 1)}
    if pending:
        request["configuration"] = pending["configuration"]
    report = manager.target("senders-check", request)
    if set(report) == {"owner_listed"} and report["owner_listed"] is True:
        raise Error("invalid_config", "No settings changed. Leave out the configured owner's public key.")
    if (set(report) != {"owner", "configuration"}
            or not all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in report.values())
            or request["owner"] not in (None, report["owner"])
            or report["owner"] in policy["allowlist"]
            or pending and (report["configuration"] != pending["configuration"]
                            or report["owner"] != pending["owner"] or policy != pending["sender_policy"])):
        raise Error("target_report", "I couldn't verify the saved owner and configuration. No start was requested.")
    # Reserve the exact edit before the first service effect. The target
    # cannot select a service, clear the interlock or authorize a restart.
    request.update(report)
    if not running:
        manager.supervisor.require_disabled(manager.supervisor.inspect())
    if not pending:
        doc["revision"] = request["revision"]
        # Prior intent is operator guidance only. Never authorize a later start with it.
        doc["sender_policy_pending"] = {**report, "sender_policy": policy, "previous_desired": doc["desired"]}
    if running:
        manager.commands.progress(f"Stopping {ident} and checking that its processes have exited.")
        manager.stop(doc)
    elif pending:
        manager.acknowledge_stop(doc)
    else:
        manager.save(doc)
    manager.supervisor.require_disabled(manager.supervisor.inspect())
    manager.target("senders-set", request)
    manager.supervisor.require_disabled(manager.supervisor.inspect())
    if note:
        # Keep a matching setup receipt usable for admission and reply checks.
        write_json(accounts.setup_path(manager.bindings.store, ident), {**note, "revision": doc["revision"]})
    set_policy(doc, policy)
    doc.pop("selected_owner", None)
    if policy["mode"] == "selected":
        doc["selected_owner"] = owner
    del doc["sender_policy_pending"]
    manager.save(doc)
    if running:
        return manager.start(doc, after_stop=True)
    return manager.view(doc)


def local(store, supervisor, doc, policy):
    running = doc["desired"] == "running"
    candidate = {**doc, "config": doc["config"].copy(), "revision": doc["revision"] + 1, "desired": "stopped"}
    set_policy(candidate["config"], policy)
    cli.prepare(store, candidate, snapshot=False)
    if running:
        cli.stop(store, supervisor, doc)
    store.save(candidate)
    return cli.start(store, supervisor, candidate) if running else cli.view(store, supervisor, candidate)


def execute(args):
    terminal.require_terminal()
    ident = args.id
    store = Store(args.state_dir, create=False, allow_missing=True)
    with store.lock():
        manager, snapshot = current(store, args)
    doc, selection, note, _ = snapshot
    choice = review(doc, principal(doc, note))
    if choice is None:
        message = ("No settings changed. The approved change is still pending.\n"
                   f"  buzz-server senders {ident}" if doc.get("sender_policy_pending")
                   else "No settings changed.")
        return {"changed": False, "message": message}
    policy, owner = choice
    if selection:
        manager.require_senders(doc, policy=policy)
        manager.commands.authenticate()
    store = Store(args.state_dir)
    with store.lock():
        manager, checked = current(store, args)
        if snapshot != checked:
            raise Error("configuration_changed", f"{ident} changed during review. Review access again\n"
                        f"  buzz-server senders {ident}")
        before = checked[0]
        try:
            if selection:
                result = dedicated(manager, doc, note, policy, owner)
            else:
                result = local(store, manager, doc, policy)
        except (Error, KeyboardInterrupt, OSError) as error:
            # A rejected preflight has nothing to resume. A failed save can
            # leave either revision on disk, so use the durable state here.
            try:
                saved = account_lifecycle.load(manager.bindings, ident) if selection else store.load(ident)
            except (Error, OSError):
                saved = None
            pending = (saved or {}).get("sender_policy_pending")
            if not pending and saved == before:
                raise
            code = error.code if isinstance(error, Error) else "interrupted" if isinstance(error, KeyboardInterrupt) else "local_failure"
            detail = str(error) if isinstance(error, Error) else "I couldn't confirm the sender change."
            retry = (f"\nOnce the stop is confirmed, finish the approved change with\n"
                     f"  buzz-server senders {ident}" if pending else "")
            raise Error(code, f"{detail}\nCheck the saved policy and service before starting\n"
                        f"  buzz-server status {ident}{retry}") from None
    state = ("stays stopped" if result["desired"] == "stopped" else
             "restarted" if result["runtime_started"] else "start requested, readiness unconfirmed")
    restore = ""
    if before.get("sender_policy_pending", {}).get("previous_desired") == "running":
        restore = f"\nTo put it back online after checking access, run\n  buzz-server start {ident}"
    return {"changed": True, "unconfirmed": result["desired"] == "running" and not result["runtime_started"],
            "message": f"Sender policy saved. {ident} {state}.\n"
            f"{terminal.sender_access(result['configuration']['sender_policy'])}\n"
            f"Review access with\n  buzz-server status {ident}{restore}"}
