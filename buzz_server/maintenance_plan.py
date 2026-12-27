"""Qualify a concrete set of managed worker switches, never an open-ended fleet filter."""
from collections import Counter
from hashlib import sha256
from types import SimpleNamespace
import os

from . import fleet, iron, iron_route, maintenance_renew, maintenance_worker as worker, pi, rollout, runtime
from .account_deployment import digest
from .errors import Error
from .rollout import Rollout, encode, require
from .storage import atomic, read_private


KIND = "worker"
LIMIT = 64
UNSAFE = {"hold_unverified", "unexpected_stop", "readiness_unknown", "transition", "autostart",
          "worker_failed", "relay_failed", "harness_failed", "authorization_failed", "login_past", "resource_limits",
          "stop_mismatch", "stop_unverified", "configuration_incomplete", "recovery", "adoption", "shared_uid"}


def scan(store, args):
    report = fleet.execute(SimpleNamespace(state_dir=store.root, unit_dir=args.unit_dir, through=None,
                                           deadlines=None, id=None, attention=False))
    rows = {}
    for row in report["agents"]:
        ident = row["id"]
        if row["scope"] == "system" and row["uid"] is None and "system_inventory" not in report["warnings"]:
            report["warnings"].append("system_inventory")
        if ident in rows:
            row["error"] = "ambiguous_id"
        rows[ident] = row
    return rows, report["warnings"]


def issue(row, warnings):
    if row is None:
        return "not_found"
    if row["error"]:
        return row["error"]
    if row["scope"] != "system":
        return "cli_owned"
    if row.get("retired"):
        return "retired"
    if row["hold"]:
        return "held"
    if row["harness"] not in ("goose", "pi"):
        return "external_unqualified"
    if warnings:
        return "incomplete_inventory"
    if row["shared_uid"] is not False:
        return "shared_uid"
    return next((reason for reason in row["reasons"] if reason in UNSAFE), None)


def external(protected):
    """Check the fixed host entry points and pin what was qualified separately."""
    versions = pi.preflight()
    if protected:
        iron_route.require_runtime()
    paths = [spec[0] for spec in pi.PACKAGES.values()]
    paths.append("/usr/local/bin/node" if os.path.lexists("/usr/local/bin/node") else "/usr/bin/node")
    files = []
    for entry in paths:
        path = runtime.check_system_tool(entry)
        s = path.lstat()
        files.append([str(path), s.st_dev, s.st_ino, s.st_size, s.st_ctime_ns])
    return {"versions": {k: versions[k] for k in ("pi", "pi_acp", "node")},
            "files": sha256(encode(files)).hexdigest()}


def code(value):
    return sha256(encode(value)).hexdigest()[:20]


def approval(candidate, before, host_tools):
    protected = {i: b["route"] for i, b in before.items() if b["protected"]}
    # Gateway qualification is a separate operator assertion. Never infer the
    # deployed Iron version or audit evidence from a worker capability bit.
    return {"worker": code([KIND, candidate, before, host_tools]),
            "iron": code(["iron", iron.VERSION, protected, host_tools]) if protected else None}


def eligible_pilots(before):
    needs_iron = any(b["protected"] for b in before.values())
    return sorted(i for i, b in before.items() if b["desired"] == "running" and (not needs_iron or b["protected"]))


def groups(before, candidate, host_tools):
    """Operator-safe dependency groups. Never emit proxy paths, hosts or CA tokens."""
    routes = {}
    result = []
    for ident, target in before.items():
        if target["protected"]:
            routes.setdefault(target["route"], []).append(ident)
    if before:
        result.append({"kind": "worker", "owner": "managed", "agents": sorted(before),
                       "versions": {"worker": candidate["version"],
                                    **{k: v["version"] for k, v in candidate["tools"].items()}}})
    if host_tools:
        result.append({"kind": "pi", "owner": "host", "versions": host_tools["versions"],
                       "agents": sorted(i for i, b in before.items() if b["harness"] == "pi")})
    for members in sorted(routes.values()):
        result.append({"kind": "iron", "owner": "external", "agents": sorted(members),
                       "versions": {"qualified": iron.VERSION, "observed": None}})
    return result


