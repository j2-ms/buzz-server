"""Send a fixed, isolated recovery helper to the bound account, never to root."""
import json
import re

from . import worker_payload
from .errors import Error


OPERATIONS = ("preview", "backup", "rehearse", "restore", "verify", "configuration", "reconcile")
FAILURES = {
    "definition": "Check the Pi configuration, revision, prompt, identity and unsupported owner grants.",
    "data": "Check target ownership, private modes, links and file limits. Forked or unsupported Pi sessions block backup.",
    "backup": "Check the private backup, transfer completeness, attempt and expected data digest.",
    "occupied": "Destination data already exists or differs from this attempt. Keep it intact and inspect offline.",
}


def inspect(commands, operation, attempt, identity, *, config=None, prompt=None, revision=None,
            approved=False, expected=None):
    if (operation not in OPERATIONS or not isinstance(attempt, str) or not re.fullmatch("[0-9a-f]{32}", attempt)
            or not isinstance(identity, str) or not re.fullmatch("[0-9a-f]{64}", identity)
            or expected is not None and (not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected))
            or operation == "restore" and expected is None):
        raise Error("recovery_data", "Invalid private recovery request. Check the attempt and expected digest.")
    request = {"operation": operation, "attempt": attempt, "identity": identity, "config": config, "prompt": prompt,
               "revision": revision, "approved": approved, "expected": expected}
    payload = json.dumps([commands.binding.document(), request], ensure_ascii=False).encode()
    if len(payload) > 512 * 1024:
        raise Error("recovery_data", "The private recovery request exceeds 512 KiB.")

    # Use this CLI's verifier. A fresh destination has no worker installed.
    identity_source = worker_payload.source("identity").replace("from .errors import Error", worker_payload.source("errors"))
    program = worker_payload.source("recovery_target").replace("from .identity import public", identity_source)
    raw = commands.target(program + "\nmain()\n", input=payload)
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
