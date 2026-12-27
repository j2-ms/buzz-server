"""An attended, resumable thread check. Never start, stop or reconfigure a worker."""
from hashlib import sha256
import os
import re
from secrets import token_hex
import time
from types import SimpleNamespace
from uuid import UUID

from . import (account_lifecycle, accounts, adoption, iron, move, observations, profile, recovery,
               recovery_data, recovery_reply, terminal, worker_payload)
from .errors import Error
from .identity import verify_full_grant
from .storage import Store, agent_id, private_dir, read_private, write_json


WINDOW = 15 * 60


# Never open a URL supplied by another account as the operator. Keep the key,
# relay address and unrelated messages under the service UID. The second
# request uses a parent already authenticated by the operator's CLI.
QUERY = '''
binding, agent, revision, owner, since, code, parent, expected_relay = parse(sys.stdin.buffer.read(8193))
home, path = check_account(binding)
root = os.open("/", DIRECTORY)
try:
    with folder(root, home.relative_to("/"), trusted_home=True) as user, folder(user, path) as data:
        with folder(data, Path("state/agents") / binding["id"]) as account:
            doc = parse(read(account, "definition.json", 131072)[1])
            require(doc["identity"] == agent and doc["id"] == binding["id"]
                    and type(doc["revision"]) is int and doc["revision"] == revision
                    and doc["desired"] == "running" and "hold" not in doc)
            key = read(account, "identity.key", 64)[1].decode("ascii")
            require(public(key) == agent)
            if doc["config"]["owner"] != owner:
                print("owner_mismatch")
                sys.exit(0)
            if expected_relay is not None:
                require(hashlib.sha256(doc["config"]["relay_url"].encode()).hexdigest() == expected_relay)
finally:
    os.close(root)

relay = validate(doc["config"])["relay_url"]
validate_relay_transport(relay)
rule = ({"kinds": [9], "authors": [owner], "#p": [agent], "since": since, "limit": 32}
        if parent is None else {"kinds": [9], "authors": [agent], "#e": [parent], "limit": 2})
request = post_request(urlsplit(relay), "/query", [rule], secrets.token_hex(16))
proof = signed_event(key, agent, 27235, "", request[-1], int(time.time()))
try:
    page = parse(post_signed(request, proof, complete=True))
    require(isinstance(page, list))
    if len(page) >= rule["limit"]:
        print("ambiguous")
    else:
        matches = page if parent is not None else [event for event in page if code in event["content"]]
        if len(matches) > 1:
            print("ambiguous")
        elif not matches:
            print("missing")
        else:
            sys.stdout.buffer.write(json_bytes(matches[0]))
except Exception:
    print("unavailable")
'''


def _target_source():
    # The selected archive may predate strict signed queries. Supply this
    # CLI's fixed transport and validation code to the bound UID. Never
    # import agent-controlled code or send it an operator installation path.
    # target_source already embeds the identity and error modules.
    support = "\n".join(worker_payload.source(name) for name in ("config", "profile"))
    support = re.sub(r"^from \.(?:config|errors|identity) import .+$", "", support, flags=re.MULTILINE)
    return recovery_data.target_source() + "\n" + support + QUERY


def _read_event(manager, check, owner, parent=None):
    state = manager.supervisor.inspect()
    if (state["ActiveState"] != "active" or int(state["MainPID"]) <= 1
            or account_lifecycle.invocation(state) != check["invocation"]
            or not 0 <= int(time.time()) - check["since"] < WINDOW):
        raise ValueError()
    request = [manager.binding.document(), check["identity"], check["revision"], owner,
               check["since"], check["code"], parent, check.get("relay_sha256")]
    raw = manager.commands.target(_target_source(), input=profile.json_bytes(request))
    if raw in (b"ambiguous\n", b"missing\n", b"unavailable\n", b"owner_mismatch\n"):
        return raw.decode().strip()
    if not isinstance(raw, bytes) or len(raw) > 65536:
        raise ValueError()
    event = move.load(raw.decode("utf-8"))
    if not isinstance(event, dict) or set(event) != {"id", "pubkey", "created_at", "kind", "tags", "content", "sig"}:
        raise ValueError()
    return event


