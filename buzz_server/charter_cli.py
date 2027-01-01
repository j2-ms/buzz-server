"""Operator-facing charter workflow. Never render assembled text or private paths."""
from collections import Counter
import json
from pathlib import Path
import shlex
import time

from . import charter, charter_proof
from .errors import Error
from .rollout import plan_id
from .storage import agent_id


def register(commands, parser):
    root = commands.add_parser("charter", help="Preview shared instructions, pilot one dedicated agent and verify before rollout",
        description="Roll out approved Git instructions to dedicated agents. A merge never changes a service.",
        epilog="Preview and plan need no sudo. Plan saves private copies without changing services. "
               "Follow the next command in each result. See docs/charters.md for a complete example.",
        examples=(("See the manifest format", "buzz-server charter example"),
                  ("Check an approved manifest", "buzz-server charter preview approved.json"),
                  ("Save a plan with one pilot", "buzz-server charter plan approved.json --pilot alice"),
                  ("Find plans after a disconnect", "buzz-server charter status")))
    commands = root.add_subparsers(dest="action", required=True, parser_class=parser, metavar="STEP")

    def step(name, purpose):
        return commands.add_parser(name, help=purpose, description=purpose, allow_abbrev=False)

    step("example", "Print an editable manifest template with deliberately incomplete approval")
    for name, purpose in (("preview", "Explain inheritance, exceptions and downtime without saving a plan"),
                          ("plan", "Pin approved bytes, identities, running states and order in a private plan")):
        sub = step(name, purpose)
        sub.add_argument("manifest", type=Path, help="Private operator JSON outside the clone, mode 0600")
        if name == "plan":
            sub.add_argument("--pilot", required=True, type=agent_id, metavar="ID", help="One affected running agent to test first")
            sub.add_argument("--remove-local", action="append", type=agent_id, default=[], metavar="ID",
                             help="Confirm removal of this agent's previous private exception. Repeat for each removal")
    for name, purpose in (
        ("status", "List local receipts or inspect a specific plan without sudo or network traffic"),
        ("review", "Write a private copy of the pinned instructions under this plan for local review"),
        ("pilot", "Switch only the pilot and issue a fresh behavior challenge"),
        ("challenge", "Recheck the installed bytes and issue a new challenge, replacing previous evidence"),
        ("verify", "Verify the signed answer to the current challenge, without publishing anything"),
        ("apply", "After a verified pilot, switch remaining agents one at a time"),
        ("resume", "Recheck approval and actual state, then continue the pilot or verified rollout"),
        ("rollback", "Restore attempted changes in reverse order without Git or source files"),
    ):
        sub = step(name, purpose)
        sub.add_argument("plan", type=plan_id, **({"nargs": "?"} if name == "status" else {}),
                         help="20-character ID from charter plan or charter status")
        if name == "review":
            sub.add_argument("id", type=agent_id, help="One agent from this plan")
        if name in ("challenge", "verify"):
            sub.add_argument("id", type=agent_id, help="Running agent installed by this plan")
        if name == "verify":
            method = sub.add_mutually_exclusive_group(required=True)
            method.add_argument("--events", type=Path, metavar="FILE", help="Offline private signed [mention, reply] JSON pair")
            method.add_argument("--query", action="store_true", help="Explicitly query this agent's configured relay under its UID")
        if name in ("pilot", "apply", "resume", "rollback"):
            sub.add_argument("--idle", action="store_true",
                             help="Confirm affected agents have finished active turns and may restart")


def execute(args):
    if args.action == "example":
        return {"action": "example", "manifest": {
            "version": 1, "repository": "/home/operator/charters", "branch": "main", "commit": "REVIEWED_FULL_COMMIT",
            "shared": ["rules.md"], "roles": {"writer": ["roles/writer.md"], "editor": ["roles/editor.md"]},
            "agents": {"alice": {"role": "writer", "local": "/home/operator/private/alice.md",
                                 "owner": "PUBLIC_KEY_HEX", "check": "Writer-v2-local"},
                       "bob": {"role": "editor", "owner": "PUBLIC_KEY_HEX", "check": "Editor-v2"}}}}
    if not getattr(args, "idle", True):
        raise Error("charter_idle", "Running agents may restart. Check active turns first, then repeat with --idle.")
    return charter.execute(args)


def _send(row):
    # The Buzz CLI sets the signed p tag without adding text to the challenge.
    return (f'buzz messages send --channel "$CHANNEL_ID" --mention {row["identity"]} '
            f"--content '{charter_proof.mention(row['challenge'])}'")


def _check_hint(plan, row):
    return (f"To test {row['id']}, use the approved signer's Buzz CLI. Set CHANNEL_ID to the test channel.\n"
            f"  {_send(row)}\n"
            "Wait for one threaded reply. Query the relay or replace --query with --events FILE.\n"
            f"  buzz-server charter verify {plan} {row['id']} --query")


