"""Check one signed behavior sample independently of delivery evidence."""
from pathlib import Path
import re
import time

from . import charter_deployment, move, recovery_reply
from .errors import Error


def mention(challenge):
    return f"Charter check {challenge}"


def verify(identity, owner, challenge, since, expected, events, *, store=None, ident=None, interactive=False):
    """Accept a fresh signed answer to a neutral prompt. Retain only the reply ID."""
    try:
        if (not re.fullmatch("[0-9a-f]{64}", owner) or not re.fullmatch("[0-9a-f]{64}", identity)
                or owner == identity or not re.fullmatch("[0-9a-f]{24}", challenge)
                or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9-]{5,47}", expected)
                or type(since) is not int or not 0 < since <= int(time.time())):
            raise ValueError()
        if events is not None:
            raw = move.private(Path(events), 256 * 1024)
        else:
            if store is None or ident is None:
                raise ValueError()
            manager = charter_deployment.query_manager(store, ident, identity, interactive=interactive)
            manager.commands.authenticate()
            raw = recovery_reply.query_thread(manager, None, owner, identity, challenge, since, charter=True)
        request, reply = recovery_reply.signed_thread(raw, owner, identity, since)
        if request["content"] != mention(challenge) or any(t[0] == "e" for t in request["tags"]):
            raise ValueError()
    except (Error, KeyError, OSError, ValueError, TypeError, RuntimeError):
        hint = ("Check the private JSON pair [mention, reply] in --events." if events is not None
                else "Check sudo, the configured owner and relay access. For multiple replies, use --events with a private signed pair.")
        raise Error("charter_proof", "Behavior unverified. Use the displayed Buzz CLI command in a new thread. "
                    "The mention belongs in --mention only. Extra text in --content is rejected. " + hint) from None
    if reply["content"] != f"{expected} {challenge}":
        raise Error("charter_mismatch", "The signed reply failed the behavior check. Review the charter and "
                    "expected answer before requesting another challenge or rolling back.")
    return reply["id"]