def verify(manager, check, *, full_owner, progress):
    """Return an outcome and the signed event time, never a message body."""
    agent = check["identity"]
    owner = check["owner"]
    # Both expected keys must come from the operator. A target response
    # can supply signed events, never the identity used to trust a message.
    if not isinstance(owner, str) or owner == agent or not re.fullmatch("[0-9a-f]{64}", owner):
        return "unverified", None
    try:
        manager.deployment.guard(None)
        manager.deployment.validate(manager.supervisor)
        progress("Looking for the owner's @mention in Buzz...")
        mention = _read_event(manager, check, owner)
        if isinstance(mention, str):
            return ("no_mention" if mention == "missing" else mention), None
        channel = recovery_reply.signed_mention(mention, owner, agent, check["since"], int(time.time()))
        if (str(UUID(channel)) != channel or not UUID(channel).int
                or any(tag[0] in {"e", "delegation", "auth"} for tag in mention["tags"])
                or not re.search(r"(?<![\w-])" + re.escape(check["code"]) + r"(?![\w-])", mention["content"])):
            raise ValueError()

        for delay in (0, 5, 10):
            if delay:
                if delay == 5:
                    progress("Found the owner's signed mention.", kind="success")
                progress(f"No reply yet. Checking again in {delay} seconds...")
                time.sleep(delay)
            reply = _read_event(manager, check, owner, mention["id"])
            if reply != "missing":
                break
        if isinstance(reply, str):
            return ("no_reply" if reply == "missing" else reply), None
        recovery_reply.signed_reply(reply, agent, mention, channel, int(time.time()))
        grants = [tag for tag in reply["tags"] if tag[0] in {"delegation", "auth"}]
        if full_owner:
            grant, = grants
            verify_full_grant(grant, agent, owner)
        elif grants:
            raise ValueError()
        if [tag for tag in reply["tags"] if tag[0] == "p"] not in ([], [["p", owner]]):
            raise ValueError()
        if reply["content"].strip() != check["code"]:
            return "different_reply", None
        return "signed_reply", reply["created_at"]
    except (Error, OSError, LookupError, TypeError, ValueError, RuntimeError):
        # An agent, a relay or a partial response can never supply CLI text.
        return "unverified", None


def _path(store, ident):
    # Separate from the lifecycle manifest. Old CLIs must still be able to
    # manage the service, even after a newer CLI has verified a reply.
    return store.root / "reply-checks" / (agent_id(ident) + ".json")


def _read(store, ident):
    path = _path(store, ident)
    if not os.path.lexists(path.parent):
        return {}
    private_dir(path.parent, create=False)
    if not os.path.lexists(path):
        return {}
    try:
        if path.lstat().st_nlink != 1:
            raise ValueError()
        record = move.load(read_private(path, 4096).decode("utf-8"))
        if (not isinstance(record, dict) or set(record) - {"pending", "signed"}
                or any(not isinstance(item, dict) for item in record.values())):
            raise ValueError()
        return record
    except (Error, OSError, ValueError):
        raise Error("unsafe_state", "The private reply check is unreadable. Check the thread in Buzz.") from None


def latest(store, doc):
    """Advisory only. Missing or damaged evidence must never prevent a stop."""
    manual = doc.get("reply_observation")
    try:
        signed = _read(store, doc["id"]).get("signed", {})
        if (signed.get("identity") == doc["identity"]
                and account_lifecycle.valid_reply_observation({k: v for k, v in signed.items() if k != "identity"})
                and signed["observed_at"] <= time.time()
                and (not manual or manual["observed_at"] < signed["observed_at"])):
            return "signed_reply", signed
    except (Error, OSError, ValueError):
        pass
    return "operator_confirmed", manual


def _approved(store, binding, doc):
    """Pin only this revision's setup details. Never select a service from a note."""
    if doc.get("harness") != "pi":
        return {}
    try:
        note = accounts.setup_record(store, binding.id)
    except (Error, OSError, KeyError, RecursionError, TypeError, ValueError):
        raise Error("setup_unreadable", "I couldn't check the saved setup. Verify the thread in Buzz.") from None
    if (not note or note["phase"] == "creating" or note["revision"] != doc["revision"]
            or note["identity"] != doc["identity"] or note["binding"] != binding.document()):
        return {}
    return note


