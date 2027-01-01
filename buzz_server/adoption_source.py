"""Read one current standalone bridge. No target, store, sudo, relay or model access."""
from hashlib import sha256
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import time

from . import account_process, config, dependencies, inputs, recovery_target as files, terminal
from .account_commands import CLEAN_ENV
from .account_deployment import digest
from .errors import Error
from .identity import operator_public_key, verify_full_grant


CHECK = ("Ask the source custodian to check the startup summary for this exact service invocation "
         "and the agent's full public key privately. Keep the key on the original host.")
UNAVAILABLE = "I couldn't verify this worker's current launch. " + CHECK
SUBSCRIPTION = "mentions"
PROC = Path("/proc")
HARNESS = {"goose": "goose", **{Path(path).name: kind for kind, path in config.ADAPTERS.items()}}
FLAGS = {"subscribe", "session-policy", "memory", "no-memory", "respond-to", "respond-to-allowlist",
         "channels", "kinds", "no-mention-filter", "no-ignore-self", "agent-owner", "agent-command",
         "allowed-respond-to", "relay-observer"}
ENVIRONMENT = {("BUZZ_ACP_" + flag.upper().replace("-", "_")).encode(): flag for flag in FLAGS}
ENVIRONMENT.update({b"BUZZ_RELAY_URL": "relay-url", b"BUZZ_AUTH_TAG": "grant"})
SWITCHES = {"memory", "no-memory", "no-mention-filter", "no-ignore-self", "no-typing", "no-presence",
            "no-base-prompt", "relay-observer", "lazy-pool"}
START = "buzz-acp starting: "
OWNER = "agent owner: "
GRANT = "owner resolved from BUZZ_AUTH_TAG: "
NO_OWNER = "no agent owner configured"
OBSERVER = "relay observer enabled"
REJECTED = "BUZZ_AUTH_TAG verification failed: "
MANAGER = ("Id", "LoadState", "ActiveState", "SubState", "MainPID", "ExecMainPID", "InvocationID",
           "ControlGroup", "ExecMainStartTimestampMonotonic", "NeedDaemonReload")
INVALID = ("Check the private source record, including the exact profile, owner grant and sender policy. "
           "Keep the key on the original host.")
REVIEW = ("Use the private review.json from the custodian. Confirm its SHA-256 and the public key "
          "independently. Do not transfer the signing key yet.")


def require(condition, message=UNAVAILABLE):
    if not condition:
        raise Error("adoption_source", message)


def read(argv):
    """Fixed system tools with bounded stdout, suppressed stderr and no inherited bus or pager."""
    try:
        result = account_process.run(argv, env=CLEAN_ENV.copy(), cwd="/", stdin=subprocess.DEVNULL,
                                     umask=0o077, timeout=10)
        require(result.returncode == 0)
        return result.stdout
    except (OSError, subprocess.SubprocessError):
        raise Error("adoption_source", "I couldn't read the current service evidence. " + CHECK) from None


def show(unit, properties):
    output = read(["/usr/bin/systemctl", "--system", "--no-pager", "--no-ask-password", "show",
                   "--all", "--property=" + ",".join(properties), "--", unit])
    fields = {}
    for line in output.decode("utf-8").splitlines():
        key, sep, value = line.partition("=")
        require(sep and key in properties and key not in fields)
        fields[key] = value
    return fields


def current(unit):
    result = show(unit, MANAGER)
    require(result.keys() == set(MANAGER) and result["Id"] == unit and result["LoadState"] == "loaded"
            and result["ActiveState"] == "active" and result["SubState"] == "running"
            and result["NeedDaemonReload"] == "no" and digest(result["InvocationID"], 32)
            and result["InvocationID"] != "0" * 32 and result["MainPID"] == result["ExecMainPID"]
            and re.fullmatch("[1-9][0-9]{0,8}", result["MainPID"]) and int(result["MainPID"]) > 1
            and re.fullmatch("[1-9][0-9]{0,19}", result["ExecMainStartTimestampMonotonic"])
            and result["ControlGroup"].startswith("/") and result["ControlGroup"].endswith("/" + unit),
            "I couldn't confirm a single running bridge with an unchanged unit. " + CHECK)
    return result


