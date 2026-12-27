"""Private destination journal for one standalone adoption per reserved ID."""
from hashlib import sha256
from pathlib import Path
import re
import secrets
import time
from uuid import UUID

from . import config, move
from .account_deployment import digest
from .errors import Error
from .identity import operator_public_key
from .recovery_record import code
from .storage import agent_id, private_dir, read_json, write_json


INVALID = "Cannot verify the adoption record. Keep both workers offline and inspect the private operator state."
CHANGED = "The preview no longer matches. Check the source and Pi settings, then run adopt preview again."
FINAL = {"complete", "returned", "abandoned"}
PRE_TRIAL = {"reserving", "importing", "installing"}
STEPS = {
    "reserving": "Preview approved, reserving the destination",
    "importing": "Destination reserved, importing the identity",
    "installing": "Identity staged, installing the stopped service",
    "abandoning": "Abandonment requested, destination exclusion unconfirmed",
    "abandoned": "Staging abandoned before trial, destination service absent",
    "staged": "Pi staged and stopped, autostart off",
    "starting": "Trial requested, startup unconfirmed",
    "trial": "Pi trial ready, autostart off",
    "enabling": "Pi reply verified, checking autostart",
    "complete": "Pi reply verified and autostart enabled",
    "excluding": "Destination withdrawal requested, exclusion unconfirmed",
    "excluded": "Destination service absent, managed restarts blocked",
    "returning": "Destination exclusion checked, awaiting the original worker’s reply",
    "retiring": "Original worker’s reply verified, retiring the destination",
    "returned": "Original worker’s reply verified, destination retired",
}


def require(condition, message=INVALID):
    if not condition:
        raise Error("adoption_refused", message)


def busy(ident):
    return f"Adoption is in progress. Check buzz-server adopt status {ident} before making changes."


def path(store, ident):
    return store.root / "adoption" / (agent_id(ident) + ".json")


def _config(candidate, identity):
    config.validate(candidate)
    config.validate_relay_transport(candidate["relay_url"])
    require(candidate["harness"]["kind"] == "pi" and "sender_policy" in candidate,
            "Use a Pi configuration with an explicit sender_policy, including for owner-only.")
    require(candidate["sender_policy"]["mode"] != "selected",
            "A standalone bridge has no equivalent selected sender policy. Preserve its exact supported policy.")
    require(candidate["owner"] != identity, "Use the original owner's public key, distinct from the agent's.")
    return candidate


def _prompt(candidate):
    try:
        raw = move.private(Path(candidate["prompt_file"]), 65536)
        text = raw.decode("utf-8")
        if config.text(text, 65536, True):
            return text, sha256(raw).hexdigest()
    except (Error, OSError, ValueError):
        pass
    raise Error("invalid_config", "Check the private Pi prompt. Use an unlinked UTF-8 file of at most 64 KiB.")


def prompt(plan):
    text, checksum = _prompt(plan["config"])
    require(checksum == plan["prompt_sha256"], "The Pi prompt changed. Restore the approved file before resuming.")
    return text


def selected(args, binding):
    from .inputs import load_pi
    identity = operator_public_key(args.expect_identity)
    require(identity, "Supply the expected Buzz public key in lowercase hex or npub form.")
    try:
        require(str(UUID(args.channel)) == args.channel and UUID(args.channel).int != 0,
                "Use the lowercase UUID of the test channel.")
    except ValueError:
        raise Error("usage", "Use the lowercase UUID of the test channel.") from None
    candidate, instructions = load_pi(args.config, ident=args.id, purpose="adopt", check=getattr(args, "inputs_check", None))
    _config(candidate, identity)
    return {"id": binding.id, "host": move.destination_id(binding), "account": binding.account,
            "uid": binding.uid, "home": binding.home,
            "identity": identity, "config": candidate,
            "prompt_sha256": sha256(instructions.encode("utf-8")).hexdigest(), "channel": args.channel}


def released(store, ident):
    """The only reusable receipt predates any authorized key import."""
    if move.absent(path(store, ident)):
        return True
    receipt = Receipt.load(store, ident)
    return receipt.step == "abandoned" and not receipt.reserved


def pending(store, ident):
    return not move.absent(path(store, ident)) and Receipt.load(store, ident).reserved


def require_available(bindings, binding, identity):
    """Reject a different ID claiming an adoption's account or key under the store lock."""
    def check(ident, claim, key):
        if (binding.account == claim["account"] or binding.uid == claim["uid"]
                or binding.home == claim["home"] or identity is not None and identity == key):
            raise Error("adoption_active", "This account or Buzz identity is reserved for adoption. "
                        f"Check buzz-server adopt status {ident} before making changes.")

    # Intent precedes the binding. It also survives a lost completion write
    # after the manifest interlock has been cleared. Only operator files are read.
    folder = bindings.store.root / "adoption"
    if not move.absent(folder):
        for entry in private_dir(folder, create=False).iterdir():
            if entry.suffix == ".json" and entry.stem != binding.id:
                receipt = Receipt.load(bindings.store, entry.stem)
                if receipt.reserved:
                    check(entry.stem, receipt.plan, receipt.plan["identity"])

    # A missing receipt cannot release the independent operator-side marker.
    if not bindings.store.create_dirs and move.absent(bindings.root):
        return  # Read-only destination checks may precede the first binding.
    for entry in private_dir(bindings.root, create=False).iterdir():
        if not entry.name.endswith(".agent.json"):
            continue
        ident = agent_id(entry.name.removesuffix(".agent.json"))
        if ident != binding.id:
            doc = read_json(entry)
            if isinstance(doc, dict) and ("adoption_pending" in doc or "adoption_abandoned" in doc):
                check(ident, read_json(bindings.path(ident)), doc["identity"])


