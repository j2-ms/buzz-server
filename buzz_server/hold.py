"""Take a single service out of systemd without retiring its agent.

An operator-side marker interlocks CLI actions. The manager and the actual
unit files, never that marker or an agent's report, prove the service absent.
"""
import os

from .errors import Error
from .storage import write_json
from .supervisor import cgroup_empty


def guard(doc, operation):
    phase = doc.get("hold")
    if not phase or operation in {"show", "status"}:
        return
    if "adoption_pending" in doc:
        raise Error("agent_held", f"Pi is being excluded. Check buzz-server adopt status {doc['id']} "
                    "and keep the other worker offline until exclusion is confirmed.")
    command = "hold" if phase == "holding" else "release"
    raise Error("agent_held", f"Starts and changes are blocked. Run buzz-server {command} {doc['id']} to "
                + ("finish the hold." if command == "hold" else "restore the service stopped."))


def summary(doc):
    if "hold" not in doc:
        return {}
    return {"hold": {"service_removed": True, "worker_cgroup_empty": True, "managed_restart_blocked": True,
                     "access_revoked": False, "data_retained": True}}


def render(data):
    ident = data["id"]
    if "hold" not in data:
        return (f"{ident} released. The service is installed, stopped and disabled.\n"
                f"When ready, run\n  buzz-server start {ident}")
    return (f"{ident} is on hold. No processes remain in the service cgroup.\n"
            "The unit is removed. Managed starts and restarts are blocked.\n"
            "The account, keys, sign-ins, private data and external access remain. "
            "Processes outside the service were not checked.\n"
            f"To restore the service without starting it, run\n  buzz-server release {ident}")


def unverified(doc):
    if "adoption_pending" in doc:
        raise Error("hold_unverified", f"Cannot verify destination exclusion. Keep both workers offline. "
                    f"Check systemd, then run buzz-server adopt resume {doc['id']}.")
    if doc.get("hold") == "releasing":
        raise Error("hold_unverified", f"Cannot verify the restored service is stopped and disabled. Check systemd, then retry buzz-server release {doc['id']}.")
    raise Error("hold_unverified", f"Cannot verify the managed service is absent. Check systemd, then retry buzz-server hold {doc['id']}.")


def absent():
    # Only after proving absence. No startup evidence from a previous unit.
    return {"ActiveState": "inactive", "MainPID": "0", "ControlGroup": "", "UnitFileState": "disabled",
            "Type": "exec", "SubState": "dead"}


def system_state(lifecycle, doc):
    if doc.get("hold") != "held" or not lifecycle.supervisor.detached():
        unverified(doc)
    return absent()


def user_state(supervisor, doc):
    ident = doc["id"]
    if doc["hold"] == "releasing":
        # Retrying release revalidates, disables and stops the restored unit.
        unverified(doc)
    path = supervisor.unit_dir / supervisor.name(ident)
    if doc["hold"] == "holding" and os.path.lexists(path):
        unverified(doc)
    state = supervisor.inspect(ident, missing=True)
    if state.get("ActiveState") not in {"inactive", "failed"} or state.get("MainPID") != "0":
        raise Error("hold_unverified", f"Check systemctl --user status {supervisor.name(ident)} locally. "
                    f"Verify ownership and stop the remaining service before retrying buzz-server hold {ident}.")
    if (doc["hold"] != "held" or os.path.lexists(path)
            or state.get("LoadState") != "not-found" or state.get("FragmentPath") != ""
            or state.get("DropInPaths") != "" or "ControlGroup" not in state or not cgroup_empty(state["ControlGroup"])):
        unverified(doc)
    return absent()


def begin(doc, action, save):
    phase = doc.get("hold")
    if action == "hold" and phase in {None, "holding"}:
        doc.update(desired="stopped", hold="holding")
    elif action == "release" and phase in {"held", "releasing"}:
        doc["hold"] = "releasing"
    elif phase is None:
        raise Error("not_held", "This agent is not on hold. No service change was made.")
    else:
        unverified(doc)
    save(doc)


def system_change(lifecycle, doc, action):
    supervisor = lifecycle.supervisor
    if doc.get("hold") == "held":
        system_state(lifecycle, doc)
        if action == "hold":
            return lifecycle.view(doc)
    lifecycle.commands.authenticate()
    begin(doc, action, lifecycle.save)
    if action == "hold":
        # Reuse the journaled removal proof. Never ask the target to run a
        # command to authorize, or to report the success of, containment.
        if not os.path.lexists(supervisor.journal):
            supervisor.stop()
            if lifecycle.deployment.record is None:
                # The original unit may predate readiness notification. Once
                # removed, its startup protocol cannot be inferred from disk.
                lifecycle.deployment.remember_original(supervisor.inspect()["Type"])
                write_json(lifecycle.deployment.path, lifecycle.deployment.record)
        supervisor.remove()
        if not supervisor.detached():
            unverified(doc)
        doc["hold"] = "held"
    else:
        # Restore only after persisting stopped intent on the target too.
        lifecycle.deployment.validate(supervisor)
        if os.path.lexists(supervisor.journal) and supervisor.journal_operation() == "remove":
            if not supervisor.detached():
                unverified(doc)
            lifecycle.target("desired", {"identity": doc["identity"], "desired": "stopped"})
            supervisor.journal.unlink()
        supervisor.install()
        if supervisor.inspect()["UnitFileState"] == "enabled" or not supervisor.stopped():
            supervisor.stop()
        supervisor.require_disabled(supervisor.inspect())
        del doc["hold"]
    lifecycle.save(doc)
    return lifecycle.view(doc)


def user_change(store, supervisor, doc, action):
    ident = doc["id"]
    path = supervisor.unit_dir / supervisor.name(ident)
    if doc.get("hold") == "held":
        user_state(supervisor, doc)
        if action == "hold":
            return
    begin(doc, action, store.save)
    if action == "hold":
        if os.path.lexists(path):
            supervisor.stop(ident)
            supervisor.remove(ident)
        else:
            # A previous removal may have stopped just before daemon-reload.
            supervisor.call("daemon-reload")
        doc["hold"] = "held"
        user_state(supervisor, doc)
    else:
        supervisor.install(ident)
        # A stale wants link becomes effective again when the file returns.
        # Revalidate ownership, disable and stop before clearing the interlock.
        supervisor.stop(ident)
        if not supervisor.stopped(ident) or supervisor.inspect(ident).get("UnitFileState") not in {"disabled", "static"}:
            unverified(doc)
        del doc["hold"]
    store.save(doc)
