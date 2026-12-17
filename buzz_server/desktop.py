"""Fixed SSH command for a restricted key. Only dedicated agent grants apply."""
import json
import os
import re
import sys
from types import SimpleNamespace

from . import __version__, account_lifecycle, config
from .accounts import Bindings, account
from .errors import Error
from .storage import Store, agent_id


def denied():
    raise Error("desktop_denied", "Check the restricted SSH key and its operator grants.")


def invalid():
    raise Error("desktop_request", "Invalid Desktop request. Check the plugin and CLI versions.")


def check_prompt(prompt):
    try:
        if not config.text(prompt, 65536) or len(prompt.encode()) > 65536:
            invalid()
    except UnicodeError:
        invalid()


def parse(raw):
    if len(raw) > 131072:
        invalid()
    try:
        request = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        invalid()
    if not isinstance(request, dict) or type(request.get("protocol")) is not int or request["protocol"] != 1:
        invalid()
    op = request.get("action")
    if not isinstance(op, str) or op not in {
            "probe", "list", "create", "configure", "start", "stop", "delete",
            "profile-show", "profile-set", "prompt-activate", "prompt-rollback", "prompt-clear",
            "owner-request", "owner-enroll", "owner-clear", "worker-upgrade", "worker-rollback"}:
        invalid()
    fields = {"protocol", "action"}
    if op not in {"probe", "list"}:
        fields.add("id")
        if op != "create":
            fields.update(("identity", "revision"))
            if type(request.get("revision")) is not int:
                invalid()
    if op in {"create", "configure"}:
        fields.add("definition")
    if op == "profile-set":
        fields.add("profile")
        config.validate_profile(request.get("profile"))
    if op.startswith("prompt-"):
        fields.update(("prompt_revision", "previous_prompt_revision"))
        if op == "prompt-activate":
            fields.add("prompt")
            check_prompt(request.get("prompt"))
    if op in {"owner-request", "owner-enroll"} and "full" in request:
        fields.add("full")
        if request["full"] is not True or "expires" in request:
            invalid()
    if op == "owner-request" and "expires" in request:
        fields.add("expires")
        if type(request["expires"]) is not int:
            invalid()
    if op == "owner-enroll":
        fields.add("tag")
        if not isinstance(request.get("tag"), list) or len(json.dumps(request["tag"])) > 1024:
            invalid()
    if set(request) != fields:
        invalid()
    return request


def definition(data, *, previous="goose"):
    # Neither files nor tool paths can be supplied by a client. The dedicated
    # worker chooses local paths, just as for guided creation.
    if not isinstance(data, dict) or set(data) - {"sender_policy", "harness"} != {"relay_url", "owner", "profile", "prompt"}:
        invalid()
    candidate = dict(data)
    prompt = candidate.pop("prompt")
    check_prompt(prompt)
    kind = candidate.pop("harness", previous)
    if not isinstance(kind, str) or kind not in config.HARNESS_NAMES:
        invalid()
    candidate.update(provider={"kind": kind + "-managed"},
                     harness={"kind": kind, "command": config.ADAPTERS.get(kind, "/usr/bin/goose")},
                     prompt_file="/user-prompt.txt")
    config.validate(candidate)
    config.validate_relay_transport(candidate["relay_url"])
    if len(json.dumps([candidate, prompt], ensure_ascii=False).encode()) > 130000:
        invalid()
    return candidate, prompt


def serve(args):
    if not args.json or os.environ.get("SSH_ORIGINAL_COMMAND") != "buzz-server-desktop-v1":
        denied()
    grants = {}
    for grant in args.grant:
        ident, _, name = grant.partition("=")
        if (agent_id(ident) in grants or name in grants.values() or
                not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", name)):
            denied()
        grants[ident] = name
    request = parse(sys.stdin.buffer.read(131073))
    op = request["action"]
    if op == "probe":
        # No store creation, manager operation, provider access or sudo.
        return {"protocol": 1, "version": __version__, "grants": grants,
                "owner_lifetime": True, "harnesses": list(config.HARNESS_NAMES), "buzz_response_verified": False}
    ident = request.get("id")
    if op != "list" and (not isinstance(ident, str) or ident not in grants):
        denied()
    store = Store(args.state_dir)
    bindings = Bindings(store)
    with store.lock():
        if op == "create":
            from .cli import create_dedicated
            prepared = definition(request["definition"])
            create = SimpleNamespace(id=ident, account=grants[ident], config=None, json=True)
            selected = bindings.expected(ident, account(create.account))
            return create_dedicated(create, bindings, selected, prepared, None)

        agents = []
        unavailable = {}
        for name in grants if op == "list" else (ident,):
            path = bindings.path(name)
            if op == "list" and not path.exists() and not path.is_symlink():
                continue
            bound = bindings.load(name)
            if bound.account != grants[name]:
                denied()
            doc = account_lifecycle.load(bindings, name)
            if doc["phase"] != "ready" and op == "list":
                unavailable[name] = doc["phase"]
                continue
            if doc["phase"] != "ready" and not (op == "delete" and doc["phase"] in {"deleting", "unit_removed"}):
                raise Error("account_incomplete", "Finish the interrupted lifecycle from the operator terminal.")
            lifecycle = account_lifecycle.Lifecycle(store, bound)
            if op == "list":
                try:
                    agents.append(lifecycle.view(doc))
                except Error as error:
                    if error.code != "deployment_incomplete":
                        raise
                    unavailable[name] = error.code
                continue
            if request["identity"] != doc["identity"] or request["revision"] != doc["revision"]:
                raise Error("desktop_stale", "Agent identity or configuration changed. Refresh before continuing.")
            if doc.get("profile_change_pending") and op.startswith("profile-"):
                raise Error("configuration_incomplete", "Recover the interrupted profile edit from the operator terminal.")
            action, _, subcommand = op.partition("-")
            command = SimpleNamespace(id=name, operation=action, json=True, config=None,
                                      deployment_operation=subcommand, owner_operation=subcommand,
                                      profile_operation=subcommand, profile=request.get("profile"),
                                      full=request.get("full", False), expires=request.get("expires"),
                                      owner_tag=request.get("tag"))
            if action == "prompt":
                # Prompt switches don't change the configuration revision. A
                # rollback must still refer to the exact pair seen on refresh.
                deployment = lifecycle.deployment.report(False)
                if any(request[key] != deployment[key] for key in ("prompt_revision", "previous_prompt_revision")):
                    raise Error("desktop_stale", "Prompt selection changed. Refresh before continuing.")
                if subcommand == "activate":
                    with lifecycle.deployment.prompt_source(request["prompt"].encode()) as source:
                        command.file = source
                        return lifecycle.execute(command, doc)
            if op == "configure":
                command.prepared = definition(request["definition"], previous=doc.get("harness", "goose"))
            return lifecycle.execute(command, doc)
        return {"agents": agents, "unavailable": unavailable}
