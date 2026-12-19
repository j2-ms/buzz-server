"""Display signed Buzz Server profiles in the upstream member dialog under jsdom.

Use a disposable unprivileged Linux runner with a separate trusted checkout
of block/buzz-app v1.0.19 (8cdfc8845a26a85c3102eb344cb87846cfd70957).
Install its frozen dependencies with scripts disabled before running this test.
"""
import argparse
from hashlib import sha256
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
            # Test signal from the first page's unmount, never a management action.
            result = {}
        else:
            result = fixture.desktop_request(payload)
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
        send("probe")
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
function mountRemote(remote, host = {}) {
  let page;
  registerPage({ react: React, host, pages: { register(p) { page = p; } } }, remote);
  return render(React.createElement(page.component));
}

it("finds an untagged host, waits for explicit approval across restarts and forgets only locally", async () => {
  const user = userEvent.setup();
  const click = async name => user.click(await screen.findByRole("button", { name }));
  const peer = { name: "studio.test", id: "server" };
  const pending = { ...peer, client: "1234", code: "abcd1234abcd", desktop: "portable.test", desktopId: "deskNode",
    expires: Math.floor(Date.now() / 1000) + 300 };
  const remote = {
    discover: async () => [],
    savedHosts: async () => [],
    resolvePeer: async (_, name) => { expect(name).toBe("studio"); return peer; },
    requestAccess: async (_, found) => { expect(found).toBe(peer); return pending; },
    exchange: vi.fn(async (_, connection, action) => {
      expect(connection).toEqual(pending);
      return action === "probe" ? { ...peer, grants: {} } : { agents: [], unavailable: {} };
    }),
    forgetHost: vi.fn(),
  };
  const host = { writeClipboardText: vi.fn() };
  const first = mountRemote(remote, host);
  await user.type(await screen.findByLabelText("Tailscale name or IPv4 address"), "studio");
  await click("Find host");
  expect(screen.getByText(/Unverified/)).toBeVisible();
  await click("Request access");
  expect(await screen.findByText("Approve this Desktop on studio.test")).toHaveFocus();
  expect(screen.getByText(pending.desktop)).toBeVisible();
  expect(screen.getByText(/deskNode/)).toBeVisible();
  expect(screen.getByText(pending.code)).toBeVisible();
  await click("Copy approval command");
  expect(host.writeClipboardText).toHaveBeenCalledWith("buzz-server desktop approve " + pending.code);
  expect(remote.exchange).not.toHaveBeenCalled();
  first.unmount();

  const next = mountRemote({ ...remote, savedHosts: async () => [pending] });
  await screen.findByText(pending.code);
  expect(remote.exchange).not.toHaveBeenCalled();
  await click("Check approval");
  await screen.findByText(/No existing agents/);
  expect(remote.exchange.mock.calls.map(call => call[2])).toEqual(["probe", "list"]);
  await user.click(screen.getByText("Access details"));
  expect(screen.getByText("buzz-server desktop revoke " + pending.client)).toBeVisible();
  await click("Forget host");
  await click("Confirm");
  expect(remote.forgetHost).toHaveBeenCalledWith(pending);
  expect(remote.exchange).toHaveBeenCalledTimes(2);
  next.unmount();
});

it("allows cancellation after expiry and hides inventory outside the verified grant", async () => {
  const user = userEvent.setup();
  const expired = { name: "east", id: "a", client: "x", code: "abcd1234abcd", expires: 1 };
  const saved = { name: "west", id: "b", client: "y" };
  const remote = {
    savedHosts: async () => [expired, saved],
    cancelAccess: vi.fn(),
    exchange: vi.fn(async (_, connection, action) => action === "probe" ? { grants: { allowed: "fixture" } } :
      { agents: [{ id: "unknown", service_account: { name: "fixture" } }], unavailable: {} }),
  };
  const first = mountRemote(remote);
  expect(await screen.findByText("Approval window ended")).toBeVisible();
  expect(screen.queryByText(/desktop approve/)).toBeNull();
  await user.click(screen.getByRole("button", { name: "Cancel request" }));
  expect(remote.cancelAccess).toHaveBeenCalledWith({}, expired);
  expect(await screen.findByRole("button", { name: "Retry west" })).toBeEnabled();
  expect(screen.queryByText("unknown")).toBeNull();
  expect(remote.exchange.mock.calls.every(call => call[1].id === saved.id)).toBe(true);
  first.unmount();
});

