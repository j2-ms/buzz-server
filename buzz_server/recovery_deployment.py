"""Select the recovered Pi worker, prompt and required Iron route before publication."""
import os

from . import config as definitions, iron, iron_route, recovery_data, worker_payload
from .account_deployment import digest, worker_metadata
from .account_supervisor import conflict
from .errors import Error
from .storage import read_json, write_json


def add_route_options(parser):
    group = parser.add_argument_group("Fresh destination access for an Iron-protected agent")
    group.add_argument("--proxy", help="Private Iron CONNECT listener, http://IP:PORT")
    group.add_argument("--destination", help="HTTPS provider hostname for the TLS check")
    group.add_argument("--ca", help="Root-owned public Iron CA certificate under /etc")
    group.add_argument("--egress-restricted", action="store_true", help="Confirm direct egress is blocked on this host")
    group.add_argument("--iron-authorized", action="store_true", help="Confirm fresh proxy authorization for this account")


def route(args, required):
    """Only the protection requirement travels with a backup."""
    fields = (args.proxy, args.destination, args.ca)
    if required is False:
        if any(v is not None for v in fields) or args.egress_restricted or args.iron_authorized:
            raise Error("usage", "This backup has no Iron requirement. Omit the destination Iron options.")
        return None
    if (required is not True or not all(fields) or args.egress_restricted is not True
            or args.iron_authorized is not True):
        raise Error("iron_required", "Authorize this account on the proxy and block direct egress first. "
                    "Supply --proxy, --destination, --ca, --egress-restricted and --iron-authorized.")
    return iron_route.select(*fields)


def check_route(doc, required, state=None):
    if (not iron_route.valid_manifest(doc) or "iron_pending" in doc or ("iron" in doc) is not required):
        raise Error("iron_mismatch", "The selected route does not match the backup's Iron requirement.")
    if required and state is not None and not iron.report(doc, state)["verified"]:
        raise Error("iron_unverified", f"Match a fresh brokered request to this worker with buzz-server iron verify {doc['id']}.")


def _prompt_bytes(prompt):
    try:
        text = prompt.decode("utf-8") if isinstance(prompt, bytes) else prompt
        if definitions.text(text, 65536, True):
            data = text.encode("utf-8")
            if len(data) <= 65536:
                return data
    except UnicodeError:
        pass
    raise Error("invalid_config", "Use the original UTF-8 prompt of at most 64 KiB.")


def check_prompt(lifecycle, prompt, approved):
    """Check selection and compare the root snapshot without reading it into operator state."""
    deployment, supervisor = lifecycle.deployment, lifecycle.supervisor
    deployment.guard(None)
    deployment.validate(supervisor)
    snapshot = deployment.record["active"]["prompt"] if deployment.record else None
    if (snapshot is not None) is not approved:
        raise Error("prompt_mismatch", "The selected prompt source changed. Review the backup and current deployment.")
    if supervisor.prompt_slot != (snapshot["slot"] if snapshot else None):
        conflict()
    if approved:
        with deployment.prompt_source(_prompt_bytes(prompt)) as source:
            lifecycle.commands.authenticate()
            if not lifecycle.commands.prompt_matches(snapshot["slot"], source):
                raise Error("prompt_mismatch", "The approved prompt bytes do not match. Check the original snapshot and sudo authorization.")