def _running(store, ident):
    """Check the active worker again after every handoff, without changing it."""
    args = SimpleNamespace(id=ident, operation="check")
    adoption.guard(store, args)
    recovery.guard(store, args)
    bindings = accounts.Bindings(store)
    if not os.path.lexists(bindings.path(ident)):
        raise Error("dedicated_required", f"Use check for a dedicated agent. See\n  buzz-server status {ident}")
    binding = bindings.load(ident)
    doc = account_lifecycle.load(bindings, ident)
    if doc["phase"] == "deleted" or "retired" in doc:
        raise Error("not_found", f"{ident} is no longer in service here. Check\n  buzz-server fleet")
    iron.guard(args, doc)
    account_lifecycle.guard_edits(doc, "check")
    if doc["phase"] != "ready" or any(key.endswith("_pending") for key in doc):
        raise Error("account_incomplete", f"Finish the interrupted change first. Run\n  buzz-server fleet {ident}")
    manager = account_lifecycle.Lifecycle(store, binding, interactive=store.create_dirs, doc=doc)
    manager.deployment.guard(None)
    state = manager.supervisor.inspect()
    invocation = account_lifecycle.invocation(state)
    if doc["desired"] == "stopped" and state["ActiveState"] == "inactive":
        stage = accounts.setup_hints(store, binding, doc).get("setup_pending")
        if stage in ("connect", "admit"):
            manager.supervisor.require_disabled(state)
            raise Error("reply_unrecorded", accounts.continuation(ident, stage))
        raise Error("reply_unrecorded", f"{ident} is stopped. No check ran. See\n  buzz-server status {ident}")
    if (doc["desired"] != "running" or state["ActiveState"] != "active"
            or int(state["MainPID"]) <= 1 or not invocation):
        raise Error("reply_unrecorded", f"Check needs a running worker. Run\n  buzz-server status {ident}")
    note = _approved(store, binding, doc)
    worker = {"identity": doc["identity"], "revision": doc["revision"], "invocation": invocation,
              "relay_sha256": sha256(note["relay"].encode()).hexdigest() if note.get("relay") else None}
    return manager, doc, worker, note


def _matches(check, worker, owner):
    return (set(check) == {*worker, "owner", "code", "since"}
            and all(worker[k] == check[k] for k in worker)
            and type(check["revision"]) is int and type(check["since"]) is int
            and 0 <= int(time.time()) - check["since"] < WINDOW
            and (owner is None or owner == check["owner"])
            and (check["owner"] is None or isinstance(check["owner"], str) and check["owner"] != check["identity"]
                 and re.fullmatch("[0-9a-f]{64}", check["owner"]))
            and isinstance(check["code"], str) and re.fullmatch("honey-[0-9a-f]{16}", check["code"]) is not None)


def _prepare(store, ident, owner, *, fresh=False):
    with store.lock():
        _, doc, worker, note = _running(store, ident)
        owner = owner or note.get("owner") or doc.get("enrolled_owner") or doc.get("selected_owner")
        if (owner is not None and (not re.fullmatch("[0-9a-f]{64}", owner) or owner == doc["identity"]
                                   or note.get("owner", owner) != owner or doc.get("enrolled_owner", owner) != owner
                                   or doc.get("selected_owner", owner) != owner)):
            raise Error("owner_mismatch", f"Check the Buzz owner for {ident} before testing.")
        record = _read(store, ident)
        pending = record.get("pending", {})
        if not fresh and _matches(pending, worker, owner):
            return pending, "resumed", note.get("name")
        new = {**worker, "owner": owner, "since": int(time.time()), "code": "honey-" + token_hex(8)}
        write_json(_path(store, ident), {**record, "pending": new})
        return new, "replaced" if pending and not fresh else "new", note.get("name")


def _current(store, ident, check):
    manager, doc, worker, note = _running(store, ident)
    if (_read(store, ident).get("pending") != check or not _matches(check, worker, doc.get("enrolled_owner"))
            or doc.get("selected_owner", check["owner"]) != check["owner"]
            or note.get("owner", check["owner"]) != check["owner"]):
        raise Error("reply_changed", f"The worker or check changed, or the code expired. Run\n  buzz-server check {ident}")
    return manager, doc


def pending(store, ident):
    """Read-only welcome hint. Never prompt, create paths or consult the agent."""
    try:
        check = _read(store, ident).get("pending")
        if not check or type(check.get("since")) is not int or not 0 <= int(time.time()) - check["since"] < WINDOW:
            return False
        _current(Store(store.root, create=False), ident, check)
        return True
    except (Error, OSError, LookupError, RecursionError, TypeError, ValueError):
        return False


def continue_check(ident):
    return (f"Current check unfinished.\n  buzz-server check {ident}\n"
            "Already sent it? Press c without resending.")


def last_check(reply, *, previous=False):
    """The last completed observation can belong to an earlier check or worker."""
    if not reply["observed_at"]:
        return "No reply checked yet."
    method = ("Signed reply verified" if reply["outcome"] == "signed_reply"
              else "You confirmed a reply in Buzz. Signatures unchecked")
    when = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(reply["observed_at"]))
    label = "Previous check" if previous else "Last check"
    age = " (historical)" if reply["stale"] else ""
    return (f"{label} · {method}.\n{when}{age}\n"
            "Only this thread was checked. A result is current for 15 minutes on the same "
            "running worker and configuration. Ordinary conversations don't refresh it.")


