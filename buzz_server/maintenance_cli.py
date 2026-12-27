"""Maintenance command surface. Keep every service-changing step explicit."""
import argparse
from collections import Counter
import sys

from . import maintenance_renew, terminal
from .rollout import plan_id
from .storage import agent_id


def register(commands, parser):
    root = commands.add_parser("maintain", help="Renew sign-ins privately or pilot a qualified worker upgrade",
        description="Plan maintenance on this host. A preview never installs, stops or signs in.",
        formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False,
        epilog="""Choose a starting point
  buzz-server maintain renew preview     See sign-ins due through next Monday
  buzz-server maintain preview           Check bundles, shared dependencies and rollback
  buzz-server maintain status            Find saved worker plans after a disconnect

Plan saves a private receipt. Only pilot, apply, resume and rollback can
switch workers. Confirm idle agents individually after checking active turns.
See docs/maintenance.md for recovery, Iron checks and safe automation.""")
    steps = root.add_subparsers(dest="action", required=True, parser_class=parser, metavar="STEP")
    maintenance_renew.register(steps, parser)

    def step(name, purpose):
        return steps.add_parser(name, help=purpose, description=purpose, allow_abbrev=False)

    for name, purpose in (
        ("preview", "Check this CLI's worker against the fleet or specific agents without saving"),
        ("plan", "Freeze the reviewed IDs, running states, qualified candidate and pilot"),
    ):
        sub = step(name, purpose)
        sub.add_argument("ids", type=agent_id, metavar="ID", nargs="+" if name == "plan" else "*",
                         help="Dedicated agents to include")
        if name == "plan":
            sub.add_argument("--pilot", type=agent_id, required=True, metavar="ID", help="Running pilot from this preview")
            sub.add_argument("--approve", required=True, metavar="CODE", help="Approve the exact worker and selection shown")
            sub.add_argument("--iron-compatible", metavar="CODE",
                             help="Separately attest that the external gateway and policy match the qualified Iron route")
    for name, purpose in (
        ("status", "Find receipts or compare one plan to this host without sudo"),
        ("pilot", "Upgrade just the named pilot and wait for a reply check"),
        ("verify", "Record a real reply check for the exact running invocation, including after rollback"),
        ("apply", "After a verified pilot, upgrade eligible members in order"),
        ("resume", "Recheck approval and actual state before continuing an interrupted upgrade or rollback"),
        ("revoke", "Permanently withdraw forward approval for this plan, keeping rollback available"),
        ("rollback", "Restore prior bundles in reverse order. Pause for each running Iron check or pilot reply"),
    ):
        sub = step(name, purpose)
        sub.add_argument("plan", type=plan_id, help="20-character ID shown by plan or status",
                         **({"nargs": "?"} if name == "status" else {}))
        if name == "status":
            sub.add_argument("--attention", action="store_true", help="Only outstanding work and unknowns")
        if name in ("pilot", "apply", "resume", "rollback"):
            sub.add_argument("--idle", action="append", default=[], type=agent_id, metavar="ID",
                             help="I checked this agent has no active turns and may restart now. Repeat per agent")
        if name == "verify":
            sub.add_argument("id", type=agent_id, help="Running agent shown in status")
            choice = sub.add_mutually_exclusive_group(required=True)
            choice.add_argument("--confirm", metavar="INVOCATION", help="I verified a fresh threaded reply under this key")
            choice.add_argument("--failed", metavar="INVOCATION", help="My check failed. Block further upgrades")


def execute(args):
    if args.action == "renew":
        return maintenance_renew.execute(args)
    from . import maintenance
    if not args.json and sys.stderr.isatty() and args.action in ("preview", "plan"):
        terminal.notice("Checking local workers and rollback files. No services will change.")
    return maintenance.execute(args)


