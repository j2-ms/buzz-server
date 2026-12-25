"""Attended adoption of one standalone Buzz identity on the destination host."""
import os
from pathlib import Path
import secrets
import time

from . import account_lifecycle as lifecycle
from . import adoption_reply, config, hold, move, pi, recovery, recovery_data, recovery_deployment
from .account_commands import Commands
from .accounts import Bindings, account, binding_for
from .adoption_record import CHANGED, FINAL, Receipt, busy, path, pending, prompt, require, require_available, selected
from .errors import Error
from .recovery_record import code
from .storage import Store, read_json, write_json


def guard(store, args):
    """Check both sides of a possibly interrupted reservation or unlock under the store lock."""
    bindings = Bindings(store)
    manifest = os.path.lexists(lifecycle.manifest_path(bindings, args.id))
    if args.operation in {"status", "show", "stop"}:
        if not manifest and pending(store, args.id):
            raise Error("adoption_active", busy(args.id))
        return
    token = lifecycle.load(bindings, args.id).get("adoption_pending") if manifest else None
    if token or pending(store, args.id):
        if token and args.operation == "inference":
            receipt = Receipt.load(store, args.id)
            if token == receipt.attempt and receipt.step in {"staged", "starting", "trial", "enabling"}:
                return  # Lifecycle also requires a stopped service and an interactive terminal.
        raise Error("adoption_active", busy(args.id))


def unshared(bindings, binding, identity):
    """Check local operator records without contacting a peer service or opening any key file."""
    require_available(bindings, binding, identity)
    conflict = "This account or Buzz identity is already in use. Check the local fleet and retained bindings."
    for entry in bindings.root.iterdir():
        if entry.suffix != ".json" or entry.name.endswith(lifecycle.RECORD_SUFFIXES) or entry.stem == binding.id:
            continue
        other = read_json(entry)
        require(isinstance(other, dict) and type(other.get("uid")) is int
                and binding.uid != other["uid"] and binding.account != other.get("account")
                and binding.home != other.get("home"), conflict)
        # Independent creations can both be awaiting their first public key.
        other_key = lifecycle.load(bindings, entry.stem)["identity"]
        require(identity is None or other_key != identity, conflict)
    for ident in bindings.store.ids():
        require(bindings.store.load(ident)["identity"] != identity, conflict)


def check_autostart(commands):
    # A dangling link can become effective as soon as the unit is published.
    # Never adopt over an old persistent or runtime enablement.
    for root in (commands.unit_path.parent, Path("/run/systemd/system")):
        for directory in ("multi-user.target.wants", "multi-user.target.requires"):
            require(move.absent(root / directory / commands.binding.service),
                    "A previous autostart link still exists. Have the administrator inspect the destination.")


def preview(args, store, bindings):
    from .adoption_cli import report
    require(move.absent(path(store, args.id)), f"This ID has an adoption record. Check buzz-server adopt status {args.id}.")
    recovery.ensure_free(store, args.id)
    binding = binding_for(store.root, args.id, account(args.account, diagnose=True))
    commands = Commands(move.Vacancy(store.root), binding, interactive=not args.json)
    plan = selected(args, binding)
    pi.preflight()
    bindings.trusted_layout()
    check_autostart(commands)
    recovery.empty_destination(bindings, binding, commands)
    unshared(bindings, binding, plan["identity"])
    commands.authenticate()
    # The dedicated helper checks both the transfer and the entire managed namespace.
    plan["source_harness"] = recovery_data.adoption(commands, "preview", plan)
    approval = code(plan)[:24]
    if args.action == "preview":
        return report(plan, approval=approval, args=args)
    require(args.approve == approval, CHANGED)
    require(args.trust_full_grant == ("grant_sha256" in plan),
            "Review the full grant and use --trust-full-grant only if you trust the destination. "
            "Withdrawal stops Pi but does not revoke the signed grant." if "grant_sha256" in plan else
            "No full grant was found. Check the original source before omitting --trust-full-grant.")
    return proceed(args, bindings, Receipt.new(store, plan))


def enrollment(plan):
    if "grant_sha256" in plan:
        return {"enrolled_owner": plan["config"]["owner"], "owner_expires": None, "owner_full": True}
    return {}


def proof(plan):
    return {"grant_sha256": plan["grant_sha256"]} if "grant_sha256" in plan else {}