def _finish(store, ident, check, outcome, observed_at=None):
    with store.lock():
        manager, doc = _current(store, ident, check)
        stamp = {"invocation": check["invocation"], "revision": check["revision"]}
        if outcome == "signed_reply":
            signed = {**stamp, "identity": check["identity"], "observed_at": observed_at}
            write_json(_path(store, ident), {"signed": signed})
        else:
            doc["reply_observation"] = {**stamp, "observed_at": int(time.time())}
            manager.save(doc)
            write_json(_path(store, ident), {})
    return {"id": ident, "outcome": outcome, "buzz_response_verified": outcome == "signed_reply"}


def _advice(manager, doc, since, outcome):
    ident = doc["id"]
    if outcome == "owner_mismatch":
        return ("The owner's key doesn't match the agent's settings. Check which Buzz account sent the message. "
                "You can still check the thread in Buzz.")
    if outcome == "ambiguous":
        return "More than one match, or too many messages. Check for duplicates before trying a new code."
    if outcome == "unverified":
        return ("I couldn't verify the signed thread. Check the owner, public key and original thread in Buzz. "
                f"For local details, run\n  buzz-server status {ident}")
    signals = observations.parse(manager.status_text(), current=True)
    relay, harness = signals["relay"], signals["harness"]
    if not relay["stale"] and relay["outcome"] in {"disconnected", "connection_failed", "refused"}:
        return "The worker last reported a relay problem. Check community access and admission for this key."
    if outcome == "unavailable":
        return "The relay did not return a complete result. Open the thread in Buzz to check it yourself."
    if outcome == "no_mention":
        return ("I couldn't find the owner's mention. Check the community, channel members and sending account. "
                "Pick the agent from the @ list in a new message.")
    if not harness["stale"] and (harness["observed_at"] or 0) >= since:
        if harness["outcome"] == "authorization_failed":
            if "iron" in doc:
                return "Access was rejected. Check the provider credential at the Iron proxy. Keep direct access off."
            next_step = (f"For a custom endpoint, run\n  buzz-server inference connect {ident}\n"
                         f"For native Pi, run\n  buzz-server inference configure {ident}"
                         if doc.get("harness") == "pi" else f"Then run\n  buzz-server inference configure {ident}")
            return f"Access was rejected. When work is idle, run\n  buzz-server stop {ident}\n{next_step}"
        if harness["outcome"] == "failed":
            return f"The worker reported a model or tool error during this check. Run\n  buzz-server status {ident}"
    if outcome == "different_reply":
        return "The agent signed a reply, but the code didn't match. Open the thread and check for an error notice."
    return None


def request(code):
    return f"Reply with just {code}"


def _ask_owner(agent):
    terminal.say("I need the configured owner's public key to verify who sent the mention.")
    try:
        owner = terminal._public_key(optional=True, approved_owner=True)
    except Error as error:
        if error.code != "private_input":
            raise
        terminal.say("This terminal can't hide your input. Check the thread in Buzz or come back later.", kind="warning")
        return None
    if owner == agent:
        terminal.say("That's the agent's key. Choose c to try again with the owner's public key.", kind="warning")
        return None
    return owner


def _handoff(ident, name, check, stage, verbose, *, repeat=False):
    label = f'"{name}"' if isinstance(name, str) and name and name.isprintable() and len(name) <= 100 else "the agent"
    if stage == "resumed" and not verbose and not repeat:
        terminal.say(f"Continue checking {ident} · {check['code']}", kind="heading")
        terminal.say("If you already sent this code, press c without resending. Type ? for the posting steps.")
        terminal.say("Checking uses sudo to read the mention and reply as the agent.")
        return
    terminal.say(f"Over to Buzz. Let's hear from {ident}.", kind="heading")
    if stage == "resumed" or repeat:
        terminal.say("If you already sent this code, press c without resending.", kind="warning")
    elif stage == "replaced":
        terminal.say("Your old code expired or the worker changed. Use the new code below.", kind="warning")
    terminal.say("Check channel membership", kind="section")
    terminal.say("Community and channel access are separate. In Buzz Desktop, open your test channel.")
    terminal.say(f"Under Channel members, skip this step if {label} is already there with this key. "
                 "Otherwise choose Add people and agents. Match this public key before choosing Add.")
    terminal.say(check["identity"], literal=True)
    terminal.say("Name missing or ambiguous? Can't add members? Ask a channel administrator to add this exact key.")
    terminal.say()
    terminal.say("Send one mention", kind="section")
    terminal.say("The configured Buzz owner sends this test. If that's someone else, ask them to post it. "
                 "Start a new message and pick only this agent with @. Sending may use model credits. Copy this line.")
    # Keep the entire clipboard line intact even on a very narrow terminal.
    terminal.say(request(check["code"]), literal=True)
    terminal.say()
    terminal.say("Check the thread", kind="section")
    terminal.say("Testing after logout? Press Enter to pause. Sign out of SSH, then send the @mention in Buzz. "
                 "Sign back in and run this within 15 minutes of getting the code")
    terminal.say(f"  buzz-server check {ident}")
    terminal.say("Send only once. Open the thread and press c here. "
                 "Checking uses sudo to read the mention and reply as the agent.")
    if verbose:
        expires = time.strftime("%H:%M:%S UTC", time.gmtime(check["since"] + WINDOW))
        terminal.say(f"The code expires at {expires}. You observe logout. I check both signatures, "
                     "channel, thread and code. This check posts and stores no messages.")
        terminal.say("Other ways to add this key\n"
                     "  https://github.com/j2-ms/buzz-server/blob/main/docs/quickstart.md#add-the-agent-once")


