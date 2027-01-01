"""Explicit local removal of a confirmed signing key after ordinary retirement."""
import ast
import json
import os
from pathlib import Path
import re
import shlex
import subprocess

from . import purge_target as files, release, terminal, worker_payload
from .errors import Error
from .purge_checks import UNSAFE, absent, authorized, private_file, require
from .storage import agent_id, private_dir, read_json, write_json


LABELS = {"key": "Local signing key", "prompts": "Private prompt copies",
          "runtime": "Runtime log and generated config", "work": "Agent work files", "sessions": "Local harness sessions"}
KEEP = ("Account, reserved agent ID and removal evidence",
        "Managed sign-in files, shared tools and deployment rollback copies",
        "Unselected files, hidden work and external instructions",
        "Separately saved ownership proofs and transfer records")
UNKNOWN = ("Relay profile, message history, published ownership proofs and external grants",
           "Transfers, archives, backups, other hosts and unmanaged copies",
           "Physical erasure from storage")


def register(commands, parser):
    root = commands.add_parser("purge", help="Permanently remove a retired agent's local signing key",
        description="First retire the intended identity with delete. Preview the exact host, login and full "
                    "public key before removing local files. Read docs/purge.md for the scope and exceptions.")
    actions = root.add_subparsers(dest="purge_operation", parser_class=parser, required=True)
    for name, description in (("preview", "Inspect the retired identity and local selection without changing files"),
                              ("remove", "Irreversibly remove only the reviewed local files")):
        action = actions.add_parser(name, help=description, description=description + ".", allow_abbrev=False)
        action.add_argument("id", type=agent_id)
        action.add_argument("--include-work", action="store_true", help="Also remove eligible per-agent work files")
        action.add_argument("--include-sessions", action="store_true",
                            help="Also remove eligible Goose, Pi, Claude Code and Codex sessions")
        if name == "remove":
            action.add_argument("--confirm-key", metavar="PUBLIC_KEY", required=True, action="append",
                                help="All 64 lowercase hex digits of the public key. Never enter a private key")
            action.add_argument("--review", metavar="CODE", required=True, action="append",
                                help="Code from the matching local preview")


def digest(value, size=64):
    return isinstance(value, str) and re.fullmatch(f"[a-f0-9]{{{size}}}", value)


def target_source():
    """Only the verifier and fixed file helper. No installed worker, shell or target imports."""
    source = worker_payload.source("identity")
    names = {"PREFIX", "SUFFIX", "ORDER", "compressed_public", "public"}
    selected = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef):
            name = node.name
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        else:
            continue
        if name in names:
            selected[name] = ast.get_source_segment(source, node)
    require(selected.keys() == names)
    verifier = "import subprocess\nclass Error(Exception): pass\n" + "\n".join(selected.values())
    helper = worker_payload.source("purge_target")
    require(helper.count("from .identity import public") == 1)
    return helper.replace("from .identity import public", verifier) + "\nmain()\n"


def verified(sample, choices):
    require(isinstance(sample, dict) and set(sample) ==
            {"identity", "anchor", "files", "creation", "adoption", "recovery"}
            and digest(sample["anchor"])
            and (sample["creation"] is None or digest(sample["creation"]))
            and (sample["adoption"] is None or digest(sample["adoption"], 32))
            and (sample["recovery"] is None or digest(sample["recovery"])))
    selected = sample["files"]
    require(isinstance(selected, dict) and selected.keys() == LABELS.keys())
    stamps = set()
    for kind, group in selected.items():
        require(isinstance(group, list) and (kind not in choices or choices[kind] or not group))
        require(all(digest(value) for value in group) and group == sorted(set(group))
                and not stamps.intersection(group))
        stamps.update(group)
    require(len(stamps) <= files.MAX_ENTRIES and len(selected["prompts"]) <= 2 and len(selected["runtime"]) <= 2)
    require(len(selected["key"]) == 1 and digest(sample["identity"])
            or not selected["key"] and sample["identity"] is None)
    return sample


def observe(authority, choices, *, remove=None):
    """An isolated second inspection verifies absence after every removal attempt."""
    if authority.binding:
        request = {"operation": "remove" if remove is not None else "inspect", "expected": remove, **choices}
        raw = authority.manager.commands.target(target_source(), input=files.encode([authority.binding.document(), request]))
        require(isinstance(raw, bytes) and len(raw) <= 65536)
        if remove is not None:
            require(raw == b'{"removed":true}')
            return
        sample = json.loads(raw)
        require(files.encode(sample) == raw)
    else:
        authority.local_files = set()
        sample = files.operate(authority.fd, authority.store.root, authority.ident,
                               choices["work"], choices["sessions"], expected=remove, check=authority.anchored,
                               local_files=authority.local_files)
        if remove is not None:
            return
    # Bind a removal and its independent readback to this inspection's
    # live filesystem. Never journal the device number or mount ID.
    require(isinstance(sample, dict) and digest(sample.get("mount")))
    mount = sample.pop("mount")
    return verified(sample, choices), mount


