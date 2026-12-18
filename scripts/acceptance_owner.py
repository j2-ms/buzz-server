"""Display signed Buzz Server profiles in the upstream member dialog under jsdom.

Use a disposable unprivileged Linux runner with a separate trusted checkout
of block/buzz-app v1.0.19 (8cdfc8845a26a85c3102eb344cb87846cfd70957).
Install its frozen dependencies with scripts disabled before running this test.
"""
import argparse
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import time
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from buzz_server.identity import generate, schnorr_sign
from buzz_server.profile import publish_profile, signed_event
from buzz_server.storage import Store, atomic, read_json, write_json
sys.path.insert(0, str(ROOT / "scripts"))
from acceptance_reply import TrialRelay, mention, require, stage, worker
from fixture_relay import Relay
from test_account_cli import DedicatedCliTests
from test_cli import CliTests, FakeSystemd


def proof(agent, owner, conditions):
    # Construct the native Desktop preimage independently of the server verifier.
    # buzz-app v1.0.19 src-tauri/src/identity.rs signs the trailing colon for full ownership.
    digest = sha256(f"nostr:agent-auth:{agent}:{conditions}".encode("ascii")).digest()
    signature = schnorr_sign(owner[0], digest).hex()
    return ["auth", owner[1], conditions, signature]


def profiles(root):
    owner_key, principal = generate()
    manager = signed_event(owner_key, principal, 0, '{"name":"Test manager"}', [], int(time.time()))
    relay = Relay(root)
    Thread(target=relay.serve_forever, daemon=True).start()
    fixture = CliTests()
    try:
        fixture.setUp()
        relay_url = f"ws://127.0.0.1:{relay.server_port}"
        fixture.c.update(owner=principal, relay_url=relay_url)
        fixture.write_config(fixture.c)
        events = []
        store = Store(fixture.root)
        for ident in ("fresh", "existing"):
            created = fixture.call("create", ident, "--config", str(fixture.config_path))
            key = (store.directory(ident) / "identity.key").read_text()

            def publish(stage, linked):
                doc = store.load(ident)
                if doc["identity"] != created["identity"]:
                    raise RuntimeError("Agent identity changed.")
                result = publish_profile(relay_url, doc["config"]["profile"], key, doc["identity"],
                                         owner_tag=doc.get("owner_auth"), principal=principal)
                if result.get("accepted") is not True:
                    raise RuntimeError("Fixture refused profile.")
                events.append({"stage": stage, "linked": linked, "manager": manager,
                               "profile": json.loads((root / "profile.json").read_bytes())})

            if ident == "existing":
                publish("before enrollment", False)
            request = fixture.call("owner", "request", ident)
            require(request["conditions"] == "kind=0")
            tag = root / "grant"
            signature = schnorr_sign(owner_key, bytes.fromhex(request["digest"])).hex()
            write_json(tag, ["auth", principal, request["conditions"], signature])
            with patch.object(FakeSystemd, "stopped", return_value=True, create=True):
                fixture.call("owner", "enroll", ident, "--file", str(tag))
            publish(ident + " agent", True)
            fixture.c["profile"]["name"] = "Updated " + ident
            fixture.write_config(fixture.c)
            fixture.call("configure", ident, "--config", str(fixture.config_path))
            publish(ident + " after reconfiguration", True)
            if ident == "existing":
                write_json(tag, proof(created["identity"], (owner_key, principal), ""))
                with patch.object(FakeSystemd, "stopped", return_value=True, create=True):
                    fixture.call("owner", "enroll", ident, "--full", "--file", str(tag))
                publish("full ownership", True)
                cutoff = int(time.time()) + 600
                temporary = fixture.call("owner", "request", ident, "--expires", str(cutoff))
                signature = schnorr_sign(owner_key, bytes.fromhex(temporary["digest"])).hex()
                write_json(tag, ["auth", principal, temporary["conditions"], signature])
                with patch.object(FakeSystemd, "stopped", return_value=True, create=True):
                    fixture.call("owner", "enroll", ident, "--file", str(tag))
                publish("temporary grant", True)
                with patch("buzz_server.profile.time") as clock:
                    clock.time.return_value = cutoff
                    publish("expired grant", False)
        return events
    finally:
        fixture.doCleanups()
        relay.shutdown()
        relay.server_close()