def _preview(data):
    counts = Counter(r["step"] for r in data["agents"])
    restarts = sum(r["desired"] == "running" and r["step"] == "eligible" for r in data["agents"])
    lines = ["Worker preview · read only",
             f"{counts['eligible']} eligible · {restarts} would restart · {counts['current']} current · {counts['deferred']} deferred",
             "Candidate SHA-256  " + data["candidate"]]
    for group in data["groups"]:
        versions = ", ".join(f"{k} {v or 'unknown'}" for k, v in group["versions"].items())
        lines.append(f"  {group['kind']} · {group['owner']} · {versions}    " + ", ".join(group["agents"]))
    for warning in data["warnings"]:
        lines.append("Check fleet coverage · " + warning.replace("_", " "))
    ids = []
    for row in data["agents"]:
        ident = row["id"]
        notes = [row["harness"] or "unknown harness", row["version"] or "unknown version",
                 row["desired"] or "state unknown", row["step"]]
        if row["reason"]:
            notes.append(row["reason"].replace("_", " "))
        if row["step"] == "eligible":
            ids.append(ident)
            notes.append("restart" if row["desired"] == "running" else "stays stopped")
            notes.append("rollback ready")
        if row["protected"]:
            notes.append("Iron required")
        lines.append(f"  {ident}   " + " · ".join(notes))
        if row.get("identity"):
            lines.append(f"    {row['account']}   {row['identity']}")
        hint = {"iron_unverified": f"Check the baseline traffic with\n  buzz-server iron verify {ident}",
                "cli_owned": "Same-account workers follow the operator CLI.",
                "worker_upgrade_required": "Review the single-agent procedure in docs/service-accounts.md.",
                "login_past": "Check the reminder with\n  buzz-server maintain renew preview",
                "sign_in_pending": "Find this sign-in to finish or defer it\n  buzz-server maintain renew status",
                "external_unqualified": "Check this external harness separately with the host administrator."}.get(row["reason"])
        if hint:
            lines.append("    " + hint)
    if not data["agents"]:
        lines.append("No managed agents found. Check\n  buzz-server fleet")
    codes = data["approval"]
    if codes:
        lines += ["Choose a running pilot from " + ", ".join(data["pilots"]),
                  "Review these eligible IDs and the bundle. Preview a smaller selection to change the scope."]
        command = f"  buzz-server maintain plan {' '.join(ids)} --pilot {data['pilots'][0]} --approve {codes['worker']}"
        if codes["iron"]:
            lines.append("Confirm the qualified Iron version, trust and required proxy policy with its operator first.")
            command += " --iron-compatible " + codes["iron"]
        lines += ["To approve and save this selection without switching services, run", command]
    elif ids:
        lines.append("Choose up to 64 agents including a running pilot. Protected selections require a running Iron pilot.")
    if any(r["reason"] for r in data["agents"]):
        lines.append("Deferred agents stay outside the plan. Investigate with\n  buzz-server fleet ID")
    return "\n".join(lines)


def render(data):
    if data["action"] == "renew":
        return maintenance_renew.render(data)
    if data["action"] == "preview":
        return _preview(data)
    if data["action"] == "list":
        lines = ["Worker plans · newest first"]
        for item in data["plans"]:
            lines.append(f"  {item['plan']}   {item['state']}   pilot {item['pilot'] or 'unknown'}")
        return "\n".join(lines + ["Open a plan with\n  buzz-server maintain status PLAN\n"
                                  "Or start with\n  buzz-server maintain preview"])
    lines = [f"Worker plan {data['plan']} · {data['state']} · approval {data['approval']}",
             f"Target {data['version']} · SHA-256 {data['candidate'][:16]}…",
             f"Pilot {data['pilot']} · {data['total']} planned · {data['outstanding']} need attention"]
    for row in data["agents"]:
        version = row["selected_version"] or "version unknown"
        if row["selected_version"] and row["selected_version"] != row["prior_version"]:
            version = row["prior_version"] + " → " + version
        notes = [row["step"], version, row["service"], row["installation"]]
        if row["reply"] != "unknown":
            notes.append("reply " + row["reply"])
        if row["iron"] is not None:
            notes.append("Iron " + row["iron"])
        if row["failure"]:
            notes.append(row["failure"].replace("_", " "))
        if row["reason"]:
            notes.append(row["reason"].replace("_", " "))
        lines.append(f"  {row['id']}   " + " · ".join(notes))
        if row["invocation"] and row["installation"] in ("verified", "restored"):
            lines.append(f"    {row['account']} · invocation {row['invocation']}")
            if row["reply"] == "unknown":
                lines.append("    Worker ready. No reply check recorded.")
    if data["next"]:
        lines.extend(data["next"])
    return "\n".join(lines)