it("isolates edits and deletion across hosts with the same agent ID during delays and disconnects", async () => {
  const user = userEvent.setup();
  const click = async name => user.click(await screen.findByRole("button", { name }));
  const east = { name: "east", id: "a", client: "x" };
  const west = { name: "west", id: "b", client: "y" };
  const agent = { id: "assistant", revision: 1, desired: "stopped", service_state: "inactive",
    service_account: { name: "fixture" }, deployment: {}, diagnostics: {},
    configuration: { harness: "goose", prompt_source: "agent_configuration" } };
  let release, offline = false;
  const send = vi.fn(async (_, connection, action) => {
    if (offline && connection.id === east.id) throw Object.assign(Error("Network lost"), { code: "desktop_unreachable" });
    if (action === "probe") return { name: connection.name, grants: { assistant: "fixture" } };
    if (action === "list") return { agents: [{ ...agent, identity: "key-" + connection.name }], unavailable: {} };
    if (action === "profile-show") return new Promise(done => { release = done; });
    throw Error("Unexpected mutation");
  });
  const first = mountRemote({ savedHosts: async () => [east, west], exchange: send });
  await user.click(await screen.findByText("assistant"));
  await click("Edit profile");
  await click("west");
  await user.click(await screen.findByText("assistant"));
  await click("Remove assistant");
  expect(screen.getByText(/Stop and remove assistant from west/)).toBeVisible();
  release({ profile: { name: "East draft" } });
  await vi.waitFor(() => expect(screen.getByRole("button", { name: "Refresh east" })).toBeEnabled());
  expect(screen.queryByDisplayValue("East draft")).toBeNull();
  await click("east");
  expect(screen.queryByText(/Stop and remove/)).toBeNull();
  expect(screen.queryByDisplayValue("East draft")).toBeNull();
  offline = true;
  await click("Refresh east");
  expect(await screen.findByText(/Last seen · 1 agent/)).toBeVisible();
  expect(screen.getByRole("button", { name: "Retry east" })).toBeEnabled();
  await click("west");
  expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
  expect(screen.getByText("key-west")).toBeTruthy();
  expect(send.mock.calls.every(call => ["list", "probe", "profile-show"].includes(call[2]))).toBe(true);
  first.unmount();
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
  const host = { prepareRemoteAgentAuthorization: sign };
  const remote = {
    savedHosts: async () => [{ name: "fixture", id: "server", client: "1234" }],
    async exchange(_, connection, action, fields) {
      if (refuseFirstCreate && action === "create") {
        refuseFirstCreate = false;
        throw Error("Host action failed. Check existing sudo authorization in an operator terminal.");
      }
      return exchangeFixture(JSON.stringify({ protocol: 1, action, ...fields }));
    },
  };
  const user = userEvent.setup();
  const click = async name => user.click(await screen.findByRole("button", { name }));
  const findFeedback = (text, timeout = 1000) =>
    screen.findByText(text, { selector: "div[aria-hidden=true]" }, { timeout });
  const enter = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
  async function open() {
    const mounted = mountRemote(remote, host);
    await screen.findByText("Agents on fixture", {}, { timeout: 25000 });
    await user.click(screen.getByText("Access details"));
    expect(screen.getByText("assistant · service account: fixture")).toBeVisible();
    await user.click(screen.getByText("Access details"));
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
  expect(await within(form).findByText(/Check existing sudo authorization/)).toBeVisible();
  expect(screen.getByRole("status")).toBe(live);
  expect(live).toHaveTextContent(/Check existing sudo authorization/);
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
  await click("Confirm");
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
  await click("Confirm");
  await findFeedback(/Host confirmed stop/, 10000);
  await selectProfile();
  await screen.findByText(/Permanent grant · no expiry/);
  await installProfile();
  expect(sign).toHaveBeenCalledTimes(1);
  await click("Refresh fixture");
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
  await click("Confirm");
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
