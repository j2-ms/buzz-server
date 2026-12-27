"""Attended recovery on one host at a time. Only the operator can exclude another host."""
import os
import secrets
import time

from . import account_lifecycle as lifecycle
from . import limits, resource_limits
from . import adoption_record, hold, move, pi, recovery_data, recovery_deployment as deployment
from .account_commands import Commands
from .account_deployment import digest
from .account_supervisor import AccountSystemd
from .accounts import Bindings, account, binding_for
from .errors import Error
from .recovery_cli import argument, register, render, report
from .recovery_record import (FINAL, MISMATCH, Receipt, check_completion, code, encode, load_file, pending,
                              plan, require, validate)
from .storage import Store, atomic, write_json


def busy(ident):
    return f"Recovery is in progress. Check buzz-server recover status {ident} before making changes."


def guard(store, args):
    """Called under the ordinary mutation lock, including on create retries."""
    if args.operation in {"status", "show", "stop"} or args.operation == "limits" and args.limits_operation == "show":
        return
    bindings = Bindings(store)
    token = None
    if os.path.lexists(lifecycle.manifest_path(bindings, args.id)):
        token = lifecycle.load(bindings, args.id).get("recovery")
    if token or pending(store, args.id):
        receipt = Receipt.load(store, args.id)
        if token != receipt.record["attempt"]:
            raise Error("recovery_active", busy(args.id))
        if args.operation == "inference" and receipt.step in {"restored", "rolled_back", "starting", "trial"}:
            return
        if args.operation == "iron" and args.iron_operation == "verify" and receipt.step in {"trial", "enabling"}:
            return
        raise Error("recovery_active", busy(args.id))


def ensure_free(store, ident):
    require(not pending(store, ident), busy(ident))


def eligible(doc):
    require(doc["phase"] == "ready" and doc.get("harness") == "pi",
            "This workflow preserves dedicated Pi agents only. Check docs/recover.md for other harnesses.")
    require("enrolled_owner" not in doc and not any(field.endswith("_pending") for field in doc),
            "Owner grants and unfinished changes cannot move. Inspect the existing agent before downtime.")


def private_data(manager, backup, operation):
    details = {}
    if operation not in {"rehearse", "restore"}:
        details = {"config": backup["config"], "prompt": backup["prompt"],
                   "revision": backup["revision"] if move.destination_id(manager.binding) == backup["source"] else 1}
        snapshot = backup["snapshot"]
        deployment.check_prompt(manager, snapshot, snapshot is not None)
    actual = recovery_data.inspect(manager.commands, operation, backup.get("attempt", "0" * 32), backup["identity"],
                                   expected=None if operation == "preview" else backup["data"]["digest"], **details)
    if operation not in {"configuration", "preview"}:
        require(backup["data"] == actual, MISMATCH)
    return actual


def preview(args, store, bindings):
    ensure_free(store, args.id)
    require(not move.absent(bindings.path(args.id)), "Choose a dedicated Pi agent from buzz-server fleet.")
    binding = bindings.load(args.id)
    doc = lifecycle.load(bindings, args.id)
    eligible(doc)
    require("hold" not in doc and "recovery" not in doc, busy(args.id))
    manager = lifecycle.Lifecycle(store, binding, interactive=not args.json, doc=doc)
    manager.deployment.guard(None)
    require(manager.supervisor.inspect()["Type"] == "notify",
            f"Upgrade the source worker with buzz-server worker upgrade {args.id} before recovery.")
    manager.commands.authenticate()
    if args.action == "capture":
        from .recovery_capture import capture
        capture(manager, doc, args.output)
        snapshot = manager.supervisor.prompt_slot is not None
        option = " --approved-prompt FILE" if snapshot else ""
        return {"id": args.id, "step": "captured", "snapshot": snapshot,
                "next": f"buzz-server recover preview {args.id} --config {argument(args.output / 'config.json')}{option}"}
    backup = plan(args, binding, doc)
    backup["data"] = private_data(manager, backup, "preview")
    approval = code(backup)[:24]
    if args.action == "preview":
        return report(backup, step="preview", approval=approval, args=args)
    require(args.approve == approval, MISMATCH)
    backup["attempt"] = secrets.token_hex(16)
    receipt = Receipt.new(store, binding, backup, source=True)
    return proceed(args, store, bindings, receipt)


