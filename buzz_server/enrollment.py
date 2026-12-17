"""Explicit stopped-agent enrollment. The owner signs on a separate device."""
import datetime
import json
import re
import sys
import time

from .errors import Error
from .profile import owner_digest, verified_owner_cutoff, verify_owner_tag
from .storage import agent_id, read_private


def notice(expires):
    lifetime = ("Permanent grant. No expiry. Anyone controlling the agent key can reuse this grant indefinitely. "
                if expires is None else "Temporary grant. Sessions may outlast the cutoff. ")
    return (lifetime + "Signing publicly links this agent to you across relays. "
            "Buzz Server uses the grant only on kind-0 profiles. NIP-AA relays may ignore kind=0 and allow "
            "the agent to log in with relay-level read and write access where you are a member. "
            "Clearing the grant locally cannot revoke copies. NIP-IA may let you archive the agent. "
            "Other agents may admit it as a same-owner peer. This grants no host access. "
            "Check both public keys and the lifetime on the signing device. Never send the owner secret.")


def register(commands, parser):
    owner = commands.add_parser("owner", help="Request a profile grant, install a signed grant or clear ownership")
    actions = owner.add_subparsers(dest="owner_operation", required=True, parser_class=parser)
    request = actions.add_parser("request", help="Prepare a kind-0 NIP-OA signing request and review relay implications")
    request.add_argument("id", type=agent_id)
    request.add_argument("--expires", type=int, help="Optional exclusive Unix timestamp. Omit for a permanent profile grant.")
    enroll = actions.add_parser("enroll", help="Check and install an owner-signed grant while stopped")
    enroll.add_argument("id", type=agent_id)
    enroll.add_argument("--full", action="store_true",
                        help="Require a permanent unrestricted Desktop grant. The agent may direct your coding agents "
                             "and access your relays. Clearing or replacing the grant cannot revoke copies.")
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
    if identity == principal:
        raise Error("invalid_attestation", "Choose distinct owner and agent keys.")
    if expires is not None and (type(expires) is not int or not int(time.time()) < expires <= 4294967295):
        raise Error("invalid_attestation", "Choose a future Unix timestamp up to 4294967295 or omit --expires.")
    conditions = "kind=0" if expires is None else f"kind=0&created_at<{expires}"
    return {"identity": identity, "owner": principal, "conditions": conditions,
            "digest": owner_digest(identity, conditions).hex(), "notice": notice(expires)}


def summary(doc, *, current_worker=True):
    """Report local enrollment only. No signature or claim about relay state."""
    if doc.get("owner_change_pending"):
        return {"owner_grant": {"state": "pending"}}
    if "owner_auth" in doc:
        try:
            cutoff = verified_owner_cutoff(doc["owner_auth"], doc["identity"], doc["config"]["owner"])
            full = doc["owner_auth"][2] == ""
        except Error:
            return {"owner_grant": {"state": "invalid"}}
    elif "enrolled_owner" in doc:
        if not current_worker:
            return {"owner_grant": {"state": "upgrade_required"}}
        if "owner_expires" not in doc:
            return {"owner_grant": {"state": "legacy"}}
        cutoff = doc["owner_expires"]
        full = doc.get("owner_full", False)
    else:
        return {}
    if cutoff is None:
        return {"owner_grant": {"state": "permanent", "scope": "full" if full else "profile"}}
    state = "expired" if int(time.time()) >= cutoff else "temporary"
    return {"owner_grant": {"state": state, "expires": cutoff, "scope": "profile"}}


def describe(grant):
    if grant.get("scope") == "full":
        return "Full ownership. Permanent, all event kinds. Replacing or clearing cannot revoke copies."
    if "expires" in grant:
        cutoff = datetime.datetime.fromtimestamp(grant["expires"], datetime.UTC).isoformat()
        if grant["state"] == "expired":
            return f"Owner grant expired at {cutoff}. New profiles omit it until you enroll again."
        return f"Temporary profile-only owner grant until {cutoff}."
    return {
        "permanent": "Permanent profile-only owner grant with no expiry.",
        "pending": "Interrupted owner grant change. Retry enrollment or clear it while stopped.",
        "invalid": "Invalid owner grant. Replace or clear it while stopped.",
        "upgrade_required": "Upgrade this agent's worker before the existing owner grant expires to avoid startup failure.",
        "legacy": "Earlier temporary owner grant. Cutoff unrecorded. Sign again for permanent ownership.",
    }[grant["state"]]


def manage(args, doc, supervisor, save, lifecycle=None):
    dedicated = lifecycle is not None
    full = getattr(args, "full", False)
    if dedicated:
        if (not lifecycle.deployment.supports_enrollment(doc)
                or args.owner_operation != "clear" and not lifecycle.deployment.supports_owner_lifetime(doc)
                or full and not lifecycle.deployment.supports_full_ownership(doc)):
            raise Error("worker_upgrade_required", f"Run buzz-server worker upgrade {doc['id']} before owner enrollment.")
        lifecycle.commands.authenticate()
        report = lifecycle.target("principal", {"identity": doc["identity"]})
        principal = report.get("owner")
        if set(report) != {"owner"} or not isinstance(principal, str) or not re.fullmatch("[0-9a-f]{64}", principal):
            raise Error("target_report", "The target returned an invalid principal.")
    else:
        principal = doc["config"]["owner"]
    if args.owner_operation == "request" and not full:
        return signing_request(doc["identity"], principal, args.expires)
    if (doc["desired"] != "stopped" or
            not (supervisor.stopped() if dedicated else supervisor.stopped(doc["id"]))):
        raise Error("stop_required", "Explicitly stop and verify this agent before changing owner enrollment.")
    if args.owner_operation == "request":
        if principal == doc["identity"]:
            raise Error("invalid_attestation", "Choose distinct owner and agent keys.")
        # Desktop's native signer constructs the preimage from the agent key.
        return {"identity": doc["identity"], "owner": principal, "conditions": ""}
    enrolling = args.owner_operation == "enroll"
    if enrolling:
        cutoff = verify_owner_tag(args.owner_tag, doc["identity"], principal, int(time.time()))
        if (args.owner_tag[2] == "") != full:
            message = ("Full ownership requires an unrestricted Desktop signature." if full else
                       "Unrestricted grant refused. Only use --full if you trust this agent to direct your coding agents.")
            raise Error("owner_scope", message)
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
        doc.pop("owner_full", None)
        if enrolling:
            doc["enrolled_owner"] = principal
            doc["owner_expires"] = cutoff
            if full:
                doc["owner_full"] = True
        else:
            doc.pop("enrolled_owner", None)
            doc.pop("owner_expires", None)
    elif enrolling:
        doc["owner_auth"] = args.owner_tag
    else:
        doc.pop("owner_auth", None)
    doc["revision"] += 1
    save(doc)
    return {"id": doc["id"], "identity": doc["identity"], "grant_installed": enrolling,
            "revision": doc["revision"], "profile_published": False, **({"full": True} if full else {})}


def render(data):
    if "conditions" in data:
        return (f"{data['notice']}\nAgent: {data['identity']}\nOwner: {data['owner']}\n"
                f"Conditions: {data['conditions']}\nSHA-256: {data['digest']}")
    action = "installed" if data["grant_installed"] else "cleared"
    if data.get("full"):
        action = "installed with full ownership (all event kinds, no expiry)"
    return (f"{data['id']}: local owner grant {action}. The profile will be published on the next "
            "successful start. Earlier signatures remain usable.")
