"""Attended connection to an OpenAI-compatible model for one stopped Pi agent."""
import json
import os
import re
from types import SimpleNamespace

from . import account_lifecycle, accounts, adoption, iron, pi, pi_provider_target as target
from . import recovery, recovery_data, terminal, worker_payload
from .errors import Error


RETRY = {
    "access": "The provider denied access. Check the API key and its model permissions.",
    "model": "The provider declined this request. Check the model ID and API base URL.",
    "other_model": "The reply named a different model. If you used an alias, try the full dated model ID from your provider.",
    "limit": "The provider is limiting requests. Check your quota or try again later.",
    "redirect": "The endpoint redirected the test. Use the final, trusted API base URL.",
    "certificate": "The host could not verify the provider's certificate. Check the address and host trust.",
    "timeout": "The provider took too long to answer. Check its availability.",
    "unavailable": "No usable response. Check that the service account can reach the endpoint.",
    "invalid": "No Chat Completions answer. Check that the endpoint supports a short text request.",
}


def changed(ident):
    raise Error("provider_changed", f"Agent or connection details changed. Check\n  buzz-server status {ident}\n"
                f"To retry the connection\n  buzz-server inference connect {ident}")


def current(store, ident, expected):
    """Under the operator lock, recheck authority after every wait for input."""
    args = SimpleNamespace(operation="inference", inference_operation="connect", id=ident)
    adoption.guard(store, args)
    recovery.guard(store, args)
    bindings = accounts.Bindings(store)
    if not os.path.lexists(bindings.path(ident)):
        raise Error("dedicated_required", f"This needs a dedicated Pi agent. Check\n  buzz-server fleet {ident}")
    binding = bindings.load(ident)
    doc = account_lifecycle.load(bindings, ident)
    if doc["phase"] == "deleted":
        raise Error("not_found", "This agent was removed from management. Private state and its binding are retained.")
    if doc["phase"] != "ready":
        raise Error("account_incomplete", "Retry the original create or delete command before connecting a model.")
    if "retired" in doc:
        raise Error("agent_retired", "This copy was retired after recovery.")
    iron.guard(args, doc)
    account_lifecycle.guard_edits(doc, "inference")
    if "iron" in doc:
        raise Error("iron_required", "This agent uses Iron. Manage provider access on the proxy host.")
    if doc.get("harness") != "pi":
        raise Error("pi_required", f"For this agent use\n  buzz-server inference configure {ident}")
    if doc["desired"] != "stopped":
        raise Error("stop_required", f"Wait for current work to finish. Before connecting a model, run\n  buzz-server stop {ident}")
    manager = account_lifecycle.Lifecycle(store, binding, doc=doc, interactive=True)
    manager.deployment.guard(None)
    if expected is not None and expected != (binding, doc, manager.deployment.record):
        changed(ident)
    state = manager.supervisor.inspect()
    try:
        manager.supervisor.require_disabled(state)
    except Error:
        raise Error("stop_required", f"Before connecting a model, run\n  buzz-server stop {ident}") from None
    manager.deployment.validate(manager.supervisor)
    return manager, doc


def request(lifecycle, doc, *, token=None, connection=None):
    """Return the status and resulting file stamp. Private values travel on stdin only."""
    body = {"operation": "inspect" if token is None else "test", "token": token,
            "identity": doc["identity"], "revision": doc["revision"], "connection": connection}
    payload = json.dumps([lifecycle.binding.document(), body]).encode()
    readers = recovery_data.target_source().split("\ndef definition(", 1)[0]
    program = worker_payload.source("pi_provider_target").replace(
        "from .recovery_target import DIRECTORY, Rejected, check_account, encode, folder, parse, public, read, require",
        readers)
    raw = lifecycle.commands.target(program + "\nprovider_main()\n", input=payload)
    ident = doc["id"]
    if raw == b"custom\n":
        raise Error("provider_custom", f"{ident} has custom Pi settings or other credentials. "
                    f"Keep them intact. For native setup, run\n  buzz-server inference configure {ident}")
    if raw == b"changed\n":
        changed(ident)
    if raw == b"data\n":
        raise Error("provider_state", f"Could not verify or save {ident}'s private Pi files. "
                    f"Check ownership and free space, then retry\n  buzz-server inference connect {ident}")
    states = rb"(empty|saved|unfinished)" if token is None else rb"(answered)"
    if isinstance(raw, bytes) and (match := re.fullmatch(states + rb" ([0-9a-f]{64})\n", raw)):
        return match[1].decode(), match[2].decode()
    if token is not None:
        for outcome in RETRY:
            if raw == (outcome + "\n").encode():
                return outcome, None
    raise Error("target_report", f"Could not confirm {ident}'s connection. Retry\n  buzz-server inference connect {ident}")