def reserve(bindings, binding, receipt):
    plan = receipt.plan
    doc = {"version": 1, "id": binding.id, "identity": plan["identity"], "revision": 1,
           "phase": "creating", "harness": "pi", "desired": "stopped", "adoption_pending": receipt.attempt, **enrollment(plan)}
    unshared(bindings, binding, plan["identity"])
    if move.absent(bindings.path(binding.id)):
        recovery.empty_destination(bindings, binding, Commands(move.Vacancy(bindings.store.root), binding))
        bindings.reserve(binding.id, binding.account, expected=binding)
    bindings.revalidate(binding)
    manifest = lifecycle.manifest_path(bindings, binding.id)
    if move.absent(manifest):
        write_json(manifest, doc)
    require(lifecycle.load(bindings, binding.id) == doc)
    receipt.mark("importing")


def stopped(manager, doc):
    require(doc["desired"] == "stopped" and "hold" not in doc,
            f"Check buzz-server status {doc['id']}. Stop the Pi service explicitly before retrying.")
    state = manager.supervisor.inspect()
    manager.supervisor.require_disabled(state)
    require(state["UnitFileState"] == "disabled" and state["Type"] == "notify")


def check_pi(manager, doc, receipt, *, staging=False):
    plan = receipt.plan
    installed = {k: doc[k] for k in ("enrolled_owner", "owner_expires", "owner_full") if k in doc}
    require((doc["phase"] == "ready" or staging and doc["phase"] == "creating")
            and doc["revision"] == 1 and installed == enrollment(plan)
            and not any(k.endswith("_pending") and k != "adoption_pending" for k in doc)
            and config.bridge_options(doc) == config.bridge_options(plan["config"])
            and config.sender_policy(doc) == plan["config"]["sender_policy"]
            and "iron" not in doc and "hold" not in doc and manager.supervisor.payload is not None)
    recovery_deployment.check_prompt(manager, None, False)
    recovery_data.adoption(manager.commands, "stage" if staging else "check", plan,
                           attempt=receipt.attempt, desired=doc["desired"])


def stage(manager, doc, receipt, structured):
    plan = receipt.plan
    pi.preflight()
    require(doc["desired"] == "stopped" and "hold" not in doc)
    check_autostart(manager.commands)
    unshared(manager.bindings, manager.binding, doc["identity"])
    if receipt.step == "importing":
        require(doc["phase"] == "creating" and manager.supervisor.inspect(missing=True)["LoadState"] == "not-found"
                and manager.deployment.record is None and move.absent(manager.commands.deployment_root))
        recovery_data.adoption(manager.commands, "import", plan, attempt=receipt.attempt)
        receipt.mark("installing")
    if doc["phase"] == "creating":
        def before_publish():
            # This check runs even after a lost configuration acknowledgement.
            check_pi(manager, doc, receipt, staging=True)
            check_autostart(manager.commands)

        candidate = config.preserve_options({**plan["config"], "prompt_file": "/user-prompt.txt"}, {})
        recovery_deployment.install(manager, doc, candidate, prompt(plan), approved=False, structured=structured,
                                    before_publish=before_publish, **proof(plan))
    stopped(manager, doc)
    check_pi(manager, doc, receipt, staging=True)
    receipt.mark("staged")


def live(manager, doc, receipt):
    state = manager.supervisor.inspect()
    token = lifecycle.invocation(state)
    require(doc["desired"] == "running" and state["ActiveState"] == "active" and state.get("SubState") == "running"
            and state["Type"] == "notify" and token and int(state["MainPID"]) > 1
            and (state["UnitFileState"] == "disabled"
                 or receipt.step == "enabling" and state["UnitFileState"] == "enabled")
            and (receipt.step == "starting" or receipt.record["trial"]["invocation"] == token),
            f"Cannot verify the same ready Pi trial. Keep the original worker offline. Check buzz-server status {doc['id']} "
            "and stop Pi explicitly before retrying.")
    return state


def challenge():
    return {"challenge": secrets.token_hex(12), "since": int(time.time())}


def observe(manager, doc, receipt):
    check_pi(manager, doc, receipt)
    state = live(manager, doc, receipt)
    receipt.mark("trial", trial={**challenge(), "invocation": lifecycle.invocation(state)})