def empty_destination(bindings, binding, commands):
    move.Vacancy(bindings.store.root).revalidate(binding)
    require(move.absent(commands.unit_path) and move.absent(commands.stage_path)
            and move.absent(commands.deployment_root)
            and move.absent(bindings.root / (binding.id + ".recovery-stage"))
            and AccountSystemd(commands).inspect(missing=True).get("LoadState") == "not-found", move.CONFLICT)


def rehearse(args, store, bindings):
    ensure_free(store, args.id)
    binding = binding_for(store.root, args.id, account(args.account, diagnose=True))
    commands = Commands(move.Vacancy(store.root), binding, interactive=not args.json)
    if args.action == "check":
        adoption_record.require_available(bindings, binding, None)
        pi.preflight()
        empty_destination(bindings, binding, commands)
        commands.authenticate()
        move.check_target(commands)
        return {"id": args.id, "account": args.account, "step": "checked", "reserved": False, "vacant": True}
    backup = validate(load_file(args.backup), args.id, receiving=True)
    resource_limits.require_available(backup.get("limits"))
    adoption_record.require_available(bindings, binding, backup["identity"])
    host = move.destination_id(binding)
    require(host != backup["source"], "Choose a clean destination distinct from the source.")
    approval = code([host, backup])[:24]
    if args.action == "restore":
        require(args.approve == approval, MISMATCH)
    else:
        require(args.check == code(backup)[:24], "The backup check code differs from the source. Check both transfers.")
    pi.preflight()
    empty_destination(bindings, binding, commands)
    commands.authenticate()
    move.check_target(commands)
    data = recovery_data.inspect(commands, "rehearse", backup["attempt"], backup["identity"],
                                 expected=backup["data"]["digest"])
    require(data == backup["data"], MISMATCH)
    if args.action == "rehearse":
        return report(backup, step="rehearsed", approval=approval, account=binding.account, args=args)
    route = deployment.route(args, backup["iron_required"])
    receipt = Receipt.new(store, binding, backup, source=False, route=route)
    return proceed(args, store, bindings, receipt)


def reserve(bindings, binding, receipt):
    """Only a checked reservation may precede writing the destination manifest."""
    backup = receipt.backup
    adoption_record.require_available(bindings, binding, backup["identity"])
    route = load_file(receipt.folder / "local-route.json")
    doc = {"version": 1, "id": binding.id, "identity": backup["identity"], "revision": 1,
           "phase": "creating", "harness": "pi", "desired": "stopped", "recovery": backup["attempt"]}
    if "limits" in backup:
        doc["limits"] = backup["limits"]
    if route is not None:
        doc["iron"] = route
    deployment.check_route(doc, backup["iron_required"])
    if move.absent(bindings.path(binding.id)):
        empty_destination(bindings, binding, Commands(move.Vacancy(bindings.store.root), binding))
        bindings.reserve(binding.id, binding.account, expected=binding)
    bindings.revalidate(binding)
    path = lifecycle.manifest_path(bindings, binding.id)
    if move.absent(path):
        write_json(path, doc)
    require(lifecycle.load(bindings, binding.id) == doc)
    receipt.mark("restoring")


def restore(manager, doc, receipt, structured):
    backup = receipt.backup
    require(doc["desired"] == "stopped" and not doc.get("hold"))
    pi.preflight()
    if receipt.step == "restoring":
        require(doc["phase"] == "creating" and manager.supervisor.inspect(missing=True)["LoadState"] == "not-found")
        private_data(manager, backup, "restore")
        receipt.mark("installing")
    if doc["phase"] == "creating":
        deployment.install(manager, doc, backup["config"], backup["prompt"], structured=structured,
                           approved=backup["snapshot"] is not None, approved_prompt=backup["snapshot"])
    eligible(doc)
    manager.supervisor.require_disabled(manager.supervisor.inspect())
    private_data(manager, backup, "verify")
    receipt.mark("restored")


