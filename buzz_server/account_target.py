"""Fixed, ephemeral target-UID operations. Not part of the worker archive.

The operator embeds this source in an isolated target-UID Python invocation.
No part of this module runs under root and no system-service control is here.
Only BINDING's private subtree is touched. Errors return static messages through
the operator, never file content or diagnostic strings from the target account.
"""
import hashlib
import json
import os
from pathlib import Path
import pwd
import stat
import struct
import sys


PAYLOAD = None


def require(value):
    if not value:
        raise ValueError("unsafe target layout or request")


def directory(path):
    # Called only after assert_identity, never as the operator or root.
    path = Path(path)
    home = Path(BINDING["home"])
    require(path == home or home in path.parents)
    relative = path.relative_to(home)
    current = home
    for component in ("", *relative.parts):
        if component:
            current = current / component
        try:
            current.mkdir(mode=0o700)
        except FileExistsError:
            pass
        s = current.lstat()
        mask = 0o022 if current in (home / ".local", home / ".local/share") else 0o077
        require(stat.S_ISDIR(s.st_mode) and s.st_uid == os.getuid() and not stat.S_IMODE(s.st_mode) & mask)
    return path


def assert_identity():
    entry = pwd.getpwnam(BINDING["account"])
    require(os.getuid() == os.geteuid() == BINDING["uid"] != 0)
    require(os.getgid() == os.getegid() == BINDING["gid"])
    require((entry.pw_uid, entry.pw_gid, entry.pw_dir) ==
            (BINDING["uid"], BINDING["gid"], BINDING["home"]))
    require(str(Path(BINDING["home"]) / ".local/share/buzz-server-managed" /
                BINDING["service"].removeprefix("buzz-server-account-").removesuffix("-" + BINDING["id"] + ".service") /
                BINDING["id"]) == BINDING["data"])
    directory(BINDING["home"])


def exact(stream, size):
    data = stream.read(size)
    require(len(data) == size)
    return data


def install():
    """Stream an explicit file allowlist, then atomically publish each file.

    Interrupted stages are private fixed files and retried in place. No archive
    extraction, arbitrary paths, links, chmod or chown inputs are accepted.
    """
    root = directory(BINDING["data"])
    state = directory(root / "state")
    tools = directory(state / "tools/bin")
    stream = sys.stdin.buffer
    header_size = struct.unpack("!I", exact(stream, 4))[0]
    require(0 < header_size <= 65536)
    header = json.loads(exact(stream, header_size))
    require(set(header) == {"worker.pyz", "buzz", "buzz-acp", "goose"})
    for name in ("worker.pyz", "buzz", "buzz-acp", "goose"):
        info = header[name]
        require(set(info) == {"size", "sha256"} and type(info["size"]) is int and 0 < info["size"] <= 256 * 1024 * 1024)
        require(isinstance(info["sha256"], str) and len(info["sha256"]) == 64)
        destination = root / name if name == "worker.pyz" else tools / name
        stage = destination.with_name("." + name + ".stage")
        # O_NOFOLLOW and O_NONBLOCK reject target-created link/FIFO stages.
        fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        digest = hashlib.sha256()
        with os.fdopen(fd, "wb") as out:
            s = os.fstat(out.fileno())
            require(stat.S_ISREG(s.st_mode) and s.st_uid == os.getuid() and s.st_nlink == 1)
            os.ftruncate(out.fileno(), 0)
            remaining = info["size"]
            while remaining:
                block = exact(stream, min(remaining, 65536))
                remaining -= len(block)
                digest.update(block)
                out.write(block)
            out.flush()
            os.fsync(out.fileno())
            require(digest.hexdigest() == info["sha256"])
            os.fchmod(out.fileno(), 0o600 if name == "worker.pyz" else 0o700)
        # Never follow a destination; replace replaces the directory entry.
        if destination.exists() or destination.is_symlink():
            s = destination.lstat()
            require(stat.S_ISREG(s.st_mode) and s.st_uid == os.getuid() and s.st_nlink == 1)
        os.replace(stage, destination)
    require(stream.read(1) == b"")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def modules():
    path = str(PAYLOAD / "worker.pyz") if PAYLOAD is not None else BINDING["data"] + "/worker.pyz"
    sys.path.insert(0, path)
    from buzz_server.storage import Store
    return Store(Path(BINDING["data"]) / "state")


