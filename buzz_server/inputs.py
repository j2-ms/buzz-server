"""Private, host-local Pi inputs. No state store, account, identity or service."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile

from . import charter_sources, config, recovery_target as files
from .errors import Error
from .identity import operator_public_key
from .storage import agent_id

LIMIT = 65536
MAX_PACKAGE = 256 * 1024
RECEIPT = "buzz-inputs.json"
CONFIG = "pi.json"
DEFAULTS = {"sender_policy": {"mode": "owner-only", "allowlist": []}, **config.BRIDGE_DEFAULTS}
INVALID = "The private inputs don't match. Check the approved files and SHA-256, then prepare a fresh directory."
PRIVATE = ("Use a private regular file you own with mode 0600. Check the path and size. "
           "Avoid links and directories others can write to.")
DESTINATION = ("Choose a new name in an existing directory you own. Nothing will be overwritten. "
               "After an interruption, use inputs verify DIR to check a complete set.")
TEXT = "Use nonblank UTF-8 instructions with Unix line endings. Keep the assembled prompt within 64 KiB."


def require(condition, message=INVALID):
    if not condition:
        raise Error("inputs_refused", message)


def absolute(path):
    try:
        path = Path(path).expanduser().absolute()
    except (OSError, RuntimeError):
        raise Error("inputs_refused", "Use a path under your own Linux login.") from None
    require(path.name and ".." not in path.parts and path.anchor == "/" and str(path).isprintable()
            and len(os.fsencode(path)) < 4096, "Use a path without '..', control characters or links.")
    return path


@contextmanager
def directory(path, *, destination=False):
    """Walk from / using pinned handles, including for a nonexistent output name."""
    fd = os.open("/", files.DIRECTORY)
    try:
        for name in path.parts[1:]:
            child = os.open(name, files.DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            sticky = info.st_uid == 0 and info.st_mode & stat.S_ISVTX
            require(info.st_uid in {0, os.getuid()} and (not info.st_mode & 0o022 or sticky), PRIVATE)
        if destination:
            require(os.fstat(fd).st_uid == os.getuid(), DESTINATION)
            # A fourth entry would invalidate a prepared set, even if the
            # output was named through another mount of the same directory.
            try:
                os.stat(RECEIPT, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise Error("inputs_refused", "Choose a destination outside the prepared inputs directory. "
                            "Keep its three reviewed files together.")
        yield fd
    finally:
        os.close(fd)


def private(path, limit=LIMIT):
    path = absolute(path)
    try:
        with directory(path.parent) as parent:
            return files.read(parent, path.name, limit)[1]
    except (OSError, files.Rejected):
        raise Error("inputs_refused", PRIVATE) from None


def encode(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                       separators=(",", ":")) + "\n").encode("utf-8")


def checksum(data):
    return sha256(data).hexdigest()


def checked(data, expected):
    actual = checksum(data)
    require(expected is None or expected == actual,
            "The SHA-256 does not match. Stop and confirm the approved bytes with the operator.")
    return actual


def _text(raw):
    try:
        value = raw.decode("utf-8")
    except UnicodeError:
        raise Error("inputs_refused", TEXT) from None
    require(len(raw) <= LIMIT and config.text(value, LIMIT) and value.strip(), TEXT)
    return value


def instructions(args, output):
    additions = [absolute(path) for path in args.add]
    require(len(set(additions)) == len(additions) <= 16, "Use up to 16 distinct private additions.")
    if args.repository:
        repo = absolute(args.repository)
        require(not any(path.is_relative_to(repo) for path in [output, *additions]),
                "Keep private additions and the prepared directory outside the clone.")
        origin = {"kind": "git", "branch": args.branch, "commit": args.commit, "files": len(args.file)}
        charter_sources._revision(origin)
        charter_sources._files(args.file)
        with tempfile.TemporaryDirectory(prefix="buzz-inputs-", dir="/tmp") as temp:
            git = charter_sources._Git(Path(temp), repo, origin)
            parts = [git.file(name) for name in args.file]
            git.check_branch()
    else:
        require(args.prompt and not (args.branch or args.commit or args.file),
                "Choose --prompt FILE or --repository DIR with --branch, --commit and --file.")
        require(absolute(args.prompt) not in additions, "Use each private input only once.")
        origin = {"kind": "local", "files": 1}
        parts = [private(args.prompt)]
    parts.extend(private(path) for path in additions)
    for part in parts:
        _text(part)
    raw = b"\n\n".join(parts)
    checked(raw, args.prompt_sha256)
    return _text(raw), {**origin, "additions": len(additions)}


def senders(mode, path):
    require((path is not None and mode in {"allowlist", "selected"}) or (path is None and mode != "allowlist"),
            "Use --allowlist FILE for allowlist or to add approved peers to selected.")
    keys = []
    if path:
        try:
            keys = [operator_public_key(line) for line in private(path).decode().splitlines()]
        except UnicodeError:
            raise Error("inputs_refused", "Use one public key per line in the allowlist.") from None
    policy = {"mode": mode or "owner-only", "allowlist": keys}
    require(config.valid_sender_policy(policy), "Use 1–128 distinct public keys, one npub or lowercase hex key per line.")
    return policy


def prepare(args, output):
    require(args.relay and args.owner, "Supply the community --relay and the owner's public key with --owner.")
    owner = operator_public_key(args.owner)
    require(owner, "Use the owner's public key, npub or 64 lowercase hex characters. Never use a private key.")
    prompt, origin = instructions(args, output)
    settings = {
        "relay_url": args.relay, "owner": owner,
        "profile": {"name": args.id if args.name is None else args.name,
                    "about": args.about or "", "avatar": args.avatar or ""},
        "sender_policy": senders(args.senders, args.allowlist),
        "session_policy": args.sessions or "channel", "memory_enabled": args.memory != "off",
        "provider": {"kind": "pi-managed"}, "harness": {"kind": "pi", "command": config.ADAPTERS["pi"]}}
    choices = {"name": args.name, "about": args.about, "avatar": args.avatar, "sender_policy": args.senders,
               "session_policy": args.sessions, "memory_enabled": args.memory}
    return validate({"version": 1, "id": args.id, "purpose": args.purpose or "create", "origin": origin,
                     "defaults": sorted(key for key, value in choices.items() if value is None),
                     "config": settings, "prompt": prompt})


def validate(doc):
    """Validate the same closed format on prepare, import, verify and consumption."""
    require(isinstance(doc, dict) and set(doc) == {"version", "id", "purpose", "origin", "defaults", "config", "prompt"})
    require(type(doc["version"]) is int and doc["version"] == 1 and doc["purpose"] in ("create", "adopt"))
    ident = agent_id(doc["id"])
    origin = doc["origin"]
    require(isinstance(origin, dict) and origin.get("kind") in ("git", "local"))
    require(type(origin["files"]) is int and 1 <= origin["files"] <= 16
            and type(origin["additions"]) is int and 0 <= origin["additions"] <= 16)
    if origin["kind"] == "git":
        require(set(origin) == {"kind", "commit", "branch", "files", "additions"})
        charter_sources._revision(origin)
    else:
        require(set(origin) == {"kind", "files", "additions"} and origin["files"] == 1)
    settings = doc["config"]
    require(isinstance(settings, dict) and set(settings) == (config.CONFIG_FIELDS - {"prompt_file"}) | DEFAULTS.keys())
    config.validate({**settings, "prompt_file": "/prompt.txt"})
    require(settings["harness"]["kind"] == "pi")
    require(doc["purpose"] != "adopt" or settings["sender_policy"]["mode"] != "selected",
            "Adoption must preserve the original sender policy. Review a tighter policy after adoption.")
    config.validate_relay_transport(settings["relay_url"])
    profile = settings["profile"]
    require(profile["name"].strip() and profile["name"].isprintable()
            and profile["about"].replace("\n", "").replace("\t", "").isprintable()
            and profile["avatar"].isprintable() and settings["relay_url"].isprintable(),
            "Use printable public profile fields and relay URL. Keep the name on one line.")
    if profile["avatar"]:
        from urllib.parse import urlsplit
        avatar = urlsplit(profile["avatar"])
        require(avatar.username is None and avatar.password is None and "\\" not in profile["avatar"]
                and not any(c.isspace() for c in profile["avatar"]), "Use a credential-free public HTTPS avatar URL.")
    defaults = {**DEFAULTS, "name": ident, "about": "", "avatar": ""}
    require(isinstance(doc["defaults"], list) and doc["defaults"] == sorted(set(doc["defaults"]))
            and all(key in defaults and {**profile, **settings}[key] == defaults[key] for key in doc["defaults"]))
    require(isinstance(doc["prompt"], str))
    _text(doc["prompt"].encode())
    require(len(encode(doc)) <= MAX_PACKAGE)
    return doc


def materialize(doc, output):
    check = checksum(encode(doc))
    name = f"prompt-{check}.txt"
    candidate = {**doc["config"], "prompt_file": str(output / name)}
    config.validate(candidate)
    receipt = {k: v for k, v in doc.items() if k not in {"config", "prompt"}}
    return {CONFIG: (0o600, encode(candidate)), name: (0o600, doc["prompt"].encode()),
            RECEIPT: (0o600, encode({**receipt, "check": check}))}


def publish(doc, output):
    tree = materialize(doc, output)
    try:
        with directory(output.parent, destination=True) as parent:
            # Refuse pre-existing names even when an earlier run wrote the same bytes.
            try:
                os.stat(output.name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise Error("inputs_refused", DESTINATION)
            files.publish(parent, output.name, tree, prefix=".buzz-inputs-")
    except (OSError, files.Rejected):
        raise Error("inputs_refused", DESTINATION) from None


def export(doc, output):
    import ctypes
    try:
        with directory(output.parent, destination=True) as parent:
            # Keep publication relative to the reviewed parent, just like
            # directory publication. A racing new name must survive.
            temp = ".buzz-transfer-" + secrets.token_hex(16)
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(encode(doc))
                    stream.flush()
                    os.fsync(stream.fileno())
                rename = ctypes.CDLL(None).renameat2
                require(rename(parent, os.fsencode(temp), parent, os.fsencode(output.name), 1) == 0, DESTINATION)
            except BaseException:
                try:
                    os.unlink(temp, dir_fd=parent)
                except FileNotFoundError:
                    pass  # Interrupted after the rename committed.
                raise
            os.fsync(parent)
    except OSError:
        raise Error("inputs_refused", DESTINATION) from None


def unpack(path, check):
    raw = private(path, MAX_PACKAGE)
    require(check is not None, "Confirm the export SHA-256 independently and supply --check.")
    checked(raw, check)
    try:
        doc = validate(files.parse(raw))
        require(encode(doc) == raw)
        return doc
    except (KeyError, ValueError, TypeError, RecursionError, files.Rejected):
        raise Error("inputs_refused", INVALID) from None


def verify(path, check=None):
    path = absolute(path)
    try:
        with directory(path.parent) as parent, files.folder(parent, path.name) as fd:
            require(stat.S_IMODE(os.fstat(fd).st_mode) == 0o700, PRIVATE)
            meta = files.parse(files.read(fd, RECEIPT, 4096)[1])
            digest = meta.pop("check")
            require(isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest))
            prompt = files.read(fd, f"prompt-{digest}.txt", LIMIT)[1]
            settings = files.parse(files.read(fd, CONFIG, 131072)[1])
            settings.pop("prompt_file")
            doc = validate({**meta, "config": settings, "prompt": _text(prompt)})
            require(checked(encode(doc), check) == digest)
            files.verify_tree(fd, materialize(doc, path))
            return doc
    except (OSError, KeyError, AttributeError, ValueError, TypeError, RecursionError, files.Rejected):
        raise Error("inputs_refused", INVALID) from None


def prepared(path, *, ident=None, purpose=None, check=None):
    """Recognize a prepared directory without changing ordinary --config semantics."""
    path = Path(path).absolute()
    if check is not None:
        require(path.name == CONFIG, "Use --inputs-check with the pi.json from inputs prepare or import.")
    if path.name != CONFIG:
        return None
    if check is None:
        # Keep the ordinary --config path contract for e.g. ../manual/pi.json.
        # Only an absent receipt permits fallback. verify() pins every parent
        # and file before trusting any contents of a prepared set.
        try:
            (path.parent / RECEIPT).lstat()
        except FileNotFoundError:
            return None
        except OSError:
            raise Error("invalid_config", "Check the private Pi configuration and file permissions.") from None
    doc = verify(path.parent, check)
    require((ident is None or doc["id"] == ident) and (purpose is None or doc["purpose"] == purpose),
            "Those inputs were prepared for another agent or operation. Verify the ID and --for choice.")
    return files.parse(materialize(doc, path.parent)[CONFIG][1]), doc["prompt"]


def manual(path, candidate):
    """A renamed config or lost receipt must not silently skip the approved set."""
    require(not re.fullmatch(r"prompt-[0-9a-f]{64}\.txt", Path(candidate["prompt_file"]).name)
            and not os.path.lexists(Path(path).parent / RECEIPT),
            "Use the original pi.json and its complete prepared directory. Check it with\n"
            "  buzz-server inputs verify DIR")
    return candidate


def load_pi(path, *, ident=None, purpose=None, check=None):
    result = prepared(path, ident=ident, purpose=purpose, check=check)
    if result is not None:
        return result
    try:
        candidate = manual(path, config.validate(files.parse(private(path, 131072))))
        config.validate_relay_transport(candidate["relay_url"])
        prompt = private(candidate["prompt_file"]).decode()
        if candidate["harness"]["kind"] != "pi" or not config.text(prompt, LIMIT, True):
            config.invalid()
        return candidate, prompt
    except (Error, OSError, ValueError, TypeError, RecursionError, files.Rejected):
        raise Error("invalid_config", "Check the private Pi configuration and UTF-8 prompt. "
                    "Use one JSON object without duplicate fields and separate files without links.") from None