def _stage(lifecycle, doc, prompt, approved, structured):
    deployment, supervisor = lifecycle.deployment, lifecycle.supervisor
    commands = lifecycle.commands
    deployment.guard(None)
    # Bind any partial, unpublished root files to this attempt. Never overwrite
    # an orphaned payload on a nominally clean host.
    marker = lifecycle.bindings.root / (doc["id"] + ".recovery-stage")
    metadata = worker_metadata(worker_payload.build())
    intent = {"attempt": doc.get("recovery") or doc["adoption_pending"], "worker": metadata,
              "approved": approved, "iron": doc.get("iron")}
    has_marker = os.path.lexists(marker)
    prior = read_json(marker) if has_marker else None
    applying = {**intent, "step": "applying"}
    applied = {**intent, "step": "configured"}
    if has_marker and prior not in (intent, applying, applied):
        conflict()
    if deployment.record is None:
        if (prior in (applying, applied) or os.path.lexists(deployment.path) or os.path.lexists(supervisor.journal)
                or supervisor.root_file(commands.unit_path, exact=False, missing=True)
                or supervisor.root_file(commands.stage_path, exact=False, missing=True)
                or supervisor.inspect(missing=True)["LoadState"] != "not-found"):
            conflict()
        if prior is None:
            if os.path.lexists(commands.deployment_root):
                conflict()
            write_json(marker, intent)
        commands.progress("Staging the Pi worker before installing its stopped service.")
        worker = deployment.stage_worker({}, None, structured=structured)
        snapshot = None
        if approved:
            with deployment.prompt_source(prompt) as source:
                snapshot = deployment.stage_prompt(source, None, None)
        record = {"version": 1, "active": {"worker": worker, "prompt": snapshot},
                  "previous": {"worker": None, "prompt": None}, "pending": None}
        write_json(deployment.path, record)
        deployment.record = record
    elif prior is None:
        conflict()
    record = deployment.load()
    if (record != deployment.record or record["previous"] != {"worker": None, "prompt": None}
            or record["active"]["worker"] != {"slot": 0, **metadata}
            or record["active"]["prompt"] and record["active"]["prompt"]["slot"] != 0):
        raise Error("recovery_deployment", "The staged selection differs. Resume with the original CLI and inputs.")
    deployment.select()
    check_prompt(lifecycle, prompt, approved)
    return marker, applying, applied, prior


def install(lifecycle, doc, config, prompt, *, approved, structured, approved_prompt=None,
            before_publish=None, grant_sha256=None):
    """Publish only the final unit. The caller holds the operator mutation lock."""
    attempt = doc.get("recovery") or doc.get("adoption_pending")
    if (doc.get("phase") != "creating" or doc.get("id") != lifecycle.binding.id
            or ("recovery" in doc) == ("adoption_pending" in doc)
            or ("adoption_pending" in doc) != (before_publish is not None)
            or grant_sha256 is not None and (before_publish is None or not digest(grant_sha256, 64))
            or not digest(attempt, 32) or not digest(doc.get("identity"), 64)
            or type(doc.get("revision")) is not int or doc["revision"] != 1 or "creation_id" in doc
            or doc.get("desired") != "stopped" or doc.get("harness") != "pi"
            or config["harness"]["kind"] != "pi" or type(approved) is not bool
            or (approved_prompt is not None and not approved)):
        raise Error("recovery_deployment", "Restore requires a reserved, stopped Pi agent and its original identity.")
    check_route(doc, lifecycle.supervisor.iron is not None)
    if lifecycle.supervisor.iron != doc.get("iron"):
        conflict()
    raw = _prompt_bytes(prompt)
    snapshot = _prompt_bytes(approved_prompt) if approved_prompt is not None else raw
    marker, applying, applied, prior = _stage(lifecycle, doc, snapshot, approved, structured)
    supervisor = lifecycle.supervisor
    state = supervisor.inspect(missing=True)
    if state["LoadState"] != "not-found":
        supervisor.require_disabled(state)
    lifecycle.commands.authenticate()
    grant = {"grant_sha256": grant_sha256} if grant_sha256 is not None else {}
    if prior != applied:
        if (state["LoadState"] != "not-found" or os.path.lexists(supervisor.journal)
                or supervisor.root_file(lifecycle.commands.unit_path, missing=True)
                or supervisor.root_file(lifecycle.commands.stage_path, exact=False, missing=True)):
            conflict()
        if prior == applying and recovery_data.inspect(
                lifecycle.commands, "reconcile", attempt, doc["identity"],
                config=config, prompt=raw.decode("utf-8"), revision=1, **grant):
            if "sender_policy" in config:
                doc["sender_policy"] = config["sender_policy"]
            lifecycle.save(doc)
        else:
            write_json(marker, applying)
            lifecycle.apply(doc, config, raw.decode("utf-8"), **grant)
        # After the target acknowledges this revision, publication retries
        # must not replay configuration or private file writes.
        write_json(marker, applied)
    if before_publish is not None:
        before_publish()
    supervisor.install()
    supervisor.require_disabled(supervisor.inspect())
    lifecycle.save({**doc, "phase": "ready"})
    doc["phase"] = "ready"
    marker.unlink()