def restore_marker(manager, doc, receipt):
    if "adoption_pending" not in doc:
        # A stop can interrupt acknowledgement of a completed trial. Reacquire
        # the marker before the journal can leave its enabling step.
        require(receipt.step == "enabling")
        doc["adoption_pending"] = receipt.attempt
        manager.save(doc)


def start(args, manager, doc, receipt):
    require(receipt.step in {"staged", "starting", "trial", "enabling"}, busy(doc["id"]))
    require(args.source_excluded and args.access_ready,
            "Stop the original, verify it is offline and prevent all other copies from starting. Check fresh Pi "
            "authorization, model and relay access, then use --source-excluded and --access-ready.")
    pi.preflight()
    stopped(manager, doc)
    unshared(manager.bindings, manager.binding, doc["identity"])
    manager.commands.authenticate()
    check_pi(manager, doc, receipt)
    # The worker publishes kind 0 during startup. Check before it can overwrite anything.
    adoption_reply.check_profile(manager, receipt.plan["config"], doc["identity"], **proof(receipt.plan))
    check_pi(manager, doc, receipt)
    stopped(manager, doc)
    restore_marker(manager, doc, receipt)
    receipt.mark("starting", trial=None, reply=None)
    try:
        manager.start(doc, trial=True, report=False)
    except Error as error:
        raise Error(error.code, f"Startup unconfirmed. Keep the source offline. Check buzz-server status {doc['id']} "
                    f"and run buzz-server adopt resume {doc['id']} to observe without starting again.") from None
    observe(manager, doc, receipt)


def verify(manager, receipt, check):
    plan = receipt.plan
    adoption_reply.check_profile(manager, plan["config"], plan["identity"], **proof(plan))
    return adoption_reply.verify(manager, plan["config"], plan["identity"], plan["channel"],
                                 check["challenge"], check["since"], **proof(plan))


def finish(manager, doc, receipt):
    require(receipt.step in {"trial", "enabling"}, busy(doc["id"]))
    try:
        enable_verified_trial(manager, doc, receipt)
    except Error:
        # A lost acknowledgement or restart can leave autostart on. On a
        # failed recheck, disarm only our own verified unit and retain intent.
        if receipt.step == "enabling" and manager.supervisor.inspect()["UnitFileState"] == "enabled":
            state = manager.supervisor.control("disable")
            require(state["UnitFileState"] == "disabled",
                    f"Autostart uncertain. Keep the source offline and run buzz-server stop {doc['id']}.")
        raise


def enable_verified_trial(manager, doc, receipt):
    live(manager, doc, receipt)
    unshared(manager.bindings, manager.binding, doc["identity"])
    check_pi(manager, doc, receipt)
    event = verify(manager, receipt, receipt.record["trial"])
    check_pi(manager, doc, receipt)
    state = live(manager, doc, receipt)
    if receipt.step == "trial":
        receipt.mark("enabling", reply=event)
    else:
        require(receipt.record["reply"] == event,
                "The trial reply changed. Keep the source offline and investigate the thread before retrying.")
    if state["UnitFileState"] == "disabled":
        manager.supervisor.control("enable")
    state = live(manager, doc, receipt)
    require(state["UnitFileState"] == "enabled")
    doc["reply_observation"] = {"observed_at": receipt.record["updated_at"],
                                "invocation": lifecycle.invocation(state), "revision": doc["revision"]}
    doc.pop("adoption_pending", None)
    manager.save(doc)
    receipt.mark("complete")


def exclude(manager, doc, receipt):
    require(receipt.step in {"staged", "starting", "trial", "enabling", "complete", "excluding", "excluded"}
            or receipt.step == "installing" and doc["phase"] == "ready",
            busy(doc["id"]))
    if receipt.step != "excluded":
        if receipt.step != "excluding":
            receipt.mark("excluding")
        if "adoption_pending" not in doc:
            doc["adoption_pending"] = receipt.attempt
            manager.save(doc)
        # Only the trusted unit, its manager and the empty cgroup establish exclusion.
        # Containment never waits for a provider, a working target helper or the relay.
        hold.system_change(manager, doc, "hold")
        hold.system_state(manager, doc)
        receipt.mark("excluded")
    else:
        hold.system_state(manager, doc)


def rollback(args, manager, doc, receipt):
    require(receipt.step in {"excluded", "returning"} and args.destination_excluded,
            f"Run buzz-server adopt exclude {doc['id']} first. Independently fence Pi and all other copies "
            "before adding --destination-excluded. If uncertain, keep both offline.")
    unshared(manager.bindings, manager.binding, doc["identity"])
    hold.system_state(manager, doc)
    receipt.mark("returning", return_check=challenge())