def location(authority):
    return authority.store.root / "purges" / (authority.ident + ".json")


def save(authority, record, *, new):
    authority.anchored()
    path = location(authority)
    if new and absent(path.parent):
        os.mkdir("purges", 0o700, dir_fd=authority.fd)
        os.fsync(authority.fd)
    if not new:
        private_file(path)
        require(read_json(path) == {**record, "phase": "pending"})
    with files.folder(authority.fd, ("purges",)) as directory:
        write_json(path, record, create_only=new)
        with files.opened(directory, path.name):
            require(read_json(path) == record)


def existing(authority):
    path = location(authority)
    if absent(path.parent):
        return
    private_dir(path.parent, create=False)
    if absent(path):
        return
    with files.folder(authority.fd, ("purges",)) as directory, files.opened(directory, path.name):
        record = read_json(path)
    require(isinstance(record, dict) and type(record.get("version")) is int and record["version"] == 2,
            "I can't verify this removal record version. Preserve it and check with the host administrator.")
    require(set(record) ==
            {"version", "id", "location", "choices", "original", "phase"}
            and record["id"] == authority.ident and record["location"] == authority.location
            and record["phase"] in ("pending", "complete"))
    choices = record["choices"]
    require(isinstance(choices, dict) and set(choices) == {"work", "sessions"}
            and all(type(flag) is bool for flag in choices.values()))
    require(verified(record["original"], choices)["identity"])
    return record


def unchanged(current, original):
    # Retry allows only disappearance of reviewed entries. A new key, even
    # with the same public identity, has a different inode or change time.
    require(all(current[k] == original[k] for k in ("anchor", "adoption", "recovery", "creation"))
            and current["identity"] in (original["identity"], None)
            and all(set(current["files"][k]).issubset(group) for k, group in original["files"].items()),
            "The retired files changed. No new files are authorized for removal. Keep the original evidence.")


def review(record, authority, target_mount):
    # Device and mount IDs can be reused across boots. Each confirmation
    # belongs to the boot and mounts on which the operator reviewed it.
    selection = {k: v for k, v in record.items() if k != "phase"}
    return files.fingerprint([selection, authority.host, authority.boot, files.mount(authority.fd), target_mount])[:24]


def command(args, action):
    """Keep a copied confirmation or retry bound to the same installation."""
    home = Path.home().absolute()
    prefix = release.location()
    argv = [str(prefix / "bin/buzz-server") if prefix else "buzz-server"]
    for flag, path, default, variable in (
        ("--state-dir", args.state_dir, home / ".local/share/buzz-server", "XDG_DATA_HOME"),
        ("--unit-dir", args.unit_dir, home / ".config/systemd/user", "XDG_CONFIG_HOME"),
    ):
        absolute = Path(path).absolute()
        if absolute != default or variable in os.environ:
            argv.extend([flag, str(absolute)])
    if not all(item.isprintable() for item in argv):
        return f"[same launcher and directory options] purge {action} {args.id}"
    return shlex.join([*argv, "purge", action, args.id])


def report(args, authority, record, current, code, step, changed=False):
    original = record["original"]
    choices = record["choices"]
    ident = authority.ident
    identity = original["identity"]
    options = "".join(f" --include-{key}" for key in ("work", "sessions") if choices[key])
    remaining = {k: len(v) for k, v in current["files"].items() if choices.get(k, True)}
    counts = {k: len(original["files"][k]) for k in remaining}
    data = {"id": ident, "identity": identity, "host": authority.host,
            "account": authority.account, "uid": authority.uid, "scope": "system" if authority.binding else "user",
            "step": step, "changed": changed, "worker_detached": True, "review": code,
            "selected": counts, "remaining": remaining, "verified_absent": {k: n - remaining[k] for k, n in counts.items()},
            "retained": [*KEEP, *(LABELS[k] for k, enabled in choices.items() if not enabled)],
            "outside_verification": list(UNKNOWN)}
    if step != "complete":
        data["next"] = f"{command(args, 'remove')} --confirm-key {identity} --review {code}{options}"
    return data