def save_backup(manager, doc, receipt):
    if receipt.step == "stopping":
        manager.stop(doc)
        receipt.mark("holding")
    if receipt.step == "holding":
        hold.system_change(manager, doc, "hold")
        receipt.mark("copying")
    hold.system_state(manager, doc)
    private_data(manager, receipt.backup, "backup")
    hold.system_state(manager, doc)
    atomic(receipt.folder / "operator.json", encode(receipt.backup))
    receipt.mark("saved")


def reopen(manager, doc, receipt):
    if "hold" in doc:
        if doc["hold"] == "holding":
            hold.system_change(manager, doc, "hold")
        hold.system_change(manager, doc, "release")
    elif receipt.step == "returning":
        manager.stop(doc)
    manager.supervisor.require_disabled(manager.supervisor.inspect())
    if receipt.step == "returning":
        unlock(manager, doc)
        receipt.mark("returned")
    else:
        private_data(manager, receipt.backup, "verify")
        receipt.mark("rolled_back")


def withdraw(manager, doc, receipt):
    # The proof is derived only after the journaled removal, never from target output.
    hold.system_change(manager, doc, "hold")
    hold.system_state(manager, doc)
    record = receipt.record
    proof = {"version": 1, "attempt": record["attempt"], "backup": record["backup"],
             "destination": record["host"], "excluded": True}
    write_json(receipt.folder / "excluded.json", proof)
    receipt.mark("excluded")


def rollback(args, manager, doc, receipt):
    require(receipt.source and receipt.step == "saved", busy(doc["id"]))
    proof = load_file(args.proof)
    require(isinstance(proof, dict) and type(proof.get("version")) is int and digest(proof.get("destination"), 64)
            and proof["destination"] != receipt.record["host"]
            and proof == {"version": 1, "attempt": receipt.record["attempt"], "backup": receipt.record["backup"],
                          "destination": proof["destination"], "excluded": True} and proof["excluded"] is True,
            "This exclusion receipt does not match the backup. Keep the source held.")
    hold.system_state(manager, doc)
    private_data(manager, receipt.backup, "verify")
    receipt.mark("rolling_back")
    reopen(manager, doc, receipt)


def retire(args, manager, doc, receipt):
    """Close rollback permanently. No service install, start or target writes."""
    record = receipt.record
    hold.system_state(manager, doc)
    if receipt.step != "retiring":
        require(receipt.step == ("saved" if receipt.source else "excluded"), busy(doc["id"]))
        proof = load_file(args.proof)
        check_completion(receipt, proof)
        write_json(receipt.folder / "accepted.json", proof)
        receipt.mark("retiring")
    if "retired" not in doc:
        require(doc.get("recovery") == record["attempt"])
        doc["retired"] = doc.pop("recovery")
        manager.save(doc)
    require(doc["retired"] == record["attempt"])
    receipt.mark("retired")


def trial_state(manager, doc, receipt, *, enabled=False):
    state = manager.supervisor.inspect()
    token = lifecycle.invocation(state)
    previous = receipt.record["trial"]
    require(doc["desired"] == "running" and state["ActiveState"] == "active" and state["Type"] == "notify"
            and token and int(state["MainPID"]) > 1 and state["UnitFileState"] in (("enabled", "disabled") if enabled else ("disabled",))
            and (receipt.step == "starting" or previous and previous["invocation"] == token),
            f"Trial worker changed or is not ready. Check buzz-server recover status {doc['id']}. "
            "Stop it explicitly before retrying recovery start.")
    resource_limits.require_active(manager.supervisor, state)
    return state


def observe(manager, doc, receipt):
    state = trial_state(manager, doc, receipt)
    trial = {"invocation": lifecycle.invocation(state), "challenge": secrets.token_hex(12), "since": int(time.time())}
    receipt.mark("trial", trial=trial, reply=None)


