#!/usr/bin/env python3
"""Bounded cgroup-v2 readback on a disposable systemd host. No network or load test."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time


ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
SUDO = ["/usr/bin/sudo", "--non-interactive", "--"]
SYSTEMCTL = ["/usr/bin/systemctl", "--system"]
WORKER = """import os,sys,subprocess
assert os.getuid()==int(sys.argv[1])!=0
child=subprocess.Popen(["/usr/bin/sleep","40"])
with open(sys.argv[2],"w") as stream:
    print(VERSION,child.pid,file=stream)
child.wait()
"""


def run(command, check=True):
    return subprocess.run(command, env=ENV, cwd="/", stdin=subprocess.DEVNULL, timeout=8,
                          capture_output=True, check=check, text=True)


def state(name, *, failed=False):
    fields = ("Id,User,Group,MainPID,ControlGroup,InvocationID,ActiveState,Result,ExecStartPre,ExecStartPreEx,"
              "Slice,Delegate,MemoryMax,MemorySwapMax,CPUQuotaPerSecUSec,CPUQuotaPeriodUSec,TasksMax")
    if not failed:
        fields += ",ExecStart,ExecStartEx"
    result = run([*SYSTEMCTL, "show", name, "--all", "--property=" + fields])
    data = dict(line.split("=", 1) for line in result.stdout.splitlines())
    assert data["Id"] == name and data["User"] == str(os.getuid()) and data["Group"] == str(os.getgid())
    if failed:
        assert data["ActiveState"] == "failed" and data["MainPID"] == "0"
        return data
    assert data["ActiveState"] == "active" and int(data["MainPID"]) > 1
    assert data["ControlGroup"] == "/system.slice/" + name
    return data


@contextmanager
def unit(name, directives, command, *, expect_failure=False):
    # All service code, including the fixed preflight, runs at the runner's
    # unprivileged UID. Only the two system utilities run through sudo.
    result = run([*SUDO, "/usr/bin/systemd-run", "--system", "--quiet", "--service-type=exec",
                  "--expand-environment=no", *([] if expect_failure else ["--collect"]),
                  "--unit=" + name, f"--uid={os.getuid()}", f"--gid={os.getgid()}",
                  "--property=NoNewPrivileges=yes", "--property=PrivateNetwork=yes",
                  "--property=RuntimeMaxSec=30", "--property=TimeoutStopSec=2",
                  *("--property=" + line for line in directives.splitlines()), *command], check=False)
    if result.returncode:
        if not expect_failure:
            result.check_returncode()
        from buzz_server import resource_limits as resources
        failed = state(name, failed=True)
        try:
            assert resources.resource_exit(failed) == "preflight"
            assert resources.preflight_status(failed) == resources.MISSING_EXIT["swap_bytes"]
            yield
        finally:
            run([*SUDO, *SYSTEMCTL, "reset-failed", name])
        return
    try:
        assert not expect_failure, "A missing cgroup control did not prevent worker launch"
        yield
    finally:
        run([*SUDO, *SYSTEMCTL, "stop", name])
        # A transient unit is collected after stop. Wait for the name to
        # become vacant before installing the upgraded fixture payload.
        end = time.monotonic() + 3
        while run([*SYSTEMCTL, "show", name, "--property=LoadState"], check=False).stdout.strip() != "LoadState=not-found":
            if time.monotonic() >= end:
                raise AssertionError("Stopped transient fixture has not been collected")
            time.sleep(0.05)


def observe(name, marker, version, worker, limits, resources):
    from buzz_server.account_supervisor import check_execution
    end = time.monotonic() + 3
    while not marker.exists() or not marker.stat().st_size:
        if time.monotonic() >= end:
            raise AssertionError("Fixture child was not observed")
        time.sleep(0.05)
    installed, child = marker.read_text().split()
    assert installed == version and int(child) > 1
    data = state(name)
    check_execution(data["ExecStart"], worker)
    check_execution(data["ExecStartEx"], worker, extended=True)
    check_execution(data["ExecStartPre"], resources.check_argv(limits))
    check_execution(data["ExecStartPreEx"], resources.check_argv(limits), extended=True)
    assert resources.manager_matches(limits, data)
    group = data["ControlGroup"]
    for pid in (child, data["MainPID"]):
        assert Path(f"/proc/{pid}/cgroup").read_text().strip() == "0::" + group
    local, effective, missing = resources.readback(group, pid=data["MainPID"], fixed_period=True)
    assert not missing and local == limits and effective.keys() == limits.keys()
    assert all(effective[k] <= limit for k, limit in limits.items())
    assert state(name)["InvocationID"] == data["InvocationID"]
    return data["InvocationID"]


def exercise(folder):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from buzz_server import resource_limits as resources

    limits = {"memory_bytes": 96 * resources.MIB, "swap_bytes": 0, "cpu_percent": 25, "tasks": 16}
    sibling = {**limits, "memory_bytes": 64 * resources.MIB, "cpu_percent": 15, "tasks": 8}
    prefix = "buzz-server-fixture-" + secrets.token_hex(12)
    control = prefix + "-other.service"
    requested = resources.directives(limits)
    marker = folder / "child"
    name = prefix + ".service"
    with unit(control, resources.directives(sibling), ["/usr/bin/sleep", "40"]):
        before = state(control)
        other = resources.readback(before["ControlGroup"], pid=before["MainPID"])
        assert other[0] == sibling
        for version in ("one", "two"):
            script = folder / f"worker-{version}.py"
            script.write_text(f"VERSION = {version!r}\n" + WORKER)
            worker = ["/usr/bin/python3", "-I", str(script), str(os.getuid()), str(marker)]
            with unit(name, requested, worker):
                first = observe(name, marker, version, worker, limits, resources)
                marker.unlink()
                run([*SUDO, *SYSTEMCTL, "restart", name])
                assert observe(name, marker, version, worker, limits, resources) != first
                marker.unlink()
        # Only the fixture's lookup is changed. Never disable a host controller.
        absent = requested.replace("memory.swap.max,0", "missing.control,0")
        assert absent != requested
        with unit(prefix + "-absent.service", absent, worker, expect_failure=True):
            assert not marker.exists()
        after = state(control)
        assert all(before[k] == after[k] for k in ("MainPID", "InvocationID", "ControlGroup"))
        assert resources.readback(after["ControlGroup"], pid=after["MainPID"]) == other
    print("PASS cgroup limits for two payloads, idle worker and child, restart, missing control and sibling isolation")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True,
                        help="Run transient services on an isolated, disposable systemd host with operator sudo")
    parser.parse_args()
    if not __debug__ or 0 in {os.getuid(), os.geteuid(), os.getgid(), os.getegid()}:
        parser.error("Run as the unprivileged fixture account with assertions enabled.")
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="buzz-limits-") as root:
        exercise(Path(root))
