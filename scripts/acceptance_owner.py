"""Display signed Buzz Server profiles in the upstream member dialog under jsdom.

Use a disposable unprivileged Linux runner with a separate trusted checkout
of block/buzz-app v1.0.19 (8cdfc8845a26a85c3102eb344cb87846cfd70957).
Install its frozen dependencies with scripts disabled before running this test.
"""
import argparse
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
from buzz_server.storage import Store, write_json
from fixture_relay import Relay
from test_account_cli import DedicatedCliTests
from test_cli import CliTests, FakeSystemd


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
        return events
    finally:
        fixture.doCleanups()
        relay.shutdown()
        relay.server_close()


def desktop_transcript():
    """Record exact request/response pairs against one synthetic system manager."""
    fixture = DedicatedCliTests()
    steps = []

    def send(action, **fields):
        request = {"protocol": 1, "action": action, **fields}
        with (patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": "buzz-server-desktop-v1"}),
              patch("sys.stdin", io.TextIOWrapper(io.BytesIO(json.dumps(request).encode())))):
            result = fixture.call("desktop", "--grant", "assistant=fixture")
        steps.append({"request": request, "data": result})
        return result

    try:
        fixture.setUp()
        definition = {"relay_url": "wss://relay.example.test", "owner": "ab" * 32,
                      "profile": {"name": "First", "about": "", "avatar": ""},
                      "prompt": "SYNTHETIC-PRIVATE", "sender_policy": {"mode": "owner-only", "allowlist": []}}
        send("probe")
        send("list")
        created = send("create", id="assistant", definition=definition)
        send("list")
        ref = {k: created[k] for k in ("id", "identity", "revision")}
        fixture.call("status", "assistant")
        send("start", **ref)
        send("list")
        send("probe")
        second = send("list")["agents"][0]
        fixture.assertEqual(second["identity"], ref["identity"])
        fixture.assertTrue(second["runtime_started"])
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
        return steps
    finally:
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
it("two independent Desktop pages manage the same host agent", async () => {
  const steps = BUZZ_SERVER_TRANSCRIPT;
  const host = { async spawn(id, options) {
    expect(id).toBe("ssh");
    expect(options.args).not.toContain("SYNTHETIC-PRIVATE");
    let finish;
    return {
      exited: new Promise(resolve => { finish = resolve; }),
      async end(payload) {
        const step = steps.shift();
        try {
          expect(JSON.parse(payload)).toEqual(step.request);
          options.onStdout(JSON.stringify({ schema_version: 1, operation: "desktop", ok: true, data: step.data }));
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
  const enter = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
  async function open() {
    let page;
    apply({ react: React, host, pages: { register(p) { page = p; } } });
    const mounted = render(React.createElement(page.component));
    enter("Run target", "fixture");
    await click("Connection Test");
    await screen.findByText(/Connected to Buzz Server/);
    await click("Refresh agents");
    await screen.findByText(/Loaded agents/);
    return mounted;
  }
  function fill(name) {
    enter("Display name", name);
    enter(/Relay URL/, "wss://relay.example.test");
    enter(/Principal public key/, "ab".repeat(32));
    enter("System prompt", "SYNTHETIC-PRIVATE");
  }
  const first = await open();
  await click("Create assistant on fixture");
  fill("First");
  await click("Create stopped agent");
  await screen.findByText(/Created and stopped/);
  const key = screen.getByText(/^[0-9a-f]{64}$/).textContent;
  await click("Start");
  await screen.findByText(/Host confirmed start/);
  first.unmount();
  await open();
  expect(screen.getByText(key)).toBeVisible();
  expect(screen.getByRole("button", { name: "Start" })).toBeDisabled();
  await click("Edit profile");
  await screen.findByText(/Loaded the configured public profile/);
  expect(screen.getByLabelText("Display name")).toHaveValue("First");
  expect(screen.queryByLabelText("System prompt")).toBeNull();
  enter("Display name", "Renamed");
  enter("Description", "Updated by the second client");
  await click("Save profile");
  await screen.findByText(/Host confirmed profile-set/);
  expect(screen.getByText(key)).toBeVisible();
  await click("Configure");
  fill("Second");
  await click("Replace configuration");
  await screen.findByText(/Host confirmed configure/);
  expect(screen.getByText(key)).toBeVisible();
  await user.click(screen.getByText("Provider and worker"));
  await click("Upgrade worker");
  await click("Confirm");
  await screen.findByText(/Host confirmed worker-upgrade/);
  await user.click(screen.getByText("Prompt revisions"));
  enter("New prompt snapshot", "SYNTHETIC-PRIVATE-SNAPSHOT");
  await click("Approve and activate");
  await screen.findByText(/Host confirmed prompt-activate/);
  expect(screen.getByLabelText("New prompt snapshot")).toHaveValue("");
  await click("Use configured prompt");
  await click("Confirm");
  await screen.findByText(/Host confirmed prompt-clear/);
  await click("Stop");
  await screen.findByText(/Host confirmed stop/);
  await click("Remove");
  await click("Confirm");
  await screen.findByText(/Removed from management/);
  expect(screen.queryByText(key)).toBeNull();
  expect(screen.queryByRole("button", { name: /Create assistant/ })).toBeNull();
  expect(steps).toHaveLength(0);
}, 15000);
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("--app", type=Path, required=True)
    args = parser.parse_args()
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
        transcript = desktop_transcript()
        with tempfile.NamedTemporaryFile("w", prefix="BuzzServer", suffix=".test.tsx", dir=channels) as test:
            test.write(setup + DIALOG_TEST.replace("BUZZ_SERVER_CASES", json.dumps(cases)))
            test.write((ROOT / "desktop/plugin.js").read_text())
            test.write(DESKTOP_TEST.replace("BUZZ_SERVER_TRANSCRIPT", json.dumps(transcript)))
            test.flush()
            env = {"PATH": os.environ["PATH"], "HOME": scratch, "CI": "true", "BUZZ_TEST_WORKERS": "1"}
            subprocess.run([app / "node_modules/.bin/vitest", "run", str(Path(test.name).relative_to(app))],
                           cwd=app, env=env, timeout=60, check=True)


if __name__ == "__main__":
    main()