def creation_marker(identity):
    # Bind the target-generated public identity to this operator-side create
    # attempt. No key material or recovery credentials are stored here.
    attempt = REQUEST["creation_id"]
    require(isinstance(attempt, str) and len(attempt) == 32)
    return hashlib.sha256((attempt + ":" + identity).encode("ascii")).digest()


def apply():
    from buzz_server.errors import Error
    from buzz_server.storage import atomic, read_private, write_json
    from buzz_server.identity import generate
    from buzz_server.runtime import prepare
    from buzz_server.config import validate, validate_relay_transport
    store = modules()
    ident = BINDING["id"]
    root = store.directory(ident)
    config = REQUEST["config"]
    config["prompt_file"] = str(root / "user-prompt.txt")
    if config["harness"]["kind"] == "goose":
        config["harness"]["command"] = str(store.root / "tools/bin/goose")
    validate(config)
    validate_relay_transport(config["relay_url"])
    with store.lock():
        marker = root / ".creation"
        adopting = "adoption" in REQUEST
        if adopting:
            # Only the no-replace import for this attempt can seed an adoption.
            # A completed apply is reconciled separately, never overwritten.
            receipt = read_private(Path(BINDING["data"]) / ".adoption.json", 256)
            expected = json.dumps({"attempt": REQUEST["adoption"], "version": 1}, separators=(",", ":"))
            require(PAYLOAD is not None and config["harness"]["kind"] == "pi" and receipt == (expected + "\n").encode())
            require(REQUEST["identity"] is not None and not os.path.lexists(root / "definition.json"))
            require(not os.path.lexists(marker) and (root / "identity.key").lstat().st_nlink == 1)
        if (root / "definition.json").exists():
            require(not adopting)
            doc = store.load(ident)
            require(doc["desired"] == "stopped")
            require(doc["config"].get("harness", {}).get("kind", "goose") == config["harness"]["kind"])
            if "owner_auth" in doc:
                require(config["owner"] == doc["config"]["owner"])
            doc["config"] = config
            doc["revision"] = REQUEST["revision"]
        else:
            require(REQUEST["revision"] == 1)
            directory(root)
            from buzz_server.identity import public
            key_path = root / "identity.key"
            if key_path.exists() or key_path.is_symlink():
                key = read_private(key_path, 64).decode("ascii")
                identity = public(key)
            else:
                require(REQUEST.get("identity") is None)
                key, identity = generate()
                # Persist the retry witness before publishing a new key. An
                # interruption between writes leaves no published identity.
                atomic(marker, creation_marker(identity))
                atomic(key_path, key.encode())
            doc = {"version": 1, "id": ident, "identity": identity,
                   "config": config, "desired": "stopped", "revision": 1}
        if REQUEST.get("identity") is not None:
            require(doc["identity"] == REQUEST["identity"])
        else:
            # A staged restore or retained key without a matching fresh-create
            # witness must never be adopted through an ordinary create.
            require(read_private(marker, 32) == creation_marker(doc["identity"]))
        if adopting:
            seed = root / "owner-auth.json"
            if "grant_sha256" in REQUEST:
                from buzz_server.identity import verify_full_grant
                info = seed.lstat()
                require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1)
                raw = read_private(seed, 512)
                tag = json.loads(raw)
                require(hashlib.sha256(raw).hexdigest() == REQUEST["grant_sha256"]
                        == verify_full_grant(tag, doc["identity"], config["owner"]))
                doc["owner_auth"] = tag
            else:
                require(not os.path.lexists(seed))
        prompt = root / "user-prompt.txt"
        if not adopting:
            # Previously deployed workers still use the original atomic API.
            atomic(prompt, REQUEST["prompt"].encode("utf-8"))
        elif os.path.lexists(prompt):
            require(prompt.lstat().st_nlink == 1 and read_private(prompt, 65536) == REQUEST["prompt"].encode("utf-8"))
        else:
            atomic(prompt, REQUEST["prompt"].encode("utf-8"), create_only=True)
        try:
            if PAYLOAD is None:
                prepare(store, doc, snapshot=False)
            else:
                prepare(store, doc, snapshot=False, tools=PAYLOAD)
        except Error as error:
            if config.get("sender_policy", {}).get("mode") == "selected" and error.code == "unsupported_runtime":
                return {"unsupported_selection": True}
            raise
        if adopting:
            write_json(root / "definition.json", doc, create_only=True)
        else:
            store.save(doc)
    return {"identity": doc["identity"], "revision": doc["revision"]}