def desktop_sessions(app_process, root, tools, relay, agent, owner, outsider, output, grants):
    """Service requests from two page mounts against one synthetic authority."""
    fixture = DedicatedCliTests()
    turns = None
    sequence = 0

    def send(action, **fields):
        nonlocal sequence
        sequence += 1
        path = root / f"request-{sequence}"
        deadline = time.monotonic() + 45
        while not path.exists():
            if app_process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"No Desktop request for {action} at step {sequence}")
            time.sleep(0.01)
        payload = path.read_bytes()
        if json.loads(payload) != {"protocol": 1, "action": action, **fields}:
            raise RuntimeError(f"Unexpected Desktop request at step {sequence} ({action})")
        if action == "closed":
            # Test signal from the first page's unmount, never an SSH action.
            result = {}
        else:
            with (patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": "buzz-server-desktop-v1"}),
                  patch("sys.stdin", io.TextIOWrapper(io.BytesIO(payload)))):
                result = fixture.call("desktop", "--grant", "assistant=fixture")
        write_json(root / f"response-{sequence}", result)
        return result

    try:
        fixture.setUp()
        fixture.initial_identity = agent[1]
        write_json(fixture.config, {**read_json(fixture.config), "owner": owner[1]})
        definition = {"relay_url": relay.url, "owner": owner[1],
                      "profile": {"name": "First", "about": "", "avatar": ""},
                      "prompt": "SYNTHETIC-PRIVATE", "sender_policy": {"mode": "owner-only", "allowlist": []}}
        send("probe")
        send("list")
        created = send("create", id="assistant", definition=definition)
        send("list")
        ref = {k: created[k] for k in ("id", "identity", "revision")}
        require(ref["identity"] == agent[1])
        full = send("owner-request", **ref, full=True)
        require(full == {"identity": agent[1], "owner": owner[1], "conditions": ""})
        request = send("owner-request", **ref)
        require(request["conditions"] == "kind=0")
        temporary = send("owner-request", **ref, expires=2051222400)
        require(temporary["conditions"] == "kind=0&created_at<2051222400")
        require(send("owner-request", **ref) == request)
        limited = grants["limited"]
        ref["revision"] = send("owner-enroll", **ref, tag=limited)["revision"]
        require(send("list")["agents"][0]["configuration"]["owner_grant"]["scope"] == "profile")
        for _ in range(2):  # opening the form, then rechecking just before signing
            require(send("owner-request", **ref, full=True) == full)
        tag = grants["full"]
        ref["revision"] = send("owner-enroll", **ref, tag=tag, full=True)["revision"]
        require(send("list")["agents"][0]["configuration"]["owner_grant"]["scope"] == "full")
        send("start", **ref)
        store = Store(root / "service")
        directory = store.directory("assistant")
        atomic(directory / "identity.key", agent[0].encode())
        applied, = [data for op, data in fixture.requests if op == "apply"]
        atomic(directory / "user-prompt.txt", applied["prompt"].encode())
        doc = {**fixture.target_doc, "id": "assistant", "owner_auth": tag,
               "config": {**applied["config"], "prompt_file": str(directory / "user-prompt.txt")}}
        turns = worker(root, tools, relay, agent, owner, outsider, restored=(store, doc))
        bridge = next(turns)
        send("list")
        send("closed")
        events = next(turns)
        require(events[-1]["pubkey"] == created["identity"] and bridge.poll() is None)
        with output.open("xb") as stream:
            stream.write(json.dumps(events).encode())
        print("PASS signed reply from the Desktop identity after the first client closed", flush=True)
        send("probe")
        second = send("list")["agents"][0]
        fixture.assertEqual(second["identity"], ref["identity"])
        fixture.assertTrue(second["runtime_started"])
        send("stop", **ref)
        require(fixture.call("status", "assistant")["desired"] == "stopped")
        turns.close()
        require(bridge.poll() is not None)
        mention(tools, relay, owner, agent[1], "Stopped control")
        require(relay.readback(owner, {"kinds": [9], "authors": [agent[1]]}) == [events[-1]])
        print("PASS second Desktop stopped the bridge and no second reply was published", flush=True)
        send("list")
        require(send("owner-request", **ref, full=True) == full)
        require(send("owner-request", **ref) == request)
        ref["revision"] = send("owner-enroll", **ref, tag=limited)["revision"]
        require(send("list")["agents"][0]["configuration"]["owner_grant"]["scope"] == "profile")
        print("PASS Desktop installed profile-only, full, then profile-only on the same identity", flush=True)
        fixture.call("start", "assistant")
        send("list")
        profile = send("profile-show", **ref)["profile"]
        fixture.assertEqual(profile, definition["profile"])
        new_profile = {**profile, "name": "Renamed", "about": "Updated by the second client"}
        renamed = send("profile-set", **ref, profile=new_profile)
        ref["revision"] = renamed["revision"]
        fixture.assertTrue(renamed["runtime_started"])
        fixture.assertEqual(fixture.call("profile", "show", "assistant")["profile"], new_profile)
        send("list")
        updated = {**definition, "profile": {**definition["profile"], "name": "Second"}}
        del updated["sender_policy"]
        edited = send("configure", **ref, definition=updated)
        ref["revision"] = edited["revision"]
        fixture.assertEqual(fixture.call("show", "assistant")["revision"], ref["revision"])
        fixture.assertEqual(edited["identity"], created["identity"])
        send("list")
        packages, staging = fixture.upgrade_fixture()
        with packages, staging:
            send("worker-upgrade", **ref)
        send("list")
        selection = {"prompt_revision": None, "previous_prompt_revision": None}
        active = send("prompt-activate", **ref, **selection, prompt="SYNTHETIC-PRIVATE-SNAPSHOT")
        fixture.assertTrue(active["runtime_started"])
        selection["prompt_revision"] = active["deployment"]["prompt_revision"]
        send("list")
        cleared = send("prompt-clear", **ref, **selection)
        fixture.assertEqual(cleared["configuration"]["prompt_source"], "agent_configuration")
        send("list")
        send("stop", **ref)
        send("list")
        fixture.assertEqual(fixture.call("status", "assistant")["desired"], "stopped")
        fixture.assertTrue(send("delete", **ref)["data_retained"])
        send("list")
        fixture.assertEqual(fixture.call("list"), {"agents": []})
    finally:
        if turns is not None:
            turns.close()
        fixture.doCleanups()


