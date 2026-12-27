"""An operator-owned systemd user timer. No worker units or privileged actions."""
import os
from pathlib import Path
import subprocess
import sys

from . import release
from .errors import Error
from .storage import atomic, private_dir, read_private
from .supervisor import Systemd, cgroup_empty, installed_command, quote


SERVICE = "buzz-server.monitor.service"
TIMER = "buzz-server.monitor.timer"
CONFLICT = ("Check the buzz-server.monitor units, overrides and installation path. "
            "If a reload was interrupted, verify the files and run systemctl --user daemon-reload.")


def installed(unit_dir):
    return any(os.path.lexists(Path(unit_dir) / name) for name in (SERVICE, TIMER))


def linger():
    try:
        result = subprocess.run(["/usr/bin/loginctl", "show-user", str(os.getuid()), "-p", "Linger", "--value"],
                                timeout=4, capture_output=True)
        if not result.returncode:
            return {b"yes": True, b"no": False}.get(result.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def units(manager):
    prefix = release.location()
    command = (installed_command(prefix) if prefix else
               [sys.executable, "-I", Path(__file__).resolve().parent.parent / "entry.py"])
    if not Path(command[-1]).is_file():
        raise Error("not_installed", "Run monitor enable from your persistent Buzz Server installation.")
    command += ["--state-dir", manager.store.root, "--unit-dir", manager.unit_dir, "monitor", "send"]
    if any(any(ord(c) < 32 for c in str(part)) for part in command):
        raise Error("unit_conflict", CONFLICT)
    service = ("[Unit]\nDescription=Send Buzz Server monitoring observations\n"
               "[Service]\nType=oneshot\nExecStart=:" + " ".join(map(quote, command)) +
               "\nUMask=0077\nNoNewPrivileges=yes\nTimeoutStartSec=55s\nKillMode=control-group\n"
               "StandardOutput=null\nStandardError=null\n")
    timer = ("[Unit]\nDescription=Check Buzz Server every minute\n"
             "[Timer]\nOnActiveSec=2s\nOnUnitActiveSec=60s\nAccuracySec=1s\n"
             "[Install]\nWantedBy=default.target\n")
    return {SERVICE: service.encode(), TIMER: timer.encode()}


def inspect(manager, name, expected, *, missing=False):
    path = manager.unit_dir / name
    raw = manager.call("show", name, "--all", "--property=Id,LoadState,FragmentPath,DropInPaths,"
                       "NeedDaemonReload,ActiveState,UnitFileState,MainPID,ControlGroup", allow_missing=True)
    state = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
    if (missing and not os.path.lexists(path) and state.get("LoadState") == "not-found"
            and state.get("Id") == name and state.get("ActiveState") == "inactive"
            and not state.get("DropInPaths") and not state.get("FragmentPath")
            and state.get("MainPID", "0") == "0" and cgroup_empty(state.get("ControlGroup"))):
        return None
    if (state.get("Id") != name or state.get("LoadState") != "loaded" or state.get("FragmentPath") != str(path)
            or state.get("NeedDaemonReload") != "no" or state.get("DropInPaths") != ""
            or read_private(path) != expected):
        raise Error("unit_conflict", CONFLICT)
    return state


def status(store, unit_dir):
    if not installed(unit_dir):
        return "absent"
    try:
        manager = Systemd(store, unit_dir)
        private_dir(manager.unit_dir, allow_readable=True, create=False)
        for name, body in units(manager).items():
            state = inspect(manager, name, body)
            if name == TIMER and (state["ActiveState"] != "active" or state["UnitFileState"] != "enabled"):
                return "inactive"
        return "active" if linger() is True else "session"
    except (Error, KeyError, OSError):
        return "unverified"


def change(store, unit_dir, enable, session=False):
    manager = Systemd(store, unit_dir)
    persistent = enable and linger() is True
    if enable and not session and not persistent:
        raise Error("monitor_linger", "Cannot confirm linger for your login. Ask your administrator to check it, "
                    "or use monitor enable --session for a trial that may stop at logout.")
    private_dir(manager.unit_dir, allow_readable=True)
    content = units(manager)
    # Preflight both names before the first write or manager change. An
    # interrupted install may have published just one of the two files.
    present = {name for name, body in content.items() if inspect(manager, name, body, missing=True)}
    if enable:
        for name, body in content.items():
            if name not in present:
                atomic(manager.unit_dir / name, body, allow_readable_parent=True)
        manager.call("daemon-reload")
        present = set(content)

    def verify():
        return {name: inspect(manager, name, body) for name, body in content.items() if name in present}

    verify()
    if TIMER in present:
        manager.call("enable" if enable else "disable", "--no-reload", TIMER)
        manager.call("daemon-reload")
        verify()
    if enable:
        manager.call("start", TIMER)
        state = verify()[TIMER]
        if state.get("UnitFileState") != "enabled" or state.get("ActiveState") != "active":
            raise Error("monitor_timer", "The monitoring timer did not start. Check monitor status.")
        return "active" if persistent else "session"
    for name in (TIMER, SERVICE):
        if name in present:
            verify()
            manager.call("stop", name)
    for name, state in verify().items():
        if (state.get("ActiveState") not in {"inactive", "failed"}
                or name == TIMER and state.get("UnitFileState") != "disabled"
                or name == SERVICE and (state.get("MainPID") != "0" or "ControlGroup" not in state
                                        or not cgroup_empty(state["ControlGroup"]))):
            raise Error("monitor_timer", "Could not confirm the monitoring timer and service stopped. Check both units.")
    for name in present:
        (manager.unit_dir / name).unlink()
    manager.call("daemon-reload")
    if any(inspect(manager, name, body, missing=True) for name, body in content.items()):
        raise Error("unit_conflict", CONFLICT)
    return "absent"