def senders(store, doc):
    """Patch the stored definition in place. Never export or rewrite prompts."""
    from buzz_server.config import validate
    from buzz_server.errors import Error
    from buzz_server.runtime import prepare

    settings = doc["config"]
    owner = settings["owner"]
    policy = REQUEST["sender_policy"]
    previous = REQUEST["previous"]
    revision = REQUEST["revision"]
    current = settings.get("sender_policy", {"mode": "owner-only", "allowlist": []})
    saved = doc["revision"] == revision
    require("hold" not in doc and settings["harness"]["kind"] == REQUEST["harness"]
            and (REQUEST["owner"] == owner or REQUEST["owner"] is None and policy["mode"] != "selected")
            and all(settings.get(k, default) == REQUEST["options"][k]
                    for k, default in (("session_policy", "channel"), ("memory_enabled", True))))
    require((doc["revision"] == revision - 1 and current == previous)
            or (saved and current == policy and "configuration" in REQUEST))
    # Bind a retry to the same configuration and grant, even if the first
    # acknowledgement was lost after the target committed the new policy.
    other = {k: v for k, v in settings.items() if k != "sender_policy"}
    change = [doc["identity"], revision, previous, policy, other, doc.get("owner_auth")]
    digest = hashlib.sha256(json.dumps(change, sort_keys=True).encode()).hexdigest()
    require(REQUEST.get("configuration", digest) == digest)
    if owner in policy["allowlist"]:
        return {"owner_listed": True}
    if policy["mode"] == "owner-only":
        settings.pop("sender_policy", None)
    else:
        settings["sender_policy"] = policy
    validate(settings)
    if OPERATION == "senders-check":
        # Run the selected worker's own offline checks, including the pinned
        # bridge and sealed rules, before the operator interrupts a service.
        try:
            if PAYLOAD is None:
                prepare(store, doc, snapshot=False)
            else:
                prepare(store, doc, snapshot=False, tools=PAYLOAD)
        except Error as error:
            if policy["mode"] == "selected" and error.code == "unsupported_runtime":
                return {"unsupported_selection": True}
            raise
        return {"owner": owner, "configuration": digest}
    require(doc["desired"] == "stopped" and "configuration" in REQUEST)
    if not saved:
        doc["revision"] = revision
        store.save(doc)
    require(store.load(doc["id"]) == doc)
    return {"applied": True}