def _next(data):
    if "plan" not in data:
        if any(row["step"] == "blocked" for row in data["agents"]):
            return "Resolve blocked agents, then preview again. Inspect with\n  buzz-server fleet\n  buzz-server status ID"
        if not any(row["affected"] for row in data["agents"]):
            return "All selected agents already have these instructions. No restart needed."
        if not data["pilots"]:
            return "A pilot must be running and affected. Review the selection. Stopped agents stay stopped."
        remove = "".join(f" --remove-local {i}" for i in data["removed"])
        return f"To pin this selection, run\n  buzz-server charter plan FILE --pilot {data['pilots'][0]}{remove}"
    plan, pilot = data["plan"], data["pilot"]
    rows = {row["id"]: row for row in data["agents"]}
    steps = [rows[i]["step"] for i in data["order"]]
    test = rows[pilot]
    if "reverting" in steps or ("reverted" in steps and "installed" in steps):
        return f"Check agent status before resuming rollback.\n  buzz-server charter rollback {plan} --idle"
    if "reverted" in steps:
        return "Rollback recorded. Check the restored selection and test the previous behavior separately."
    if data["approval"] != "matched":
        return "Recheck the private manifest, branch and local files before continuing. Offline rollback remains available."
    if any(row["installation"] == "drift" or row["service"] not in ("running", "stopped") and row["step"] != "applying"
           for row in rows.values()):
        return "Before continuing, inspect changed or unavailable agents with\n  buzz-server fleet"
    if test["step"] == "untouched":
        return (f"To inspect the pinned text privately, run\n  buzz-server charter review {plan} {pilot}\n"
                f"After {pilot} finishes active turns, run\n  buzz-server charter pilot {plan} --idle")
    if test["behavior"] == "failed":
        return (f"Pilot answer did not match. Review the instructions before retrying.\n"
                f"  buzz-server charter challenge {plan} {pilot}")
    if test["step"] == "installed" and test["behavior"] != "verified":
        if "challenge" not in test:
            return f"Check the pilot and request a fresh challenge.\n  buzz-server charter challenge {plan} {pilot}"
        return _check_hint(plan, test)
    for row in rows.values():
        if row.get("check_requested") and row["behavior"] != "verified":
            if "challenge" in row:
                return _check_hint(plan, row)
            return (f"Finish the behavior check for {row['id']} before continuing. To get a new code, run\n"
                    f"  buzz-server charter challenge {plan} {row['id']}")
    if "applying" in steps:
        return f"Check the interrupted agent before resuming.\n  buzz-server charter resume {plan} --idle"
    if "untouched" in steps:
        return f"Pilot verified. After the remaining agents finish active turns, run\n  buzz-server charter apply {plan} --idle"
    return "All switches recorded. Use charter verify for other running agents. Stopped agents stay stopped."


def render(data):
    if data["action"] == "example":
        return json.dumps(data["manifest"], indent=2)
    if data["action"] == "review":
        path = shlex.quote(data["file"]) if data["file"].isprintable() else "the private plan directory"
        return (f"{data['id']} · Private review copy saved in {path}\n"
                "Open it locally. Editing the copy leaves the pinned plan unchanged.")
    if data["action"] == "list":
        lines = ["Charter receipts · newest first"]
        for item in data["plans"]:
            when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(item["created"])) if item["created"] else "unknown"
            counts = ", ".join(f"{count} {step}" for step, count in Counter(item["steps"]).items())
            lines.append(f"  {item['plan']}  {when}  {counts}")
        if data["plans"]:
            lines.append("Inspect a plan with\n  buzz-server charter status PLAN")
        else:
            lines.append("No plans yet. Begin with\n  buzz-server charter example")
        return "\n".join(lines)

    plan = data.get("plan")
    rows = data["agents"]
    lines = [f"Charter {plan}" if plan else "Charter preview · no changes",
             f"Git {data['branch']} @ {data['commit']}", f"Approval {data['approval']}"]
    if plan:
        lines.append("Order  " + " → ".join(data["order"]))
    restarts = sum(bool(r.get("affected")) and r["prior_state"] == "running" for r in rows)
    offline = sum(bool(r.get("affected")) and r["prior_state"] == "stopped" for r in rows)
    lines.append(f"Planned impact  {restarts} to restart · {offline} to stay stopped · "
                 f"{sum(r['step'] == 'unchanged' for r in rows)} unchanged")
    for row in rows:
        ident = row["id"]
        label = " · pilot" if ident == data.get("pilot") else ""
        lines.append(f"\n{ident} · {row['role']}{label} · {row['step']}")
        sources = [s["kind"] + " " + s["path"] if "path" in s else "private exception" for s in row["sources"]]
        lines.append("  " + " → ".join(sources))
        if row["step"] == "blocked":
            lines.append("  Cannot plan · " + row["reason"])
            continue
        changes = ", ".join(row["layers"]) or "none"
        prior = "snapshot " + row["prior_prompt"] if row["prior_prompt"] else "agent configuration"
        route = " · Iron required" if row["iron_required"] else ""
        lines.extend([f"  {row['account']} · {row['harness']}{route} · {row['prior_state']} · {row['identity'][:12]}…",
                      f"  Changed sources {changes} · local exception {row['local']} · rollback to {prior}"])
        if not plan:
            continue
        if row.get("failure"):
            lines.append(f"  Switch paused · {row['failure']} · inspect the service before continuing")
        if row.get("drift"):
            lines.append("  Worker state changed since the last check.")
        lines.append(f"  Service {row['service']} · installation {row['installation']} · "
                     f"loading {row['loading'].replace('_', ' ')} · behavior {row['behavior']}")
        if row.get("challenge") and ident != data["pilot"] and not row.get("check_requested"):
            lines.append(f"  Optional test from the approved signer's Buzz CLI\n  {_send(row)}")
    lines.extend(["", _next(data)])
    if plan and any(r["step"] in {"applying", "installed"} for r in rows) and not any(
            r["step"] in {"reverting", "reverted"} for r in rows):
        lines.append(f"Offline rollback after checking active turns\n  buzz-server charter rollback {plan} --idle")
    return "\n".join(lines)
