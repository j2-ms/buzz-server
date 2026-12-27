"""Send a fixed, isolated recovery helper to the bound account, never to root."""
import json
import re

from . import config as definitions, worker_payload
from .errors import Error


OPERATIONS = ("preview", "backup", "rehearse", "restore", "verify", "configuration", "reconcile")
FAILURES = {
    "definition": "Check the Pi configuration, revision, prompt, identity and unsupported owner grants.",
    "grant": "Check the original full owner grant against the expected owner and agent keys. "
             "Profile-only, invalid or changed grants cannot be adopted. Never strip a grant to continue.",
    "data": "Check target ownership, private modes, links and file limits. Forked or unsupported Pi sessions block backup.",
    "backup": "Check the private backup, transfer completeness, attempt and expected data digest.",
    "occupied": "Destination data already exists or differs from this attempt. Keep it intact and inspect offline.",
}


def target_source():
    """Self-contained binding, identity and private-file checks for target UID helpers."""
    # Use this CLI's verifier. A fresh destination has no worker installed.
    identity_source = worker_payload.source("identity").replace("from .errors import Error", worker_payload.source("errors"))
    return worker_payload.source("recovery_target").replace(
        "from .identity import public, decode_key, verify_full_grant", identity_source)


def _request(commands, request):
    payload = json.dumps([commands.binding.document(), request], ensure_ascii=False).encode()
    if len(payload) > 512 * 1024:
        raise Error("recovery_data", "The private recovery request exceeds 512 KiB.")
    return commands.target(target_source() + "\nmain()\n", input=payload)


def adoption(commands, operation, plan, *, attempt=None, desired=None):
    """Preview pins an optional verified grant digest without exporting the signed tag."""
    if operation == "vacant":
        # Only before any import was authorized, with an independent operator
        # confirmation. Never ask the target whether a service can still run.
        if _request(commands, {"operation": "adopt-vacant"}) != b'{"vacant": true}\n':
            raise Error("adoption_data", "The dedicated account's transfer and managed folders must be empty "
                        "before releasing this reservation. Omit --transfer-retired to keep them reserved.")
        return
    if operation not in ("preview", "import", "stage", "check"):
        raise ValueError()
    config = plan["config"].copy()
    config["prompt_file"] = "/user-prompt.txt"
    if operation in {"stage", "check"}:
        definitions.preserve_options(config, {})
    request = {"operation": "adopt-" + operation, "config": config, "identity": plan["identity"],
               "source_harness": plan.get("source_harness"), "attempt": attempt, "desired": desired,
               "grant_sha256": plan.get("grant_sha256"),
               "prompt_sha256": plan["prompt_sha256"], "revision": 1, "approved": False}
    raw = _request(commands, request)
    errors = {
        "identity": "The transferred key does not match the expected Buzz public key.",
        "source": "Check source.json against the original key, relay, owner, profile and explicit sender policy.",
        "grant": FAILURES["grant"],
        "definition": "The staged Pi settings, prompt or desired state differ. Keep both workers offline.",
        "occupied": FAILURES["occupied"],
        "data": "Check the dedicated account's private transfer, file modes, key format and OpenSSL. See docs/adopt.md.",
    }
    # All possible responses have a fixed wire representation. Never echo target output.
    for reason, message in errors.items():
        if raw == (json.dumps({"error": reason}) + "\n").encode():
            raise Error("adoption_data", message)
    if operation in {"stage", "check"}:
        if raw == b'{"checked": true}\n':
            return
    else:
        report = re.fullmatch(rb'\{(?:"grant_sha256": "([0-9a-f]{64})", )?"harness": "([a-z-]{1,32})"\}\n', raw)
        if report:
            kind = report[2].decode("ascii")
            digest = report[1].decode("ascii") if report[1] else None
            if kind in definitions.HARNESS_NAMES and operation == "preview" and "grant_sha256" not in plan:
                if digest is not None:
                    plan["grant_sha256"] = digest
                return kind
            if kind in definitions.HARNESS_NAMES and kind == plan.get("source_harness") and digest == plan.get("grant_sha256"):
                return kind
    raise Error("target_report", "The dedicated account did not confirm the expected adoption data.")


def inspect(commands, operation, attempt, identity, *, config=None, prompt=None, revision=None,
            approved=False, expected=None, grant_sha256=None):
    if (operation not in OPERATIONS or not isinstance(attempt, str) or not re.fullmatch("[0-9a-f]{32}", attempt)
            or not isinstance(identity, str) or not re.fullmatch("[0-9a-f]{64}", identity)
            or expected is not None and (not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected))
            or operation == "restore" and expected is None
            or grant_sha256 is not None and (operation != "reconcile" or not isinstance(grant_sha256, str)
                                             or not re.fullmatch("[0-9a-f]{64}", grant_sha256))):
        raise Error("recovery_data", "Invalid private recovery request. Check the attempt and expected digest.")
    request = {"operation": operation, "attempt": attempt, "identity": identity, "config": config, "prompt": prompt,
               "revision": revision, "approved": approved, "expected": expected}
    if grant_sha256 is not None:
        request["grant_sha256"] = grant_sha256
    raw = _request(commands, request)
    try:
        if len(raw) > 512:
            raise ValueError()
        report = json.loads(raw)
        if isinstance(report, dict) and set(report) == {"error"} and report["error"] in FAILURES:
            raise Error("recovery_data", FAILURES[report["error"]])
        if operation == "reconcile":
            if isinstance(report, dict) and set(report) == {"configured"} and type(report["configured"]) is bool:
                return report["configured"]
            raise ValueError()
        if (not isinstance(report, dict) or set(report) != {"digest", "files", "bytes", "sessions"}
                or not isinstance(report["digest"], str) or not re.fullmatch("[0-9a-f]{64}", report["digest"])
                or any(type(report[k]) is not int for k in ("files", "sessions", "bytes"))
                or not 0 <= report["sessions"] < report["files"] <= 2048
                or not 64 <= report["bytes"] <= 64 * 1024 * 1024
                or expected is not None and operation != "configuration" and report["digest"] != expected):
            raise ValueError()
        return report
    except (ValueError, TypeError, RecursionError):
        raise Error("target_report", "Invalid or mismatched private recovery report. Check the account and backup.") from None