def operation():
    assert_identity()
    if OPERATION == "install":
        install()
        return {"installed": True}
    # Validate layout again before importing target-owned Python, which is
    # permitted only at the already established target UID.
    directory(BINDING["data"])
    store = modules()
    if OPERATION == "apply":
        return apply()
    with store.lock():
        if OPERATION == "delete" and not (store.directory(BINDING["id"]) / "definition.json").exists():
            return {"applied": True}
        doc = store.load(BINDING["id"])
        require(doc["identity"] == REQUEST["identity"])
        if OPERATION in {"senders-check", "senders-set"}:
            return senders(store, doc)
        if ((OPERATION == "selection-check" and "revision" in REQUEST) or
                (OPERATION == "desired" and REQUEST["desired"] == "running" and
                 ("sender_policy" in REQUEST or doc["config"].get("sender_policy", {}).get("mode") == "selected"))):
            require(doc["revision"] == REQUEST["revision"] and doc["config"]["owner"] == REQUEST["owner"]
                    and doc["config"].get("sender_policy") == REQUEST["sender_policy"])
        if OPERATION == "selection-check":
            from buzz_server import runtime
            from buzz_server.errors import Error
            try:
                acp = runtime.tool("buzz-acp", store.root) if PAYLOAD is None else runtime.executable(PAYLOAD / "buzz-acp")
                runtime.check_selection(acp, REQUEST)
            except (AttributeError, Error):
                return {"unsupported_selection": True}
            return {"applied": True}
        if OPERATION == "charter-check":
            # Only the unprivileged target can inspect the key and fallback.
            # Report a change detector, never file contents or key material.
            from buzz_server.identity import public
            from buzz_server.storage import read_private
            root = store.directory(BINDING["id"])
            config = doc["config"]
            require(public(read_private(root / "identity.key", 64).decode("ascii")) == doc["identity"])
            require(doc["revision"] == REQUEST["revision"] and config["harness"]["kind"] == REQUEST["harness"]
                    and config.get("sender_policy") == REQUEST["sender_policy"] and "hold" not in doc
                    and ("owner" not in REQUEST or config["owner"] == REQUEST["owner"])
                    and config["prompt_file"] == str(root / "user-prompt.txt"))
            fallback = read_private(root / "user-prompt.txt", 65536).decode("utf-8")
            data = json.dumps([config, doc.get("owner_auth"), fallback], sort_keys=True).encode()
            return {"configuration": hashlib.sha256(data).hexdigest(), "desired": doc["desired"]}
        if OPERATION == "profile-show":
            # Only a reserved profile edit may be one revision ahead when
            # the previous request failed before writing the definition.
            require(type(REQUEST["revision"]) is int and
                    (REQUEST["revision"] == doc["revision"] or
                     REQUEST.get("pending") is True and REQUEST["revision"] == doc["revision"] + 1))
            # Store.load already validates the stored schema. Export only
            # these public fields even if a future worker adds new ones.
            return {"profile": {k: doc["config"]["profile"][k] for k in ("name", "about", "avatar")}}
        if OPERATION == "profile-set":
            from buzz_server.config import validate
            require(doc["desired"] == "stopped" and type(REQUEST["revision"]) is int)
            # A lost acknowledgment may leave this exact edit already saved.
            require(REQUEST["revision"] == doc["revision"] + 1 or
                    (REQUEST["revision"] == doc["revision"] and REQUEST["profile"] == doc["config"]["profile"]))
            doc["config"]["profile"] = REQUEST["profile"]
            validate(doc["config"])
            doc["revision"] = REQUEST["revision"]
            store.save(doc)
            return {"applied": True}
        if OPERATION == "principal":
            return {"owner": doc["config"]["owner"]}
        if OPERATION == "enroll":
            require(doc["desired"] == "stopped" and doc["config"]["owner"] == REQUEST["owner"])
            # An interrupted acknowledgment may already have saved this revision.
            require(type(REQUEST["revision"]) is int and REQUEST["revision"] >= doc["revision"])
            doc["revision"] = REQUEST["revision"]
            if "owner_auth" in REQUEST:
                import time
                from buzz_server.profile import verify_owner_tag
                verify_owner_tag(REQUEST["owner_auth"], doc["identity"], doc["config"]["owner"], int(time.time()))
                doc["owner_auth"] = REQUEST["owner_auth"]
            else:
                doc.pop("owner_auth", None)
            store.save(doc)
        elif OPERATION == "desired":
            require(REQUEST["desired"] in ("running", "stopped"))
            doc["desired"] = REQUEST["desired"]
            store.save(doc)
        elif OPERATION == "status":
            return {"identity": doc["identity"], "revision": doc["revision"],
                    "desired": doc["desired"]}
        elif OPERATION == "inference":
            require(doc["desired"] == "stopped")
            from buzz_server import runtime
            # Older Goose workers remain selected until explicit upgrade.
            setup = runtime.configure_harness if hasattr(runtime, "configure_harness") else runtime.configure_goose
            return setup(store, doc) if PAYLOAD is None else setup(store, doc, tools=PAYLOAD)
        elif OPERATION == "delete":
            (store.directory(BINDING["id"]) / "definition.json").unlink()
        else:
            raise ValueError("unsupported operation")
    return {"applied": True}


def main():
    try:
        result = operation()
        if OPERATION != "inference":
            # Keep even maximum-length Unicode profiles within the bounded pipe.
            print(json.dumps(result, sort_keys=True, ensure_ascii=False))
    except Exception:
        sys.exit(1)
