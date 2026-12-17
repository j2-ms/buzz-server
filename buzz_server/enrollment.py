"""Explicit stopped-agent enrollment. The owner signs on a separate device."""
import json
import re
import sys
import time

from .errors import Error
from .profile import owner_digest, verify_owner_tag
from .storage import agent_id, read_private


NOTICE = ("Signing publicly links this agent to your Buzz identity across relays. "
          "Buzz Server attaches the grant only to kind-0 profiles before the cutoff. "
          "On NIP-AA relays where you are a member, anyone controlling the agent key may reuse it "
          "to log in as the agent with relay-level read and write access, regardless of kind=0. "
          "Sessions may outlast the cutoff. NIP-IA may let you archive the agent using its current "
          "attested profile even after the cutoff. "
          "Other agents may admit it as a same-owner peer. This grants no host access. "
          "Check both public keys and the cutoff on the signing device. Never send the owner secret.")


def register(commands, parser):
    owner = commands.add_parser("owner", help="Request, install or clear a signed profile grant")
    actions = owner.add_subparsers(dest="owner_operation", required=True, parser_class=parser)
    request = actions.add_parser("request", help="Prepare a kind-0 NIP-OA signing request and review relay implications")
    request.add_argument("id", type=agent_id)
    request.add_argument("--expires", type=int, help="Exclusive Unix timestamp (default in 30 days)")
    enroll = actions.add_parser("enroll", help="Check and install an owner-signed profile grant while stopped")
    enroll.add_argument("id", type=agent_id)
    enroll.add_argument("--file", required=True, help="Private JSON auth tag file or - for piped stdin")
    actions.add_parser("clear", help="Remove the local grant while stopped").add_argument("id", type=agent_id)


def read_tag(path):
    try:
        if path == "-":
            if sys.stdin.isatty():
                raise ValueError()
            raw = sys.stdin.buffer.read(1025)
        else:
            raw = read_private(path, 1024)
        if len(raw) <= 1024:
            tag = json.loads(raw)
            if isinstance(tag, list):
                return tag
    except (ValueError, Error, OSError, RecursionError):
        pass
    raise Error("invalid_attestation", "Supply only the JSON auth tag in a private file or pipe, at most 1024 bytes.")


def signing_request(identity, principal, expires):
    now = int(time.time())
    if expires is None:
        expires = now + 30 * 86400
    if identity == principal or not now < expires <= 4294967295:
        raise Error("invalid_attestation", "Choose distinct owner and agent keys and a future 32-bit Unix timestamp.")
    conditions = f"kind=0&created_at<{expires}"
    return {"identity": identity, "owner": principal, "conditions": conditions,
            "digest": owner_digest(identity, conditions).hex(), "notice": NOTICE}


def manage(args, doc, supervisor, save, lifecycle=None):
    dedicated = lifecycle is not None
    if dedicated:
        if not lifecycle.deployment.supports_enrollment(doc):
            raise Error("worker_upgrade_required", f"Run buzz-server worker upgrade {doc['id']} before owner enrollment.")
        lifecycle.commands.authenticate()
        report = lifecycle.target("principal", {"identity": doc["identity"]})
        principal = report.get("owner")
        if set(report) != {"owner"} or not isinstance(principal, str) or not re.fullmatch("[0-9a-f]{64}", principal):
            raise Error("target_report", "The target returned an invalid principal.")
    else:
        principal = doc["config"]["owner"]
    if args.owner_operation == "request":
        return signing_request(doc["identity"], principal, args.expires)
    if (doc["desired"] != "stopped" or
            not (supervisor.stopped() if dedicated else supervisor.stopped(doc["id"]))):
        raise Error("stop_required", "Explicitly stop and verify this agent before changing owner enrollment.")
    enrolling = args.owner_operation == "enroll"
    if enrolling:
        verify_owner_tag(args.owner_tag, doc["identity"], principal, int(time.time()))
    if dedicated:
        # If the target changes state but the response is lost, neither start
        # nor worker rollback is safe until an explicit retry or clear.
        doc["owner_change_pending"] = True
        save(doc)
        request = {"identity": doc["identity"], "owner": principal, "revision": doc["revision"] + 1}
        if enrolling:
            request["owner_auth"] = args.owner_tag
        lifecycle.target("enroll", request)
        del doc["owner_change_pending"]
        if enrolling:
            doc["enrolled_owner"] = principal
        else:
            doc.pop("enrolled_owner", None)
    elif enrolling:
        doc["owner_auth"] = args.owner_tag
    else:
        doc.pop("owner_auth", None)
    doc["revision"] += 1
    save(doc)
    return {"id": doc["id"], "identity": doc["identity"], "grant_installed": enrolling,
            "revision": doc["revision"], "profile_published": False}


def render(data):
    if "conditions" in data:
        return (f"{NOTICE}\nAgent: {data['identity']}\nOwner: {data['owner']}\n"
                f"Conditions: {data['conditions']}\nSHA-256: {data['digest']}")
    action = "installed" if data["grant_installed"] else "cleared"
    return (f"{data['id']}: local owner grant {action}. The profile will be published on the next "
            "successful start. Earlier signed profiles are unchanged.")