def verify_return(manager, doc, receipt):
    require(receipt.step in {"returning", "retiring"}, busy(doc["id"]))
    unshared(manager.bindings, manager.binding, doc["identity"])
    hold.system_state(manager, doc)
    if receipt.step == "returning":
        event = verify(manager, receipt, receipt.record["return_check"])
        hold.system_state(manager, doc)
        receipt.mark("retiring", return_reply=event)
    if "retired" not in doc:
        doc["retired"] = doc.pop("adoption_pending")
        manager.save(doc)
    require(doc["retired"] == receipt.attempt)
    receipt.mark("returned")


def proceed(args, bindings, receipt):
    from .adoption_cli import report
    plan, action = receipt.plan, args.action
    if action == "resume" and receipt.step in FINAL:
        return report(plan, receipt=receipt)
    recovery.ensure_free(bindings.store, args.id)
    binding = bindings.expected(args.id, account(plan["account"]))
    require(move.destination_id(binding) == plan["host"] and binding.uid == plan["uid"] and binding.home == plan["home"],
            "The destination host or binding changed. Keep both offline.")
    if receipt.step == "reserving":
        require(action in {"stage", "resume"}, busy(args.id))
        reserve(bindings, binding, receipt)
    bindings.revalidate(binding)
    doc = lifecycle.load(bindings, args.id)
    require(doc["identity"] == plan["identity"] and doc.get("harness") == "pi"
            and "recovery" not in doc and doc["phase"] in ("creating", "ready"))
    if "adoption_pending" in doc:
        require(doc["adoption_pending"] == receipt.attempt)
    elif "retired" in doc:
        require(receipt.step == "retiring" and doc["retired"] == receipt.attempt)
    else:
        # A crash may straddle either the unlock or reacquisition for rollback.
        require(receipt.step in {"complete", "enabling", "excluding"})
    manager = lifecycle.Lifecycle(bindings.store, binding, interactive=not args.json, doc=doc)
    manager.deployment.guard(None)
    if action == "exclude" or action == "resume" and receipt.step in {"excluding", "excluded"}:
        exclude(manager, doc, receipt)
    elif action == "rollback":
        rollback(args, manager, doc, receipt)
    elif action == "resume" and receipt.step == "returning":
        hold.system_state(manager, doc)
    elif action == "start":
        start(args, manager, doc, receipt)
    else:
        manager.commands.authenticate()
        if action in {"stage", "resume"} and receipt.step in {"importing", "installing"}:
            stage(manager, doc, receipt, args.json)
        elif action == "resume" and (receipt.step == "staged" or
                                    receipt.step in {"starting", "trial", "enabling"} and doc["desired"] == "stopped"):
            stopped(manager, doc)
            check_pi(manager, doc, receipt)
            restore_marker(manager, doc, receipt)
            return report(plan, receipt=receipt, args=args, stopped=receipt.step != "staged")
        elif action == "resume" and receipt.step == "starting":
            observe(manager, doc, receipt)
        elif action == "resume" and receipt.step == "trial":
            live(manager, doc, receipt)
            check_pi(manager, doc, receipt)
        elif action == "finish" or action == "resume" and receipt.step == "enabling":
            finish(manager, doc, receipt)
        elif action == "verify-return" or action == "resume" and receipt.step == "retiring":
            verify_return(manager, doc, receipt)
        else:
            raise Error("adoption_refused", busy(args.id))
    return report(plan, receipt=receipt, args=args)


def execute(args):
    from .adoption_cli import report
    try:
        store = Store(args.state_dir, create=args.action != "status")
    except FileNotFoundError:
        raise Error("adoption_missing", f"No local adoption record for {args.id}. Start with buzz-server adopt --help.") from None
    if args.action == "status":
        receipt = Receipt.load(store, args.id)
        stop_requested = (receipt.step in {"starting", "trial", "enabling"}
                          and lifecycle.load(Bindings(store), args.id)["desired"] == "stopped")
        return report(receipt.plan, receipt=receipt, stopped=stop_requested)
    with store.lock():
        bindings = Bindings(store)
        if args.action in {"preview", "stage"}:
            return preview(args, store, bindings)
        return proceed(args, bindings, Receipt.load(store, args.id))