def validate(record, ident):
    require(isinstance(record, dict) and set(record) - {"abandonment"} == {
        "version", "attempt", "plan", "approval", "updated_at", "step", "trial", "reply", "return_check", "return_reply"})
    step = record["step"]
    require(type(record["version"]) is int and record["version"] == 1 and digest(record["attempt"], 32)
            and type(record["updated_at"]) is int and record["updated_at"] > 0
            and isinstance(step, str) and step in STEPS)
    plan = record["plan"]
    require(isinstance(plan, dict) and ("grant_sha256" not in plan or digest(plan["grant_sha256"], 64))
            and set(plan) - {"grant_sha256"} == {
                "id", "account", "uid", "home", "host", "identity", "channel", "config", "prompt_sha256", "source_harness"})
    require(plan["id"] == ident and digest(plan["host"], 64) and digest(plan["identity"], 64)
            and digest(plan["prompt_sha256"], 64) and plan["source_harness"] in config.HARNESS_NAMES
            and isinstance(plan["account"], str) and re.fullmatch("[a-z_][a-z0-9_-]{0,31}", plan["account"])
            and type(plan["uid"]) is int and plan["uid"] > 0 and config.absolute(plan["home"])
            and isinstance(plan["channel"], str) and str(UUID(plan["channel"])) == plan["channel"]
            and UUID(plan["channel"]).int != 0 and record["approval"] == code(plan))
    _config(plan["config"], plan["identity"])
    trial, returning = record["trial"], record["return_check"]
    if trial is not None:
        require(isinstance(trial, dict) and set(trial) == {"challenge", "since", "invocation"}
                and digest(trial["invocation"], 32) and trial["invocation"] != "0" * 32)
    if returning is not None:
        require(isinstance(returning, dict) and set(returning) == {"challenge", "since"}
                and (trial is None or returning["challenge"] != trial["challenge"]))
    for check in (trial, returning):
        if check is not None:
            require(digest(check["challenge"], 24) and type(check["since"]) is int and check["since"] > 0)
    require(record["reply"] is None or trial and digest(record["reply"], 64))
    require(record["return_reply"] is None or returning and digest(record["return_reply"], 64)
            and record["return_reply"] != record["reply"])
    require(("abandonment" in record) == (step in {"abandoning", "abandoned"}))
    if "abandonment" in record:
        note = record["abandonment"]
        require(isinstance(note, dict) and set(note) == {"origin", "reserved", "bound", "published", "staged"}
                and note["origin"] in PRE_TRIAL
                and all(type(note[k]) is bool for k in ("reserved", "bound", "published", "staged"))
                and (note["origin"] == "reserving" or note["bound"] and note["reserved"])
                and (note["origin"] == "installing" or not note["published"] and not note["staged"]))
    if step in PRE_TRIAL | {"abandoning", "abandoned", "staged", "starting"}:
        require(trial is None)
    if step in {"trial", "enabling", "complete"}:
        require(trial is not None and (record["reply"] is None) == (step == "trial"))
    require((returning is not None) == (step in {"returning", "retiring", "returned"}))
    require((record["return_reply"] is not None) == (step in {"retiring", "returned"}))


class Receipt:
    def __init__(self, location, record):
        self.path = location
        self.record = record
        self.plan = record["plan"]
        self.attempt = record["attempt"]

    @property
    def step(self):
        return self.record["step"]

    @property
    def reserved(self):
        if self.step == "abandoned":
            return self.record["abandonment"]["reserved"]
        return self.step not in FINAL

    @classmethod
    def new(cls, store, plan):
        location = path(store, plan["id"])
        require(released(store, plan["id"]), busy(plan["id"]))
        if not move.absent(location):
            previous = cls.load(store, plan["id"])
            archive = location.parent / "history" / (previous.attempt + ".json")
            if move.absent(archive):
                write_json(archive, previous.record, create_only=True)
            else:
                require(read_json(archive) == previous.record)
        receipt = cls(location, {"version": 1, "attempt": secrets.token_hex(16), "plan": plan,
                                 "approval": code(plan), "trial": None, "reply": None,
                                 "return_check": None, "return_reply": None})
        receipt.mark("reserving")
        return receipt

    @classmethod
    def load(cls, store, ident):
        location = path(store, ident)
        if move.absent(location):
            raise Error("adoption_missing", f"No local adoption record for {ident}. Start with buzz-server adopt --help.")
        try:
            private_dir(location.parent, create=False)
            record = move.load(move.private(location, 262144).decode("utf-8"))
            validate(record, ident)
        except (Error, ValueError, TypeError, LookupError, OSError, RuntimeError):
            raise Error("adoption_refused", INVALID) from None
        return cls(location, record)

    def mark(self, step, **updates):
        record = {**self.record, **updates, "step": step, "updated_at": int(time.time())}
        validate(record, self.plan["id"])
        write_json(self.path, record)
        self.record = record