def guide(store, ident, *, owner=None, name=None, verbose=False):
    terminal.require_terminal()
    check, stage, saved_name = _prepare(store, ident, owner)
    _handoff(ident, name or saved_name, check, stage, verbose)
    allow_new = stage == "resumed"
    while True:
        choices = "[c]heck, [s]aw it in Buzz" + (", [n]ew code" if allow_new else "")
        action = terminal.ask(choices + ", Enter for later").strip().lower()
        if action in ("l", "later", ""):
            return {"id": ident, "outcome": "later", "buzz_response_verified": False}
        if action in ("?", "help"):
            terminal.say()
            _handoff(ident, name or saved_name, check, stage, verbose, repeat=True)
        elif action in ("n", "new") and allow_new:
            check, stage, saved_name = _prepare(store, ident, owner, fresh=True)
            terminal.say()
            _handoff(ident, name or saved_name, check, stage, verbose)
            allow_new = False
        elif action in ("s", "saw", "seen"):
            if stage == "resumed" and not verbose:
                terminal.say(check["identity"])
            if terminal.confirm(f"Did that exact key reply with only {check['code']} under the owner's new message?"):
                return _finish(store, ident, check, "operator_confirmed")
        elif action in ("c", "check"):
            with store.lock():
                manager, _ = _current(store, ident, check)
            if check["owner"] is None:
                key = _ask_owner(check["identity"])
                if not key:
                    continue
                with store.lock():
                    manager, _ = _current(store, ident, check)
                    check = {**check, "owner": key}
                    write_json(_path(store, ident), {**_read(store, ident), "pending": check})
            try:
                manager.commands.authenticate()
            except Error as error:
                if error.code != "account_command_failed":
                    raise
                terminal.say("No sudo authorization. Check the author and code in Buzz, then choose s or come back later.",
                             kind="warning")
                continue
            with store.lock():
                manager, doc = _current(store, ident, check)
            outcome, when = verify(manager, check, full_owner=bool(doc.get("owner_full")), progress=terminal.progress)
            if outcome == "signed_reply":
                return _finish(store, ident, check, outcome, when)
            with store.lock():
                manager, doc = _current(store, ident, check)
            advice = _advice(manager, doc, check["since"], outcome)
            if advice:
                terminal.say(advice, kind="warning")
            else:
                terminal.say(f"No reply from {ident} yet.", kind="progress")
                terminal.say("\n  Press c to check again without resending.\n"
                             f"  For details, run\n  buzz-server status {ident} --verbose")
            allow_new = True
        else:
            terminal.say("Use the letter in brackets, or press Enter to come back later.", kind="warning")


def render(result, *, setup=False):
    ident = result["id"]
    if result["outcome"] == "later":
        return f"Reply check paused. Codes last 15 minutes.\nPick it up with\n  buzz-server check {ident}"
    first = (f"{ident} answered! Both signatures and the thread match."
             if result["buzz_response_verified"] else
             f"Recorded the reply you saw from {ident}. Signatures unchecked.")
    if setup:
        return (f"{first}\n\nTo try it while signed out, first run\n  buzz-server check {ident}\n"
                "Copy the new line and press Enter. Sign out, then send the @mention in Buzz. "
                "Sign back in and repeat the command within 15 minutes of getting the code.")
    return f"{first}\nSee what's running with\n  buzz-server status {ident}"