def run(args, authority):
    remove = args.purge_operation == "remove"
    prior = existing(authority)
    choices = {"work": args.include_work, "sessions": args.include_sessions}
    if prior:
        if not remove and not any(choices.values()):
            choices = prior["choices"]
        require(choices == prior["choices"], "This ID already has a removal record. Review the original choices with\n"
                f"  {command(args, 'preview')}")
    if remove and authority.identity:
        require(args.confirm_key == [authority.identity], "The full public key does not match the retired identity.")
    if authority.manager:
        authority.manager.commands.authenticate()
        authority.recheck()
    current, target_mount = observe(authority, choices)
    record = prior or {"version": 2, "id": args.id, "location": authority.location,
                       "phase": "pending", "choices": choices, "original": current}
    original = record["original"]
    require(original["identity"], "No verified signing key or prior local removal record was found.")
    authority.confirm(current, original["identity"])
    unchanged(current, original)
    code = review(record, authority, target_mount)
    if remove:
        require(args.confirm_key == [original["identity"]], "The full public key does not match the retired identity.")
        require(args.review == [code], "The preview no longer matches this host, account or file selection. Run\n"
                f"  {command(args, 'preview')}")
    if record["phase"] == "complete":
        require(not any(current["files"].values()))
        authority.recheck()
        return report(args, authority, record, current, code, "complete")
    if not remove:
        authority.recheck()
        return report(args, authority, record, current, code, "incomplete" if prior else "preview")

    authority.recheck()
    if not prior:
        try:
            save(authority, record, new=True)
        except (Error, files.Refused, OSError):
            raise Error("purge_refused", "I couldn't confirm the private removal record. This attempt removed no "
                        "files. Check the operator's state directory and run\n"
                        f"  {command(args, 'preview')}") from None
    try:
        authority.recheck()
        authority.confirm(current, original["identity"])
        changed = any(current["files"].values())
        if changed:
            observe(authority, choices, remove={**current, "mount": target_mount})
        after, after_mount = observe(authority, choices)
        require(after_mount == target_mount)
        unchanged(after, original)
        require(after["identity"] is None and not any(after["files"].values()))
        authority.recheck()
        save(authority, {**record, "phase": "complete"}, new=False)
    except (Exception, KeyboardInterrupt):
        raise Error("purge_incomplete", "Removal may be partial. Keep the agent offline and preserve the record. "
                    "Check which reviewed files remain and retry the same selection with\n"
                    f"  {command(args, 'preview')}") from None
    return report(args, authority, record, after, code, "complete", changed)


def execute(args):
    agent_id(args.id)
    if args.purge_operation == "remove":
        if len(args.confirm_key) != 1 or not digest(args.confirm_key[0]):
            raise Error("usage", "Confirm exactly one complete 64-digit lowercase hexadecimal public key.")
        if len(args.review) != 1 or not digest(args.review[0], 24):
            raise Error("usage", "Use the one review code from the matching local preview.")
    try:
        with authorized(args) as authority:
            return run(args, authority)
    except BlockingIOError:
        raise Error("state_busy", "Another change is in progress. Wait for it to finish and repeat the preview.") from None
    except (files.Refused, OSError, ValueError, TypeError, LookupError, RecursionError,
            AttributeError, subprocess.SubprocessError):
        raise Error("purge_refused", UNSAFE) from None


def render(data):
    status = {"preview": "Irreversible local removal · preview only",
              "incomplete": "Removal interrupted · review before retrying",
              "complete": "Local removal verified" if data["changed"] else "Local absence verified again"}
    summary = terminal.Report(status[data["step"]], "success" if data["step"] == "complete" else "warning")
    summary.field("Host", data["host"], literal=True)
    summary.field("Account", f"{data['account']} (UID {data['uid']})", literal=True)
    summary.field("Agent", data["id"], literal=True)
    summary.line("Full Buzz public key", "heading")
    summary.line(data["identity"], literal=True)
    summary.line("Managed service absent. Automatic starts are off.")
    summary.section("Selected files")
    for kind, total in data["selected"].items():
        if total or kind in ("work", "sessions"):
            detail = (f"{total} selected" if data["step"] == "preview" else
                      f"{data['verified_absent'][kind]} absent, {data['remaining'][kind]} remaining")
            summary.line(f"  {LABELS[kind]} · {detail}")
    for heading, key in (("Left alone if present", "retained"), ("Outside this local check", "outside_verification")):
        summary.section(heading)
        for line in data[key]:
            summary.line("  " + line)
    summary.line("")
    if "next" in data:
        if data["remaining"].get("work"):
            summary.line("Work files may include your own notes or secrets. Check them privately first.", "warning")
        summary.line("Removing the selected files cannot be undone. Compare the full public key with a trusted record.", "warning")
        summary.line("Only if it matches, confirm this selection with")
        summary.command(data["next"])
    else:
        summary.line("This removes local files only. Revoke any external access separately.")
    return summary
