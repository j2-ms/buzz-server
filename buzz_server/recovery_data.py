"""Send a fixed, isolated recovery helper to the bound account, never to root."""
import json
import re

from . import config as definitions, worker_payload
from .errors import Error


OPERATIONS = ("preview", "backup", "rehearse", "restore", "verify", "configuration", "reconcile")
FAILURES = {
    "definition": "Check the Pi configuration, revision, prompt, identity and unsupported owner grants.",
    "data": "Check target ownership, private modes, links and file limits. Forked or unsupported Pi sessions block backup.",
    "backup": "Check the private backup, transfer completeness, attempt and expected data digest.",
    "occupied": "Destination data already exists or differs from this attempt. Keep it intact and inspect offline.",
}


def _request(commands, request):
    payload = json.dumps([commands.binding.document(), request], ensure_ascii=False).encode()
    if len(payload) > 512 * 1024:
        raise Error("recovery_data", "The private recovery request exceeds 512 KiB.")

    # Use this CLI's verifier. A fresh destination has no worker installed.
    identity_source = worker_payload.source("identity").replace("from .errors import Error", worker_payload.source("errors"))
    program = worker_payload.source("recovery_target").replace("from .identity import public, decode_key", identity_source)
    return commands.target(program + "\nmain()\n", input=payload)


def adoption(commands, operation, plan, *, attempt=None, desired=None):
    """Compare the private source with operator inputs. Only a known harness label can come back."""
    if operation not in ("preview", "import", "stage", "check"):
        raise ValueError()
    config = plan["config"].copy()
    config["prompt_file"] = "/user-prompt.txt"
    if operation in {"stage", "check"}:
        definitions.preserve_sender_policy(config, {})
    request = {"operation": "adopt-" + operation, "config": config, "identity": plan["identity"],
               "source_harness": plan.get("source_harness"), "attempt": attempt, "desired": desired,
               "prompt_sha256": plan["prompt_sha256"], "revision": 1, "approved": False}
    raw = _request(commands, request)
    errors = {
        "identity": "The transferred key does not match the expected Buzz public key.",
        "source": "Check source.json against the original key, relay, owner, profile and explicit sender policy. "
                  "Only one standalone agent without a signing grant is supported.",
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
        for kind in definitions.HARNESS_NAMES:
            if (operation == "preview" or kind == plan["source_harness"]) and raw == (json.dumps({"harness": kind}) + "\n").encode():
                return kind
    raise Error("target_report", "The dedicated account did not confirm the expected adoption data.")


def inspect(commands, operation, attempt, identity, *, config=None, prompt=None, revision=None,
            approved=False, expected=None):
    if (operation not in OPERATIONS or not isinstance(attempt, str) or not re.fullmatch("[0-9a-f]{32}", attempt)
            or not isinstance(identity, str) or not re.fullmatch("[0-9a-f]{64}", identity)
            or expected is not None and (not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected))
            or operation == "restore" and expected is None):
        raise Error("recovery_data", "Invalid private recovery request. Check the attempt and expected digest.")
    request = {"operation": operation, "attempt": attempt, "identity": identity, "config": config, "prompt": prompt,
               "revision": revision, "approved": approved, "expected": expected}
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