DIALOG_TEST = """
it.each(BUZZ_SERVER_CASES)("Buzz Server $stage", async ({ profile, manager, linked }) => {
  const t = await setup("stream", false, false, undefined, undefined, {
    memberProfiles: [eventDto(profile), eventDto(manager)],
  });
  await t.user.click(await screen.findByRole("tab", { name: "Agents · 1" }));
  const list = within(screen.getByRole("tabpanel"));
  expect(await list.findByText(JSON.parse(profile.content).display_name)).toBeVisible();
  await vi.waitFor(() => expect(memberData()).toHaveAttribute("data-refreshing", "false"));
  if (linked) expect(await list.findByText("Managed by Test manager")).toBeVisible();
  else expect(list.queryByText(/Managed by/)).toBeNull();
  expect(t.publish).not.toHaveBeenCalled();
});
"""


DESKTOP_TEST = """
import * as React from "react";
import * as ipc from "node:fs";
it("prepares a restricted key, resumes setup and tests only the saved key", async () => {
  const user = userEvent.setup();
  const click = async name => user.click(await screen.findByRole("button", { name }));
  const enter = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
  const blob = "AAAAC3NzaC1lZDI1NTE5AAAAI" + "A".repeat(43);
  const calls = [];
  let key, page;
  const host = { writeClipboardText: vi.fn(), async spawn(id, { args, onStdout, onStderr }) {
    calls.push(id);
    if (id === "ssh-keygen") {
      if (args.includes("-y")) onStdout("ssh-ed25519 " + blob + " " + key);
      else key = args.at(-1);
    } else {
      expect(args).toContain("-oIdentityFile=~/.ssh/" + key);
      if (calls.filter(call => call === "ssh").length === 1) {
        onStderr("Permission denied");
        return { async end() {}, exited: Promise.resolve(255) };
      }
      onStdout(JSON.stringify({ schema_version: 1, operation: "desktop", ok: true,
        data: { protocol: 1, version: "fixture", grants: { assistant: "buzz-assistant" }, buzz_response_verified: false } }));
    }
    return { async end() {}, exited: Promise.resolve(0) };
  }};
  apply({ react: React, host, pages: { register(p) { page = p; } } });
  const first = render(React.createElement(page.component));
  await click("Set up SSH key");
  await click("Cancel");
  expect(calls).toEqual([]);
  await click("Set up SSH key");
  enter("Server address", "lab.example.org");
  enter("Operator login", "operator");
  enter("Agent ID", "assistant");
  enter("Service account", "buzz-assistant");
  const pane = screen.getByRole("main");
  pane.scrollTop = 278;
  await click("Generate key");
  expect(pane.scrollTop).toBe(0);
  expect(screen.getByRole("heading", { name: "Authorize access to operator@lab.example.org" })).toHaveFocus();
  expect(screen.getByText(/Verify any new host fingerprint/)).toBeVisible();
  expect(screen.getByText("/home/operator/.local/bin/buzz-server")).toBeVisible();
  expect(screen.getByText("assistant → buzz-assistant")).toBeVisible();
  expect(screen.queryByLabelText("Setup command")).toBeNull();
  const copyStatus = name => within(screen.getByRole("button", { name }).parentElement).getByRole("status");
  await click("Copy login command");
  expect(copyStatus("Copy login command")).toHaveTextContent("Login command copied.");
  await click("Show full command");
  const script = screen.getByLabelText("Setup command");
  expect(script.tagName).toBe("PRE");
  expect(script).toHaveStyle({ whiteSpace: "pre-wrap" });
  await click("Hide full command");
  host.writeClipboardText.mockRejectedValueOnce(new Error("synthetic clipboard failure"));
  await click("Copy setup command");
  expect(copyStatus("Copy setup command")).toHaveTextContent("Copy failed.");
  expect(copyStatus("Copy login command")).toBeEmptyDOMElement();
  expect(screen.getByLabelText("Setup command")).toBeVisible();
  await click("Copy setup command");
  expect(copyStatus("Copy setup command")).toHaveTextContent("Setup command copied.");
  expect(host.writeClipboardText.mock.calls.at(-1)[0]).toBe(script.textContent);
  expect(script.textContent).toContain('restrict,command="/home/operator/.local/bin/buzz-server --json desktop --grant assistant=buzz-assistant"');
  expect(calls).toEqual(["ssh-keygen", "ssh-keygen"]);
  first.unmount();
  const second = render(React.createElement(page.component));
  expect(screen.getByText("Not yet tested")).toBeVisible();
  await click("Resume setup");
  expect(screen.getByText(/Verify any new host fingerprint/)).toBeVisible();
  await click("Test connection");
  await screen.findByText(/SSH access denied/, { selector: "div[aria-hidden=true]" });
  await click("Back");
  expect(screen.getByText("Last test failed")).toBeVisible();
  await click("Resume setup");
  await click("Test connection");
  expect(await screen.findByText("Access on operator@lab.example.org")).toBeVisible();
  await click("Change server");
  second.unmount();
  host.writeClipboardText = undefined;
  const third = render(React.createElement(page.component));
  expect(screen.getByText("Last test passed")).toBeVisible();
  await click("Open");
  expect(screen.getByText("Setup instructions").closest("details").open).toBe(false);
  await user.click(screen.getByText("Setup instructions"));
  expect(screen.getByLabelText("Setup command")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Copy setup command" })).toBeNull();
  await user.click(screen.getByText("Local key and removal"));
  await click("Forget connection");
  expect(screen.queryByText("Saved connections")).toBeNull();
  expect(calls).toEqual(["ssh-keygen", "ssh-keygen", "ssh", "ssh"]);
  third.unmount();
});

it("two independent Desktop pages manage the same host agent", async () => {
  const { root, relay, owner, agentKey, limited, full } = BUZZ_SERVER_FIXTURE;
  let sequence = 0;
  let refuseFirstCreate = true;
  async function exchangeFixture(payload) {
    const n = ++sequence;
    const path = root + "/request-" + n;
    ipc.writeFileSync(path + ".temp", payload, { mode: 0o600 });
    ipc.renameSync(path + ".temp", path);
    const response = root + "/response-" + n;
    while (!ipc.existsSync(response)) await new Promise(resolve => setTimeout(resolve, 10));
    return JSON.parse(ipc.readFileSync(response, "utf8"));
  }
  const sign = vi.fn(async (target, signal) => {
    expect(target).toBe(agentKey);
    expect(signal.aborted).toBe(false);
    return full;
  });
  const host = { prepareRemoteAgentAuthorization: sign, async spawn(id, options) {
    expect(id).toBe("ssh");
    expect(options.args).not.toContain("SYNTHETIC-PRIVATE");
    let finish;
    return {
      exited: new Promise(resolve => { finish = resolve; }),
      async end(payload) {
        try {
          if (refuseFirstCreate && JSON.parse(payload).action === "create") {
            refuseFirstCreate = false;
            options.onStderr("Permission denied (publickey).");
            finish(255);
            return;
          }
          const data = await exchangeFixture(payload);
          options.onStdout(JSON.stringify({ schema_version: 1, operation: "desktop", ok: true, data }));
          finish(0);
        } catch (error) {
          finish(1);
          throw error;
        }
      },
      async kill() {},
    };
  }};
  const user = userEvent.setup();
  const click = async name => user.click(await screen.findByRole("button", { name }));
  const findFeedback = (text, timeout = 1000) =>
    screen.findByText(text, { selector: "div[aria-hidden=true]" }, { timeout });
  const enter = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
  async function open() {
    let page;
    apply({ react: React, host, pages: { register(p) { page = p; } } });
    const mounted = render(React.createElement(page.component));
    expect(screen.getByRole("button", { name: "Set up SSH key" })).toBeVisible();
    expect(screen.getByRole("link", { name: "Manual setup guide" }).href).toMatch(/desktop.md#alternative-using-an-ssh-config-entry$/);
    const connection = screen.getByLabelText("Buzz Server connection");
    expect(connection.placeholder).toBe("e.g. buzz-lab");
    enter("Buzz Server connection", "user@host");
    await click("Test connection");
    await findFeedback(/not user@host/);
    enter("Buzz Server connection", "fixture");
    expect(screen.getByText(/if the entry starts with Host buzz-lab/i)).toBeTruthy();
    await click("Test connection");
    await findFeedback(/Connected to Buzz Server/, 25000);
    await screen.findByText(/Access on fixture/, {}, { timeout: 20000 });
    expect(screen.getByText("assistant · service account: fixture")).toBeTruthy();
    expect(screen.queryByLabelText("Buzz Server connection")).toBeNull();
    expect(screen.getByRole("button", { name: "Change server" })).toBeVisible();
    await user.click(screen.getByText("Access details"));
    expect(screen.getByText(/How to remove this computer’s access/)).toBeVisible();
    await user.click(screen.getByText("Access details"));
    await click("Refresh agents");
    await screen.findByText("Agent list refreshed.", {}, { timeout: 20000 });
    return mounted;
  }
  function fill(name) {
    enter("Display name", name);
    enter(/Relay URL/, relay);
    enter(/Principal public key/, owner);
    enter("System prompt", "SYNTHETIC-PRIVATE");
  }
  const first = await open();
  expect(screen.getByText(/No existing agents are visible to this computer/)).toBeTruthy();
  expect(screen.getByText("Create assistant on fixture")).not.toBeVisible();
  await user.click(screen.getByText("Create an agent"));
  expect(screen.getByText("Allowed agent ID: assistant · service account: fixture")).toBeVisible();
  await click("Create assistant on fixture");
  fill("First");
  const live = screen.getByRole("status");
  const form = screen.getByRole("button", { name: "Create stopped agent" }).closest("form");
  await click("Create stopped agent");
  expect(await within(form).findByText(/SSH access denied/)).toBeVisible();
  expect(screen.getByRole("status")).toBe(live);
  expect(live).toHaveTextContent(/SSH access denied/);
  expect(screen.getByLabelText("Display name")).toHaveValue("First");
  await click("Create stopped agent");
  expect(await findFeedback(/Created and stopped/)).toBeVisible();
  async function expandAgent() {
    expect(screen.getByText("Remove assistant")).not.toBeVisible();
    await user.click(screen.getByText("assistant"));
    expect(screen.getByRole("button", { name: "Remove assistant" })).toBeVisible();
    await user.click(screen.getByText("Agent details"));
    expect(screen.getByText(agentKey)).toBeVisible();
  }
  await expandAgent();
  const key = screen.getByText(/^[0-9a-f]{64}$/).textContent;
  expect(key).toBe(agentKey);
  async function selectProfile() {
    await click("Owner signing");
    await screen.findByText(/Full ownership · all event kinds/);
    await click("Profile-only");
  }
  async function installProfile() {
    enter(/Signed auth tag only/, JSON.stringify(limited));
    await click("Install grant");
    await screen.findByText(/Profile-only ownership · permanent/, {}, { timeout: 20000 });
  }
  await selectProfile();
  await screen.findByText(/Permanent grant · no expiry/, {}, { timeout: 20000 });
  enter(/Temporary grant cutoff/, "2035-01-01T00:00");
  await click("Request temporary grant");
  await screen.findByText(/Temporary grant until 2035-01-01/, {}, { timeout: 20000 });
  await click("Request permanent grant");
  await screen.findByText(/Permanent grant · no expiry/, {}, { timeout: 20000 });
  await installProfile();
  expect(sign).not.toHaveBeenCalled();
  await click("Owner signing");
  await click("Sign and install full ownership");
  expect(sign).not.toHaveBeenCalled();
  await user.click(screen.getByRole("checkbox", { name: /I checked both keys/ }));
  await click("Sign and install full ownership");
  await screen.findByText(/Full ownership · permanent/, {}, { timeout: 20000 });
  expect(sign).toHaveBeenCalledTimes(1);
  await click("Start");
  await findFeedback(/Host confirmed start/, 20000);
  expect(screen.getByRole("status")).toBe(live);
  expect(live).toHaveTextContent(/Host confirmed start/);
  first.unmount();
  await exchangeFixture(JSON.stringify({ protocol: 1, action: "closed" }));
  await open();
  expect(screen.queryByText(/No existing agents are visible/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Create assistant on fixture" })).toBeNull();
  await expandAgent();
  expect(screen.getByText(key)).toBeVisible();
  expect(screen.getByRole("button", { name: "Start" })).toBeDisabled();
  await click("Stop");
  await findFeedback(/Host confirmed stop/, 10000);
  await selectProfile();
  await screen.findByText(/Permanent grant · no expiry/);
  await installProfile();
  expect(sign).toHaveBeenCalledTimes(1);
  await click("Refresh agents");
  await screen.findByText("Agent list refreshed.", {}, { timeout: 20000 });
  expect(screen.getByRole("button", { name: "Start" })).toBeDisabled();
  await click("Edit profile");
  await findFeedback(/Loaded the configured public profile/);
  expect(screen.getByLabelText("Display name")).toHaveValue("First");
  expect(screen.queryByLabelText("System prompt")).toBeNull();
  enter("Display name", "Renamed");
  enter("Description", "Updated by the second client");
  await click("Save profile");
  await findFeedback(/Host confirmed profile-set/);
  expect(screen.getByText(key)).toBeVisible();
  await click("Configure");
  fill("Second");
  await click("Replace configuration");
  await findFeedback(/Host confirmed configure/);
  expect(screen.getByText(key)).toBeVisible();
  await user.click(screen.getByText("Provider and worker"));
  await click("Upgrade worker");
  await click("Confirm");
  await findFeedback(/Host confirmed worker-upgrade/);
  await user.click(screen.getByText("Prompt revisions"));
  enter("New prompt snapshot", "SYNTHETIC-PRIVATE-SNAPSHOT");
  await click("Approve and activate");
  await findFeedback(/Host confirmed prompt-activate/);
  expect(screen.getByLabelText("New prompt snapshot")).toHaveValue("");
  await click("Use configured prompt");
  await click("Confirm");
  await findFeedback(/Host confirmed prompt-clear/);
  await click("Stop");
  await findFeedback(/Host confirmed stop/, 10000);
  await click("Remove assistant");
  expect(screen.getByText(/Stop and remove assistant from fixture/)).toBeVisible();
  const beforeCancel = sequence;
  await click("Cancel");
  expect(screen.queryByText(/Stop and remove assistant from fixture/)).toBeNull();
  expect(sequence).toBe(beforeCancel);
  await click("Remove assistant");
  await click("Confirm");
  await findFeedback(/Removed from management/);
  expect(screen.getByText(/assistant was removed. Its ID remains reserved/)).toBeTruthy();
  expect(screen.queryByText(/No existing agents are visible/)).toBeNull();
  expect(screen.queryByText(key)).toBeNull();
  expect(screen.queryByRole("button", { name: /Create assistant/ })).toBeNull();
}, 45000);
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--tools", type=Path, required=True)
    parser.add_argument("--events", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if os.getuid() == 0:
        raise SystemExit("Run unprivileged.")
    app = args.app.resolve(strict=True)
    channels = app / "src/bundled/channels"
    upstream = (channels / "ChannelMembersDialog.test.tsx").read_text()
    # Reuse upstream setup and teardown, leaving all production sources untouched.
    setup, marker, _ = upstream.partition("\nit.each(")
    if not marker or "async function setup(" not in setup:
        raise SystemExit("Use the supported Buzz Desktop test fixture.")
    with tempfile.TemporaryDirectory(prefix="buzz-owner-") as scratch:
        cases = profiles(Path(scratch))
        root = Path(scratch)
        tools = root / "tools"
        stage(args.tools, tools)
        agent, owner, outsider = generate(), generate(), generate()
        relay = TrialRelay(root, agent[1], owner[1], outsider[1])
        Thread(target=relay.serve_forever, daemon=True).start()
        fixture = {"root": scratch, "relay": relay.url, "owner": owner[1], "agentKey": agent[1],
                   "limited": proof(agent[1], owner, "kind=0"), "full": proof(agent[1], owner, "")}
        with tempfile.NamedTemporaryFile("w", prefix="BuzzServer", suffix=".test.tsx", dir=channels) as test:
            test.write(setup + DIALOG_TEST.replace("BUZZ_SERVER_CASES", json.dumps(cases)))
            test.write((ROOT / "desktop/plugin.js").read_text())
            test.write(DESKTOP_TEST.replace("BUZZ_SERVER_FIXTURE", json.dumps(fixture)))
            test.flush()
            env = {"PATH": os.environ["PATH"], "HOME": scratch, "TZ": "UTC", "CI": "true", "BUZZ_TEST_WORKERS": "1"}
            command = [app / "node_modules/.bin/vitest", "run", str(Path(test.name).relative_to(app))]
            with subprocess.Popen(command, cwd=app, env=env) as process:
                try:
                    desktop_sessions(process, root, tools, relay, agent, owner, outsider, args.events, fixture)
                    require(process.wait(timeout=30) == 0)
                finally:
                    if process.poll() is None:
                        process.terminate()
                    relay.shutdown()
                    relay.server_close()


if __name__ == "__main__":
    main()
