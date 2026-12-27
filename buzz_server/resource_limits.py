"""Dedicated unit limits and independent readback from the unified cgroup hierarchy."""
from fractions import Fraction
import re

from . import supervisor
from .errors import Error


# Saved values and unit substitutions are bounded integers. No paths, unit
# fragments, percentages or strings from a worker ever enter the definition.
MIB = 1024 * 1024
FILES = {"memory_bytes": "memory.max", "swap_bytes": "memory.swap.max",
         "cpu_percent": "cpu.max", "tasks": "pids.max"}
CONTROLLERS = {"memory_bytes": "memory", "swap_bytes": "memory", "cpu_percent": "cpu", "tasks": "pids"}
NAMES = {"memory_bytes": "memory", "swap_bytes": "swap", "cpu_percent": "CPU", "tasks": "tasks"}
# ExecStartPre has its own manager status, independent of ExecMainStatus.
# Identify a missing service control even on a host that advertises it.
MISSING_EXIT = {"memory_bytes": 80, "swap_bytes": 81, "cpu_percent": 82, "tasks": 83}


def valid(values):
    if not isinstance(values, dict) or set(values) - FILES.keys():
        return False
    for key, value in values.items():
        if type(value) is not int:
            return False
        if key == "tasks":
            if not 1 <= value <= 4194304:
                return False
        elif key == "cpu_percent":
            if not 1 <= value <= 10000:
                return False
        elif value % MIB or not (0 if key == "swap_bytes" else MIB) <= value < 2**63:
            return False
    return True


def valid_manifest(doc):
    if "limits" in doc and (not doc["limits"] or not valid(doc["limits"])
                            or doc.get("phase") == "creating" and "recovery" not in doc):
        return False
    if "limits_pending" not in doc:
        return True
    return (valid(doc["limits_pending"]) and doc["limits_pending"] != doc.get("limits", {})
            and doc.get("phase") == "ready" and doc.get("desired") == "stopped"
            and not {"hold", "retired", "recovery", "iron_pending", "sender_policy_pending",
                     "owner_change_pending", "profile_change_pending"}.intersection(doc))


# systemd applies the cgroup controls before ExecStartPre. Run this fixed
# check as the service UID on *every* launch, including boot, automatic
# retries and retained worker versions. Do not import any worker code. A
# missing controller, ignored directive or relaxed cap must block ExecStart.
CHECK = ('import os,sys;g=open("/proc/self/cgroup").read().strip();'
         'p="/sys/fs/cgroup"+g[3:]+"/";'
         'checks=(a.split(",") for a in sys.argv[1:]);'
         'results=(int(code) if not os.access(p+n,os.R_OK) else '
         '0 if open(p+n).read(80).split()==v else 78 for code,n,*v in checks);'
         'sys.exit(next((r for r in results if r),0) '
         'if os.getuid() and os.geteuid() and g.startswith("0::/") else 78)')


def check_argv(values):
    args = ["/usr/bin/python3", "-ISc", CHECK]
    for key, name in FILES.items():
        if key in values:
            value = values[key]
            expected = f"{1000 * value},100000" if key == "cpu_percent" else str(value)
            args.append(f"{MISSING_EXIT[key]},{name},{expected}")
    return args


def directives(values):
    if not valid(values):
        raise Error("unsafe_state", "The saved resource limits are invalid. No unit was generated.")
    if not values:
        return ""
    lines = []
    if "memory_bytes" in values:
        lines.append(f"MemoryMax={values['memory_bytes']}")
    if "swap_bytes" in values:
        lines.append(f"MemorySwapMax={values['swap_bytes']}")
    if "cpu_percent" in values:
        lines += [f"CPUQuota={values['cpu_percent']}%", "CPUQuotaPeriodSec=100ms"]
    if "tasks" in values:
        lines.append(f"TasksMax={values['tasks']}")
    tool, option, code, *expected = check_argv(values)
    lines.append(f"ExecStartPre=:{tool} {option} '{code}' " + " ".join(expected))
    return "\n".join(lines) + "\n"