def preview(store, args):
    rows, warnings = scan(store, args)
    selected = args.ids or sorted(rows)
    if len(set(selected)) != len(selected) or (args.ids and len(args.ids) > LIMIT):
        raise Error("usage", "Select up to 64 distinct agent IDs.")
    candidate = worker.candidate()
    before, records = {}, []
    tools = {}
    for ident in sorted(selected):
        row = rows.get(ident)
        record = {"id": ident, "step": "deferred", "reason": issue(row, warnings),
                  "desired": row and row["desired"], "harness": row and row["harness"],
                  "owner": row and row["worker_owner"], "login": row and row["login"]["status"],
                  "version": row and row["versions"]["worker"], "rollback": "unknown",
                  "protected": bool(row and row["iron"])}
        records.append(record)
        if record["reason"]:
            continue
        if maintenance_renew.busy(store, ident):
            record["reason"] = "sign_in_pending"
            continue
        try:
            pin = worker.snapshot(store, ident)
            record.update(protected=pin["protected"], version=pin["worker"]["version"],
                          account=pin["account"], identity=pin["identity"], rollback="ready")
            if worker.current(pin, candidate):
                record["step"] = "current"
                continue
            if not worker.upgradeable(pin, candidate):
                record["reason"] = "unqualified"
                continue
            if pin["harness"] == "pi" and pin["protected"] not in tools:
                tools[pin["protected"]] = external(pin["protected"])
            if pin["protected"] and pin["invocation"] and not worker.iron_verified(store, ident, pin["invocation"]):
                record["reason"] = "iron_unverified"
                continue
            if pin["desired"] != row["desired"] or pin["uid"] != row["uid"] or pin["harness"] != row["harness"]:
                record["reason"] = "changed"
                continue
            before[ident] = pin
            record["step"] = "eligible"
        except fleet.UNREADABLE as error:
            record["reason"] = error.code if isinstance(error, Error) else "unreadable"
    identities = Counter(v["identity"] for v in before.values())
    for record in records:
        ident = record["id"]
        if ident in before and identities[before[ident]["identity"]] != 1:
            record.update(step="deferred", reason="duplicate_identity")
            del before[ident]
    needs_pi = any(b["harness"] == "pi" for b in before.values())
    host_tools = tools[any(b["protected"] for b in before.values())] if needs_pi else None
    if needs_pi and any(v != host_tools for v in tools.values()):
        raise Error("maintenance_changed", "The host runtime changed during preview. Check the installation and repeat.")
    codes = approval(candidate, before, host_tools)
    pilots = eligible_pilots(before)
    if args.action == "preview":
        return {"action": "preview", "agents": records, "warnings": warnings, "pilots": pilots,
                "candidate": candidate["sha256"], "groups": groups(before, candidate, host_tools),
                "approval": codes if pilots and len(before) <= LIMIT else None}
    if set(before) != set(selected) or args.pilot not in pilots:
        raise Error("maintenance_selection", "Select only eligible agents and a running pilot. Include a protected pilot "
                    "for Iron. Run buzz-server maintain preview again.")
    if args.approve != codes["worker"] or args.iron_compatible != codes["iron"]:
        raise Error("maintenance_approval", "Selection or qualification differs from the preview. Check the worker code "
                    "and any separate Iron compatibility code before planning.")
    order = [args.pilot] + sorted(set(before) - {args.pilot})
    inputs = {"candidate": candidate, "external": host_tools, "approval": codes}
    journal = Rollout.create(store, rollout.freeze(store, KIND, inputs, before, order))
    atomic(journal.folder / "approval.json", encode({"plan": journal.id, **codes}))
    return journal


def approved(journal):
    try:
        path = journal.folder / "approval.json"
        if path.lstat().st_nlink == 1 and read_private(path, 512) == encode(
                {"plan": journal.id, **journal.plan["inputs"]["approval"]}):
            return True
    except (Error, OSError):
        pass
    return False


def recheck(journal):
    inputs = journal.plan["inputs"]
    if not approved(journal):
        raise Error("maintenance_approval", "Approval is absent or revoked. Inspect the plan or roll back.")
    protected = any(b["protected"] for b in journal.plan["before"].values())
    if (worker.candidate() != inputs["candidate"]
            or inputs["external"] and external(protected) != inputs["external"]
            or approval(inputs["candidate"], journal.plan["before"], inputs["external"]) != inputs["approval"]):
        raise Error("maintenance_changed", "The candidate or host qualification changed. Preview again or roll back.")


def revoke(journal):
    atomic(journal.folder / "approval.json", encode({"plan": journal.id, "revoked": True}))


def validate(journal):
    inputs, before = journal.plan["inputs"], journal.plan["before"]
    require(isinstance(inputs, dict) and set(inputs) == {"candidate", "external", "approval"})
    require(len(journal.order) <= LIMIT and set(journal.order) == set(before))
    candidate = inputs["candidate"]
    require(worker.valid_candidate(candidate))
    for ident, target in before.items():
        require(worker.validate(target)["id"] == ident and target["harness"] in ("pi", "goose"))
    require(journal.pilot in eligible_pilots(before) and
            all(len(set(v[key] for v in before.values())) == len(before) for key in ("uid", "identity")))
    require(journal.order[1:] == sorted(set(before) - {journal.pilot}))
    host_tools = inputs["external"]
    require((host_tools is not None) == any(b["harness"] == "pi" for b in before.values()))
    if host_tools is not None:
        require(isinstance(host_tools, dict) and set(host_tools) == {"versions", "files"}
                and digest(host_tools["files"], 64) and isinstance(host_tools["versions"], dict)
                and set(host_tools["versions"]) == {"pi", "pi_acp", "node"}
                and all(isinstance(v, str) and len(v) <= 40 and v.replace(".", "").isdigit()
                        for v in host_tools["versions"].values()))
    # Keep the original approval readable even after qualification changes.
    # Compare against the current release again only before forward effects.
    codes = inputs["approval"]
    require(isinstance(codes, dict) and set(codes) == {"worker", "iron"}
            and codes["worker"] == code([KIND, candidate, before, host_tools])
            and (codes["iron"] is None or digest(codes["iron"], 20))
            and (codes["iron"] is not None) == any(b["protected"] for b in before.values()))