def choices(url=None, model=None, key=None):
    """A changed destination always requires a fresh key."""
    while True:
        if not url:
            url = target.base_url(terminal.ask("API base URL (often ends in /v1)").strip())
            if not url:
                terminal.say("Use an HTTPS address without a key, query or fragment. HTTP is for loopback IPs only.",
                             kind="warning")
                continue
        if not model:
            model = terminal.ask("Model ID (Enter to change the URL)").strip()
            if not model:
                url = key = None
                continue
            if not target.valid_model(model):
                terminal.say("Use the exact model ID from the provider, without spaces.", kind="warning")
                model = None
                continue
        if not key:
            key = terminal.ask("API key (hidden, Enter to go back)", hidden=True)
            if not key:
                model = None
                continue
            if not target.valid_key(key):
                terminal.say("Paste only the provider's bearer token, without spaces or the word Bearer. "
                             "Keep your Buzz keys on your device.", kind="warning")
                key = None
                continue
        return [url, model, key]


def approve(state, connection):
    if connection is None:
        action = "Test the saved connection" if state == "saved" else "Test and finish selecting the saved model"
    elif state == "empty":
        action = "Test and save privately if it answers"
    else:
        action = "Test and replace the saved connection if it answers"
    while True:
        reply = terminal.ask(f"{action}? [y/N/back]", decision=True).strip().lower()
        if reply == "back":
            return False
        if reply in ("y", "yes"):
            return True
        if reply in ("", "n", "no"):
            raise KeyboardInterrupt
        terminal.say("Type y to test, back to edit, or press Enter to pause.", kind="warning")


def connect(store, ident, *, expected=None, verbose=False, admission=None):
    """Keep sudo prompts and all human waits outside the operator-wide lock."""
    terminal.require_terminal()
    guided = expected is not None
    try:
        with store.lock():
            manager, doc = current(store, ident, expected)
            expected = manager.binding, doc, manager.deployment.record
        pi.preflight()
        manager.commands.authenticate()
        with store.lock():
            manager, doc = current(store, ident, expected)
            state, token = request(manager, doc)
        terminal.say()
        terminal.say(f"Connect {ident} directly to an OpenAI-compatible model.", kind="heading")
        if not guided:
            terminal.say("If your administrator requires Iron Proxy, pause here with Ctrl+C.")
        connection = None
        if state == "empty":
            connection = choices()
        else:
            terminal.say("Found a private connection. Type back at the test prompt to change it.")
        terminal.say(f'One test as {manager.binding.account} asks “{target.TEST_MESSAGE}” '
                     "It may cost a few tokens. No tools, agent instructions or Buzz messages are sent.")
        if verbose:
            terminal.say("Direct POST to /chat/completions requests up to 16 output tokens. "
                         "The test waits up to 20 seconds, with no redirects or automatic retries. "
                         "Pi uses private models.json and settings.json files.")
        while True:
            if not approve(state, connection):
                connection = choices()
                continue
            # Looking up a key or deciding whether to test can outlast sudo.
            manager.commands.authenticate()
            with store.lock():
                manager, doc = current(store, ident, expected)
                terminal.progress("Waiting for the model to answer…")
                accounts.note_setup(store, doc, "connect")
                result, stamp = request(manager, doc, token=token, connection=connection)
                if result == "answered":
                    current(store, ident, expected)
                    receipt = accounts.note_setup(store, doc, "admit", token=stamp)
                    if admission is not None:
                        # Capture the exact receipt under the lock. A second operator
                        # could otherwise substitute another successful test.
                        admission.update(receipt)
                    return {"id": ident, "harness": "pi", "provider_answered": True,
                            "configuration_saved": True, "buzz_response_verified": False,
                            **({"adoption_active": True} if "adoption_pending" in doc else {}),
                            **({"recovery_active": True} if "recovery" in doc else {})}
            terminal.say(RETRY[result] + " No settings changed.", kind="warning")
            if result == "access" and connection:
                connection = choices(connection[0], connection[1])
            elif result in ("model", "other_model") and connection:
                connection = choices(connection[0], key=connection[2])
            else:
                terminal.say("Type back to change the connection, or press Enter to pause.")
    except KeyboardInterrupt:
        resume = "setup" if guided else "inference connect"
        raise Error("inference_cancelled", f"Connection paused. Continue with\n  buzz-server {resume} {ident}") from None