def _milliseconds(value):
    # systemctl show prints USec properties as timespans. Our fixed range
    # spans 10ms to 1min 40s, sometimes with fractional seconds.
    match = re.fullmatch(r"(?:(1)min(?: |$))?(?:([0-9]{1,4}(?:\.[0-9]{1,6})?)(ms|s))?", value)
    if not match:
        return None
    return (60000 if match[1] else 0) + Fraction(match[2] or "0") * (1000 if match[3] == "s" else 1)


def manager_matches(values, state):
    """Verify what systemd loaded. The live kernel check is separate."""
    for key, prop in (("memory_bytes", "MemoryMax"), ("swap_bytes", "MemorySwapMax"), ("tasks", "TasksMax")):
        if key in values and state.get(prop) != str(values[key]):
            return False
    if "cpu_percent" in values and (
            _milliseconds(state.get("CPUQuotaPerSecUSec", "")) != values["cpu_percent"] * 10
            or _milliseconds(state.get("CPUQuotaPeriodUSec", "")) != 100):
        return False
    return state.get("Slice") == "system.slice" and state.get("Delegate") == "no"


def _read(path):
    # These files are kernel-owned and have no useful st_size.
    with path.open(encoding="ascii") as stream:
        raw = stream.read(4097)
    if not raw or len(raw) > 4096:
        raise ValueError()
    return raw.strip()


def unavailable():
    root = supervisor.CGROUP_ROOT
    try:
        controllers = set(_read(root / "cgroup.controllers").split())
    except (OSError, UnicodeError, ValueError):
        return list(FILES)
    result = [key for key, name in CONTROLLERS.items() if name not in controllers]
    # systemd can enable a controller on demand. A missing memory.max
    # before start needn't mean memory is unavailable. If it *is* present,
    # check whether this kernel also provides the separate swap control.
    parent = root / "system.slice"
    if ("swap_bytes" not in result and (parent / "memory.max").exists()
            and not (parent / "memory.swap.max").exists()):
        result.append("swap_bytes")
    return result


def require_available(values):
    if values:
        missing = [NAMES[key] for key in unavailable() if key in values]
        if missing:
            raise Error("limits_unavailable", f"Cannot verify cgroup v2 support for {', '.join(missing)}. "
                        "Ask the host administrator to check these controls before starting.")


def _number(raw):
    if not re.fullmatch("[0-9]{1,20}", raw):
        raise ValueError()
    return int(raw)


def _cap(path, key, *, fixed_period=False):
    raw = _read(path / FILES[key])
    if key != "cpu_percent":
        return "max" if raw == "max" else _number(raw)
    quota, period = raw.split()
    period = _number(period)
    if not period or fixed_period and period != 100000:
        raise ValueError()
    return "max" if quota == "max" else Fraction(_number(quota) * 100, period)


def _metric(value):
    if isinstance(value, Fraction):
        return int(value) if value.denominator == 1 else float(value)
    return value


def readback(group, *, pid, fixed_period=False):
    """Report local ceilings and tighter ancestors. A sibling may use some
    of an ancestor's allowance. No host capacity is promised to this unit.
    """
    root = supervisor.CGROUP_ROOT
    if not re.fullmatch(r"/(?:[A-Za-z0-9_.@:-]+/)*[A-Za-z0-9_.@:-]+\.service", group) or ".." in group:
        raise ValueError()
    path = root / group[1:]
    # Cgroup membership is kernel evidence independent of the worker. No
    # process names, command lines or environment are needed. Refuse an
    # uncertain result rather than scanning an unbounded number of tasks.
    with (path / "cgroup.procs").open(encoding="ascii") as stream:
        for _ in range(8192):
            line = stream.readline(24)
            if not line:
                raise ValueError()
            if line == pid + "\n":
                break
        else:
            raise ValueError()
    unit, effective, missing = {}, {}, []
    for key in FILES:
        try:
            cap = _cap(path, key, fixed_period=fixed_period)
        except FileNotFoundError:
            missing.append(key)
            continue
        except (ValueError, OSError):
            continue
        unit[key] = _metric(cap)
        try:
            for parent in path.parents:
                if parent == root:
                    break
                inherited = _cap(parent, key)
                if inherited != "max" and (cap == "max" or inherited < cap):
                    cap = inherited
            effective[key] = _metric(cap)
        except (ValueError, OSError):
            pass
    return unit, effective, missing