def start(args, manager, doc, receipt):
    require(receipt.step in {"restored", "rolled_back", "starting", "trial", "enabling"}, busy(doc["id"]))
    require(args.access_ready, "Check Pi access, the selected model and any Iron controls. Then add --access-ready.")
    require(args.destination_excluded if receipt.source else args.source_excluded,
            "Confirm exclusion of the other host and all copies before starting this one.")
    require(doc["desired"] == "stopped", "Check recovery status. Use resume to inspect an uncertain start, or stop explicitly.")
    resource_limits.require_available(manager.supervisor.limits)
    manager.supervisor.require_disabled(manager.supervisor.inspect())
    if receipt.step in {"restored", "rolled_back"}:
        require(not args.accept_trial_state, "A first trial requires the intact restored files.")
        private_data(manager, receipt.backup, "verify")
    else:
        # Pi may have legitimately appended to a session before a failed trial.
        # Recheck key, exact configuration and prompt. Never replace its work.
        actual = private_data(manager, receipt.backup, "preview")
        if actual != receipt.backup["data"]:
            approval = code([receipt.record["attempt"], actual])[:24]
            require(args.accept_trial_state == approval,
                    f"Trial state changed ({actual['files']} files, {actual['sessions']} sessions). "
                    "Review the retained work and sessions privately. To keep these changes, retry with "
                    f"--accept-trial-state {approval}.")
    # Record intent first. A lost acknowledgement must never issue a second start.
    receipt.mark("starting", trial=None, reply=None)
    try:
        manager.start(doc, trial=True, report=False)
    except Error as error:
        if error.code == "limits_unverified":
            raise Error(error.code, f"{error}\nKeep all other copies offline. Before a new trial, check\n"
                        f"  buzz-server recover status {doc['id']}") from None
        raise Error(error.code, f"Trial startup unconfirmed. Run buzz-server recover status {doc['id']}. "
                    "Inspect the worker and use recover resume to observe it without starting again.") from None
    observe(manager, doc, receipt)


def unlock(manager, doc):
    if "recovery" in doc:
        doc.pop("recovery")
        manager.save(doc)


def enable(manager, doc, receipt):
    state = trial_state(manager, doc, receipt, enabled=True)
    deployment.check_route(doc, receipt.backup["iron_required"], state)
    if state["UnitFileState"] == "disabled":
        manager.supervisor.control("enable")
    state = trial_state(manager, doc, receipt, enabled=True)
    require(state["UnitFileState"] == "enabled")
    doc["reply_observation"] = {"observed_at": receipt.record["updated_at"],
                                "invocation": lifecycle.invocation(state), "revision": doc["revision"]}
    manager.save(doc)
    unlock(manager, doc)
    write_json(receipt.folder / "complete.json",
               {key: receipt.record[key] for key in ("version", "attempt", "backup", "role", "host", "reply")})
    receipt.mark("complete")


def finish(args, manager, doc, receipt):
    from . import recovery_reply
    require(receipt.step == "trial", busy(doc["id"]))
    state = trial_state(manager, doc, receipt)
    deployment.check_route(doc, receipt.backup["iron_required"], state)
    private_data(manager, receipt.backup, "configuration")
    trial = receipt.record["trial"]
    event = recovery_reply.verify(manager, receipt.backup["config"], doc["identity"],
                                  trial["challenge"], trial["since"], args.events)
    trial_state(manager, doc, receipt)
    receipt.mark("enabling", reply=event)
    enable(manager, doc, receipt)