def options(argv, environ):
    """Clap selects explicit arguments over the original launch environment.

    Keep only narrowly selected launch options. Neither raw arguments nor
    environment records, including credentials, are part of any report.
    """
    selected = {}
    if environ is not None:
        require(environ.endswith(b"\0") or not environ)
        for entry in environ.split(b"\0"):
            name, sep, raw = entry.partition(b"=")
            if name in ENVIRONMENT:
                key = ENVIRONMENT[name]
                require(sep and key not in selected)
                selected[key] = raw.decode("utf-8")
    items = iter(argv)
    seen = set()
    for item in items:
        flag, sep, value = item.partition("=")
        require(re.fullmatch("--[a-z][a-z0-9-]*", flag))
        key = flag[2:]
        if not sep:
            value = "true" if key in SWITCHES else next(items, None)
            require(value is not None and not value.startswith("--"))
        if key in FLAGS or key == "relay-url":
            require(key not in seen, "Ambiguous launch arguments. " + CHECK)
            seen.add(key)
            selected[key] = value
    return selected


def process(state, *, identify=None):
    """Pin the proc directory and check the current executable. Never execute an inspected path."""
    directory = os.open(PROC / state["MainPID"], files.DIRECTORY)
    try:
        def proc(name):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                data = stream.read(65537)
                require(len(data) <= 65536)
                return data

        require(proc("cgroup") == ("0::" + state["ControlGroup"] + "\n").encode())
        executable = os.readlink("exe", dir_fd=directory)
        require(executable.isprintable() and executable.startswith("/") and executable.endswith("/buzz-acp"))
        binary = dependencies.PACKAGES[0]
        version = "Only the pinned buzz-acp 0.5.30 executable is supported for this check. " + CHECK
        require(binary["version"] == "desktop-v0.5.30", version)
        size = binary["members"]["usr/bin/buzz-acp"][1]
        with os.fdopen(os.open("exe", os.O_RDONLY | os.O_NONBLOCK, dir_fd=directory), "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_size == size, version)
            hash_ = sha256()
            for _ in range(size // 65536 + 2):
                block = stream.read(65536)
                if not block:
                    break
                hash_.update(block)
            require(hash_.hexdigest() == binary["member_sha256"]["buzz-acp"], version)
        if identify is not None:
            # Verify the public identity while this exact process is pinned,
            # before touching arguments or environment that can carry secrets.
            identify(executable)
        raw = proc("cmdline")
        require(raw.endswith(b"\0"))
        argv = raw[:-1].decode("utf-8").split("\0")
        require(argv and Path(argv[0]).name == "buzz-acp" and len(argv) <= 256)
        try:
            environment = proc("environ")
        except PermissionError:
            environment = None
        return executable, options(argv[1:], environment), environment is not None
    finally:
        os.close(directory)


def declarations(unit):
    """Unit Environment= is advisory. Never infer runtime values from these assignments."""
    try:
        values = show(unit, ("Environment", "UnsetEnvironment"))
        fields = {}
        for item in shlex.split(values.get("Environment", "")):
            name, _, value = item.partition("=")
            if name in ("BUZZ_ACP_MEMORY", "BUZZ_ACP_NO_MEMORY", "BUZZ_ACP_RELAY_OBSERVER"):
                fields[name] = value if value in {"true", "false"} else "unknown"
            elif name in ("BUZZ_ACP_SUBSCRIBE", "BUZZ_ACP_SESSION_POLICY", "BUZZ_ACP_RESPOND_TO"):
                allowed = {"mentions", "all", "config", "thread", "channel", "owner-only", "allowlist", "anyone", "nobody"}
                fields[name] = value if value in allowed else "unknown"
        unset = sorted({entry.split("=", 1)[0] for entry in shlex.split(values.get("UnsetEnvironment", ""))} & fields.keys())
        return {"state": "observed", "environment": fields, "unset": unset}
    except (ValueError, Error):
        return {"state": "unknown"}


def boot_id():
    return (PROC / "sys/kernel/random/boot_id").read_text("ascii").strip().replace("-", "")


def startup(state, executable):
    """Read only startup markers for this boot, system unit, invocation and main PID."""
    match = {"_SYSTEMD_UNIT": state["Id"], "_SYSTEMD_INVOCATION_ID": state["InvocationID"],
             "_PID": state["MainPID"], "_EXE": executable}
    boot = boot_id()
    require(digest(boot, 32))
    raw = read(["/usr/bin/journalctl", "--system", "--no-pager", "--quiet", "--boot=0", "--all",
                "--output=json", "--output-fields=MESSAGE,_BOOT_ID," + ",".join(match), "--lines=8",
                "--grep=" + "|".join((START, OWNER, GRANT, NO_OWNER, OBSERVER, REJECTED)),
                *[name + "=" + value for name, value in match.items()]])
    seen = {}
    resolutions = 0
    for line in raw.splitlines():
        row = files.parse(line)
        require(isinstance(row, dict) and row.get("_BOOT_ID") == boot
                and all(row.get(key) == value for key, value in match.items())
                and isinstance(row.get("__MONOTONIC_TIMESTAMP"), str)
                and re.fullmatch("[0-9]{1,20}", row["__MONOTONIC_TIMESTAMP"])
                and int(state["ExecMainStartTimestampMonotonic"]) <= int(row["__MONOTONIC_TIMESTAMP"])
                <= time.monotonic_ns() // 1000 and isinstance(row.get("MESSAGE"), str),
                "Stale or ambiguous startup evidence. " + CHECK)
        clean = re.sub(r"\x1b\[[0-9;]{0,32}m", "", row["MESSAGE"])
        trace = re.fullmatch(r"(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z +)?(?:INFO|WARN) +buzz_acp: (.+)", clean)
        require(trace and clean.isprintable(), "Unrecognized startup log format. " + CHECK)
        body = trace[1]
        if body.startswith(REJECTED):
            raise Error("adoption_source", "The bridge rejected grant metadata at launch. "
                        "Check the original signed tag privately. Do not remove the grant.")
        marker = next((prefix for prefix in (START, OWNER, GRANT, NO_OWNER, OBSERVER) if body.startswith(prefix)), None)
        # In 0.5.30 both the bridge and its runtime resolve the grant at
        # startup. Bound repeats so the journal line cap cannot hide a conflict.
        if marker == GRANT:
            resolutions += 1
        require(marker and (marker not in seen or marker == GRANT and body == GRANT + seen[GRANT])
                and resolutions <= 2 and (marker not in (NO_OWNER, OBSERVER) or body == marker),
                "Conflicting startup records. " + CHECK)
        seen[marker] = body[len(marker):]
    require(START in seen and not (OWNER in seen and NO_OWNER in seen),
            "No unique startup summary for the current invocation. " + CHECK)
    require(OWNER not in seen or digest(seen[OWNER], 64))
    require(GRANT not in seen or seen[GRANT] == seen.get(OWNER))
    return seen


def summary(text):
    """Parse only the pinned 0.5.30 Config::summary fields. Free-form arguments are opaque."""
    require(all(text.count(" " + key + "=") == 1 for key in
                ("pubkey", "agent_cmd", "mcp_cmd", "idle_timeout", "subscribe", "session_policy",
                 "ignore_self", "memory", "model", "permission_mode", "respond_to")),
            "Incomplete or ambiguous startup summary. " + CHECK)
    match = re.fullmatch(
        r"relay=(\S+) pubkey=([0-9a-f]{64}) agent_cmd=(\S+) .* mcp_cmd=.* "
        r"idle_timeout=\d+s max_turn=\d+s agents=\d+ heartbeat=\d+s subscribe=(Mentions|All|Config) "
        r"dedup=(?:Drop|Queue) session_policy=(thread|channel) meh=\w+ ignore_self=(true|false) "
        r"context_limit=\d+ max_turns_per_session=\d+ presence=(?:true|false) typing=(?:true|false) "
        r"memory=(true|false) model=.* permission_mode=\w+ "
        r"respond_to=(owner-only|allowlist|anyone|nobody)(?:\((\d{1,5})\))?(?: allowed_respond_to=\[([a-z,-]+)\])?", text)
    require(match and (match[8] == "allowlist") == (match[9] is not None),
            "Cannot identify the effective startup settings. " + CHECK)
    return {"relay_url": match[1], "identity": match[2], "command": match[3],
            "subscription": match[4].lower(), "session_policy": match[5], "ignore_self": match[6] == "true",
            "memory_enabled": match[7] == "true", "senders": match[8], "count": int(match[9] or 0),
            "restricted_modes": match[10] is not None}


def grant_metadata(value, owner, reported, complete):
    """Shape and matching owner are evidence only. Verification needs the custodian's original tag."""
    if not complete:
        return "unknown", None
    if not value:
        return ("unknown" if reported else "absent"), None
    try:
        tag = files.parse(value.encode())
        if (reported and isinstance(tag, list) and len(tag) == 4 and tag[:3] == ["auth", owner, ""]
                and digest(tag[3], 128)):
            return "full", fingerprint(tag)
    except (files.Rejected, ValueError, TypeError, RecursionError):
        pass
    return "unsupported", None


def launch_settings(state, records, observed, opts, complete):
    identity = observed["identity"]
    owner = records.get(OWNER)
    require(owner != identity, "Owner and agent keys must be different. " + CHECK)
    mode, count = observed["senders"], observed["count"]
    # Use pinned defaults only to detect a contradiction in a complete
    # launch. Never substitute them for missing startup evidence.
    for key, result, default in (("respond-to", mode, "owner-only"),
                                 ("session-policy", observed["session_policy"], "channel"),
                                 ("subscribe", observed["subscription"], "mentions"),
                                 ("relay-url", observed["relay_url"], "ws://localhost:3000"),
                                 ("agent-command", observed["command"], "goose")):
        if complete or key in opts:
            require(opts.get(key, default) == result, "Launch options disagree with the startup summary. " + CHECK)
    if "agent-owner" in opts and owner:
        require(owner == opts["agent-owner"].strip().lower(), "The owner declaration and startup owner differ. " + CHECK)
    elif complete and owner and GRANT not in records:
        raise Error("adoption_source", "The startup owner has no matching launch option or grant. " + CHECK)
    if complete or "no-memory" in opts or "memory" in opts:
        yes, no = opts.get("memory", "true"), opts.get("no-memory", "false")
        require(yes in ("true", "false") and no in ("true", "false")
                and observed["memory_enabled"] == (yes == "true" and no == "false"),
                "The launch and startup evidence disagree on automatic memory. " + CHECK)
    harness = HARNESS.get(Path(observed["command"]).name)
    policy = {"mode": mode, "allowlist": []}
    if mode == "allowlist" and "respond-to-allowlist" in opts:
        policy["allowlist"] = [x.strip().lower() for x in opts["respond-to-allowlist"].split(",")]
        require(len(set(policy["allowlist"])) == count,
                "The number of eligible senders differs from the bridge's report. Check the current allowlist privately.")
    filters = [name for name in ("kinds", "channels") if name in opts]
    if opts.get("no-mention-filter", "false") != "false":
        filters.append("no-mention-filter")
    if not observed["ignore_self"] or opts.get("no-ignore-self", "false") != "false":
        filters.append("no-ignore-self")
    # The pinned bridge subscribes separately to encrypted observer controls.
    # Its ordinary startup summary can still say "Mentions" in this mode.
    if OBSERVER in records or opts.get("relay-observer", "false") != "false":
        filters.append("relay-observer")
    subscription = observed["subscription"]
    grant, tag_sha256 = grant_metadata(opts.get("grant"), owner, GRANT in records, complete)
    statuses = {
        "subscription": ("unsupported" if filters or subscription != SUBSCRIPTION else
                         "observed" if complete else "unknown"),
        "sender_policy": "observed" if mode != "nobody" else "unsupported",
        "session_policy": "observed", "memory_enabled": "observed",
        "harness": "inferred" if harness else "unsupported",
        "owner": "observed" if owner else "unknown",
        "grant": "observed" if grant in {"full", "absent"} else grant,
        "relay": "observed",
    }
    if mode == "allowlist":
        statuses["sender_keys"] = ("unknown" if not policy["allowlist"] else
                                   "inferred" if config.valid_sender_policy(policy) else "unsupported")
    if observed["restricted_modes"] or "allowed-respond-to" in opts:
        # The source can forbid later changes to a less restrictive mode.
        # This deployment policy cannot be expressed by a Pi sender list.
        statuses["allowed_respond_to"] = "unsupported"
        filters.append("allowed-respond-to")
    try:
        require(config.url(observed["relay_url"], ("ws", "wss")))
        config.validate_relay_transport(observed["relay_url"])
    except Error:
        statuses["relay"] = "unsupported"
    return {"identity": identity, "owner": owner, "harness": harness, "relay_url": observed["relay_url"],
            "sender_policy": policy, "sender_count": count, "subscription": subscription,
            "session_policy": observed["session_policy"], "memory_enabled": observed["memory_enabled"],
            "grant": grant, "grant_sha256": tag_sha256, "evidence": statuses, "extra_rules": filters,
            "invocation": state["InvocationID"]}


def fingerprint(value):
    return sha256(inputs.encode(value)).hexdigest()


def private_json(path):
    try:
        return files.parse(inputs.private(path, 131072))
    except (files.Rejected, ValueError, OSError, RecursionError):
        raise Error("adoption_source", INVALID) from None


def prepare_record(args, launch):
    """Only the original custodian's values go in the actual source record."""
    if args.source:
        require(not args.profile and not args.grant and not args.no_grant,
                "Use --source alone to check the existing source.json.")
        source = private_json(args.source)
        require(isinstance(source, dict) and {"profile", "owner_auth"} <= source.keys(), INVALID)
        profile, tag = source["profile"], source["owner_auth"]
    else:
        require(args.profile and (args.grant or args.no_grant),
                "Supply --profile FILE and either --grant FILE or --no-grant after checking the original. "
                "Use --source FILE to check an existing record instead.")
        profile = private_json(args.profile)
        tag = private_json(args.grant) if args.grant else None
        require(not args.grant or tag is not None, INVALID)
    config.validate_profile(profile)
    expected = {"version": 1, "bridge": "buzz-acp", "profile": profile, "owner_auth": tag,
                **{k: launch[k] for k in ("identity", "harness", "relay_url", "owner", "sender_policy")}}
    if args.source:
        require(inputs.encode(source) == inputs.encode(expected), INVALID)
    require(launch["grant"] == ("absent" if tag is None else "full")
            and (tag is None or fingerprint(tag) == launch["grant_sha256"]),
            "The supplied grant choice or bytes differ from launch metadata. "
            "Recheck the original tag privately. Never strip it to proceed.")
    if tag is not None:
        try:
            verify_full_grant(tag, expected["identity"], expected["owner"])
        except Error:
            raise Error("adoption_source", "This file does not establish the expected full owner grant. "
                        "Check the original signature privately. Never change or drop it to pass inspection.") from None
    return expected


def review(ident, source, launch):
    """The destination operator never receives the source grant, sender list or private agent credentials."""
    return {"version": 1, "kind": "buzz-acp-review", "id": ident, "identity": source["identity"],
            "source_harness": source["harness"], "full_grant": source["owner_auth"] is not None,
            "settings": {key: fingerprint(source[key]) for key in ("relay_url", "owner", "profile", "sender_policy")},
            "sender_policy": config.sender_summary(source), **config.bridge_options(launch),
            "subscription": launch["subscription"], "invocation": launch["invocation"]}


def publish(folder, source, summary):
    output = inputs.absolute(folder)
    try:
        with inputs.directory(output.parent, destination=True) as parent:
            try:
                os.stat(output.name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise Error("adoption_source", "Use a new directory. Existing source files are never replaced.")
            files.publish(parent, output.name, {"source.json": (0o600, inputs.encode(source)),
                                               "review.json": (0o600, inputs.encode(summary))},
                          prefix=".buzz-adopt-")
    except (files.Rejected, OSError):
        raise Error("adoption_source", "Could not write the private source files. Check the destination "
                    "and free space. Keep any partial copies private.") from None


def compare(args, identity):
    raw = inputs.private(args.source, 16384)
    require(digest(args.check, 64) and sha256(raw).hexdigest() == args.check, REVIEW)
    try:
        note = files.parse(raw)
        require(isinstance(note, dict) and inputs.encode(note) == raw and set(note) == {
            "version", "kind", "id", "identity", "source_harness", "full_grant", "settings",
            "sender_policy", "subscription", "session_policy", "memory_enabled", "invocation"}
            and type(note["version"]) is int and note["version"] == 1 and note["kind"] == "buzz-acp-review"
            and note["id"] == args.id and note["identity"] == identity
            and note["source_harness"] in config.HARNESS_NAMES and type(note["full_grant"]) is bool
            and digest(note["invocation"], 32) and note["invocation"] != "0" * 32
            and config.valid_bridge_options(note) and note["subscription"] == SUBSCRIPTION
            and isinstance(note["settings"], dict)
            and set(note["settings"]) == {"relay_url", "owner", "profile", "sender_policy"}
            and all(digest(x, 64) for x in note["settings"].values()), REVIEW)
    except (files.Rejected, ValueError, TypeError, RecursionError):
        raise Error("adoption_source", REVIEW) from None
    candidate, _ = inputs.load_pi(args.config, ident=args.id, purpose="adopt", check=getattr(args, "inputs_check", None))
    require("sender_policy" in candidate and candidate["sender_policy"]["mode"] != "selected"
            and identity != candidate["owner"], INVALID)
    differences = [key for key, check in note["settings"].items() if fingerprint(candidate[key]) != check]
    policy = config.sender_summary(candidate)
    if inputs.encode(note["sender_policy"]) != inputs.encode(policy) and "sender_policy" not in differences:
        differences.append("sender_policy")
    differences += [key for key, value in config.bridge_options(candidate).items() if value != note[key]]
    if differences:
        raise Error("adoption_mismatch", "Settings differ for " + ", ".join(sorted(differences)) +
                    ". Stop before transfer. Review the effective launch and independent Pi choices with the custodian.")
    return {"step": "compare", "id": args.id, "identity": identity, "matched": True,
            "source_harness": note["source_harness"], "sender_policy": policy, "full_grant": note["full_grant"],
            "subscription": note["subscription"], **config.bridge_options(note),
            "key_checked": False, "signature_verified": False,
            "next": "Have the custodian confirm this is still the same launch. Follow docs/adopt.md to arrange "
                    "private transfer directly to the dedicated account. Then run\n  buzz-server adopt preview --help"}


def inspect(args, identity):
    unit = args.unit
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@:+-]{0,189}\.service", unit)
            and ".." not in unit and not unit.endswith("@.service") and not unit.startswith("buzz-server-account-"),
            "Use the exact name of one standalone system service, for example assistant.service.")
    state = current(unit)
    records, observed = {}, {}

    def identify(executable):
        records.update(startup(state, executable))
        observed.update(summary(records[START]))
        require(observed["identity"] == identity, "This service reported a different Buzz identity. " + CHECK)

    executable, opts, complete = process(state, identify=identify)
    launch = launch_settings(state, records, observed, opts, complete)
    evidence = launch["evidence"]
    blocked = [key for key, level in evidence.items() if level in {"unknown", "unsupported"}]
    data = {"step": "inspect", "id": args.id, "identity": identity, "source_harness": launch["harness"],
            "subscription": launch["subscription"], "sender_policy": {"mode": launch["sender_policy"]["mode"],
            "allowlist_count": launch["sender_count"]}, **config.bridge_options(launch),
            "grant_metadata": launch["grant"], "signature_verified": False, "evidence": evidence,
            "declarations": declarations(unit), "blocked": blocked, "extra_rules": launch["extra_rules"],
            "prepared": False, "source_checked": False}
    source = None
    if blocked:
        limitation = "" if complete else "I couldn't read this process's launch environment. "
        data["next"] = (limitation + "Stop before transfer. Check " + ", ".join(blocked) +
                        " privately with the custodian against the current launch. "
                        "Unsupported settings cannot be preserved by this adoption.")
    else:
        data["next"] = ("Check the published profile and the original grant privately. "
                        "To prepare or check the source record, see\n  buzz-server adopt inspect --help")
    if args.prepare or args.source or args.profile or args.grant or args.no_grant:
        require(not blocked, data["next"])
        source = prepare_record(args, launch)
        note = review(args.id, source, launch)
        data.update(source_checked=True, signature_verified=source["owner_auth"] is not None,
                    check=fingerprint(note))
        data["next"] = ("The source record agrees with this launch. Confirm the published profile separately. "
                        "Before transfer, compare the private review with independent Pi settings.")
    # Refuse a PID reuse, restart, updated definition or changed process while
    # the custodian's private files or the journal were being checked.
    require((source is None or startup(state, executable) == records)
            and current(unit) == state and process(state) == (executable, opts, complete),
            "The running service changed during inspection. " + CHECK)
    if args.prepare:
        publish(args.prepare, source, note)
        data.update(prepared=True,
                    next="Keep source.json private with the key custodian. Give only review.json to the destination "
                         "operator and confirm its SHA-256 separately. On the destination, run\n"
                         f"  buzz-server adopt compare {args.id} --source review.json --check {data['check']} "
                         f"--expect-identity {identity} --config pi.json")
    return data


def render(data):
    checked = data["step"] == "compare"
    title = ("Independent Pi settings match the source review." if checked else
             "Current source launch · transfer blocked" if data["blocked"] else "Current source launch")
    policy = data["sender_policy"]
    mode = policy["mode"]
    tone = "success" if checked else "warning" if data["blocked"] else "heading"
    report = terminal.Report(f"{data['id']} · {title}", tone)
    report.field("Buzz identity", data["identity"], literal=True)
    report.field("Source", config.HARNESS_NAMES.get(data["source_harness"], "unsupported"))
    report.field("Subscription", data["subscription"])
    report.field("Senders", terminal.sender_access(policy) if mode in config.SENDER_MODES else mode)
    report.field("Sessions", data["session_policy"])
    report.field("Auto memory", "on" if data["memory_enabled"] else "off")
    if checked:
        report.field("Owner grant", "full" if data["full_grant"] else "none")
        report.line("The key and any grant signature still need destination preview.")
    else:
        evidence = data["evidence"]
        report.section("Launch evidence")
        if data["extra_rules"]:
            report.field("Extra rules", ", ".join(data["extra_rules"]))
        for level in ("observed", "inferred", "unknown", "unsupported"):
            fields = [k.replace("_", " ") for k, value in evidence.items() if value == level]
            if fields:
                report.field(level.capitalize(), ", ".join(fields))
        declarations_ = data["declarations"]
        if declarations_["state"] == "unknown":
            report.line("Unit declarations unavailable. Effective values above come from this launch.", "warning")
        elif declarations_["environment"]:
            report.section("Unit declarations only")
            for name, value in sorted(declarations_["environment"].items()):
                report.line(f"  {name}={value}", literal=True)
                if name in declarations_["unset"]:
                    report.line("    Also listed in UnsetEnvironment")
        report.section("Ownership and transfer")
        if data["signature_verified"]:
            report.line("Verified the supplied full grant against this agent and owner.", "ready")
        else:
            report.line(f"Grant metadata · {data['grant_metadata']}. No signature checked.")
        if data["prepared"]:
            report.line("Saved source.json and review.json privately.")
        if data["source_checked"]:
            report.field("Review SHA-256", data["check"], literal=True)
    report.section("Next")
    report.line(data["next"])
    return report


def execute(args):
    identity = operator_public_key(args.expect_identity)
    require(identity, "Supply the agent's full public key in lowercase hex or npub form.")
    try:
        if args.action == "compare":
            return compare(args, identity)
        return inspect(args, identity)
    except KeyboardInterrupt:
        if args.action == "inspect" and args.prepare:
            raise Error("interrupted", "Source preparation interrupted. Keep any partial files private. "
                        "If the new directory exists, recheck its source.json with adopt inspect --source "
                        "and confirm the review SHA-256 before transfer. Otherwise retry with a new directory.") from None
        raise Error("interrupted", "Check interrupted. Repeat this check before transferring the key.") from None
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RecursionError, files.Rejected):
        raise Error("adoption_source", REVIEW if args.action == "compare" else UNAVAILABLE) from None