def preflight_status(state):
    if state.get("Result") in ("exit-code", "start-limit-hit"):
        match = re.search(r" ; code=exited ; status=([1-9][0-9]{0,2}) }$", state.get("ExecStartPre", ""))
        if match:
            return int(match[1])


def resource_exit(state):
    if state.get("Result") in ("oom-kill", "resources"):
        return state["Result"]
    if preflight_status(state):
        return "preflight"


def report(manager, state):
    """Only verified native state authorizes a live read. Never ask the worker."""
    from .account_lifecycle import invocation
    values = manager.limits
    live = state["ActiveState"] == "active" and int(state["MainPID"]) > 1
    unit, effective, missing = {}, {}, []
    if live:
        group = state.get("ControlGroup")
        if group == "/system.slice/" + manager.binding.service and invocation(state):
            try:
                unit, effective, missing = readback(group, pid=state["MainPID"], fixed_period="cpu_percent" in values)
                # A restart during sampling invalidates even apparently
                # matching values. Recheck the binding and root unit too.
                current = manager.inspect()
                if any(current.get(k) != state.get(k) for k in
                       ("ActiveState", "MainPID", "InvocationID", "ControlGroup", "UnitFileState")):
                    unit, effective, missing = {}, {}, []
            except Error as error:
                # A lost systemctl response cannot certify these readings.
                # An actual binding or unit conflict must still veto control.
                if error.code != "account_command_failed":
                    raise
                unit, effective, missing = {}, {}, []
            except (OSError, ValueError):
                unit, effective, missing = {}, {}, []
    else:
        missing = unavailable()
        failure = preflight_status(state)
        missing.extend(k for k in FILES if k in values and k not in missing and failure == MISSING_EXIT[k])
    mismatched = [k for k in FILES if k in values and k in unit and unit[k] != values[k]]
    if not values:
        enforcement = "defaults"
    elif values.keys() & set(missing):
        enforcement = "unavailable"
    elif not live:
        enforcement = "inactive"
    elif mismatched:
        enforcement = "mismatch"
    elif values.keys() - effective.keys():
        enforcement = "unverified"
    else:
        enforcement = "verified"
    return {"requested": values, "unit": unit, "effective": effective, "unavailable": missing,
            "mismatch": mismatched, "enforcement": enforcement, "last_exit": resource_exit(state)}


class Unverified(Error):
    def __init__(self, ident, evidence):
        self.reason = "I couldn't confirm the live resource limits."
        if evidence["enforcement"] == "mismatch":
            names = ", ".join(NAMES[k] for k in evidence["mismatch"])
            self.reason = f"The live limits differ from the requested values for {names}."
        elif evidence["enforcement"] == "unavailable":
            names = ", ".join(NAMES[k] for k in evidence["unavailable"] if k in evidence["requested"])
            self.reason = f"The worker is missing required controls for {names}."
        super().__init__("limits_unverified", f"{self.reason} To stop the worker and disable automatic starts, run\n"
                         f"  buzz-server stop {ident}")


def require_active(manager, state):
    if manager.limits:
        evidence = report(manager, state)
        if evidence["enforcement"] != "verified":
            raise Unverified(manager.binding.id, evidence)
        return evidence