def proceed(args, store, bindings, receipt):
    backup, record = receipt.backup, receipt.record
    ident, action = args.id, args.action
    binding = bindings.expected(ident, account(record["account"]))
    require(move.destination_id(binding) == record["host"], "The original account or host changed. Keep both copies offline.")
    if receipt.step == "reserving":
        require(action in {"restore", "resume"}, busy(ident))
        reserve(bindings, binding, receipt)
    bindings.revalidate(binding)
    doc = lifecycle.load(bindings, ident)
    require(doc["identity"] == backup["identity"] and doc.get("harness") == "pi")
    if receipt.step in FINAL and action == "resume":
        return report(backup, receipt=receipt)
    limits.guard(doc)
    if receipt.step not in FINAL | {"excluding", "excluded", "retiring"}:
        require(doc["revision"] == (backup["revision"] if receipt.source else 1))
        require(doc.get("limits") == backup.get("limits"), "Resource limits changed. Keep both copies offline and check the approved backup.")
    deployment.check_route(doc, backup["iron_required"])
    manager = lifecycle.Lifecycle(store, binding, interactive=not args.json, doc=doc)
    manager.deployment.guard(None)
    if action == "retire" or (action == "resume" and receipt.step == "retiring"):
        require(receipt.step in {"saved", "excluded", "retiring"}, busy(ident))
        retire(args, manager, doc, receipt)
        return report(backup, receipt=receipt)
    require("retired" not in doc and receipt.step != "retiring", busy(ident))
    manager.commands.authenticate()
    if doc.get("recovery") is None:
        if receipt.step == "complete" and not receipt.source and action == "exclude":
            receipt.mark("excluding")
        require(receipt.step in {"stopping", "returning", "enabling", "excluding"}, busy(ident))
        doc["recovery"] = backup["attempt"]
        manager.save(doc)
    require(doc["recovery"] == backup["attempt"])
    if action in {"backup", "restore", "resume"}:
        if receipt.step in {"stopping", "holding", "copying"}:
            save_backup(manager, doc, receipt)
        elif receipt.step in {"restoring", "installing"}:
            restore(manager, doc, receipt, args.json)
        elif receipt.step in {"rolling_back", "returning"}:
            reopen(manager, doc, receipt)
        elif receipt.step == "excluding":
            withdraw(manager, doc, receipt)
        elif receipt.step == "starting":
            observe(manager, doc, receipt)
        elif receipt.step == "enabling":
            enable(manager, doc, receipt)
        elif receipt.step in {"saved", "excluded"}:
            hold.system_state(manager, doc)
    elif action == "start":
        start(args, manager, doc, receipt)
    elif action == "finish":
        finish(args, manager, doc, receipt)
    elif action == "exclude":
        require(not receipt.source and receipt.step in {"restored", "starting", "trial", "enabling", "complete",
                                                        "excluding", "excluded"}, busy(ident))
        receipt.mark("excluding")
        withdraw(manager, doc, receipt)
    elif action == "rollback":
        rollback(args, manager, doc, receipt)
    elif action == "return":
        require(receipt.source and receipt.step in {"stopping", "holding", "copying", "saved"}, busy(ident))
        receipt.mark("returning")
        reopen(manager, doc, receipt)
    else:
        raise Error("usage", "Choose a recovery action.")
    return report(backup, receipt=receipt)


def execute(args):
    try:
        store = Store(args.state_dir, create=args.action != "status")
    except FileNotFoundError:
        raise Error("recovery_missing", f"No local receipt for {args.id}. Check the operator and state directory, "
                    "or use buzz-server recover --help to begin.") from None
    if args.action == "status":
        receipt = Receipt.load(store, args.id)
        data = report(receipt.backup, receipt=receipt)
        if receipt.step in {"starting", "trial", "enabling"}:
            doc = lifecycle.load(Bindings(store), args.id)
            if doc["desired"] == "stopped":
                other = "destination" if receipt.source else "source"
                data["next"] = (f"Stop requested. Check buzz-server status {args.id} and verify access. "
                                f"After excluding the {other}, retry with\n  buzz-server recover start "
                                f"{args.id} --{other}-excluded --access-ready")
        return data
    with store.lock():
        require(not adoption_record.pending(store, args.id), adoption_record.busy(args.id))
        bindings = Bindings(store)
        if args.action in {"capture", "preview", "backup"}:
            return preview(args, store, bindings)
        if args.action in {"check", "rehearse", "restore"}:
            return rehearse(args, store, bindings)
        return proceed(args, store, bindings, Receipt.load(store, args.id))
