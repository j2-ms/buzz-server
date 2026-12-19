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


def dedicated_trial(root, tools, relay, agent, owner, outsider, output, full_proof):
    """Import a synthetic external proof through the CLI and exercise the resulting worker."""
    fixture = DedicatedCliTests()
    turns = None
    try:
        fixture.setUp()
        fixture.initial_identity = agent[1]
        write_json(fixture.config, {**read_json(fixture.config), "owner": owner[1], "relay_url": relay.url})
        created = fixture.create()
        require(created["identity"] == agent[1])
        request = fixture.call("owner", "request", "assistant")
        require(request["identity"] == agent[1] and request["owner"] == owner[1] and request["conditions"] == "kind=0")

        def enroll(path, tag, scope):
            args = ("owner", "enroll", "assistant", "--file", str(path))
            if scope == "full":
                require(fixture.call(*args, success=False)["code"] == "owner_scope")
                args += ("--full",)
            result = fixture.call(*args)
            require(result["identity"] == agent[1] and result["grant_installed"])
            require(fixture.call("status", "assistant")["configuration"]["owner_grant"]["scope"] == scope)
            installed = [data["owner_auth"] for op, data in fixture.requests if op == "enroll"][-1]
            require(installed == tag)
            return installed

        limited = proof(agent[1], owner, "kind=0")
        write_json(root / "limited.json", limited)
        enroll(root / "limited.json", limited, "profile")
        tag = enroll(root / "full.json", full_proof, "full")
        fixture.call("start", "assistant")
        store = Store(root / "service")
        directory = store.directory("assistant")
        atomic(directory / "identity.key", agent[0].encode())
        applied, = [data for op, data in fixture.requests if op == "apply"]
        atomic(directory / "user-prompt.txt", applied["prompt"].encode())
        doc = {**fixture.target_doc, "id": "assistant", "owner_auth": tag,
               "config": {**applied["config"], "prompt_file": str(directory / "user-prompt.txt")}}
        turns = worker(root, tools, relay, agent, owner, outsider, restored=(store, doc))
        bridge = next(turns)
        events = next(turns)
        require(events[-1]["pubkey"] == created["identity"] and bridge.poll() is None)
        with output.open("xb") as stream:
            stream.write(json.dumps(events).encode())
        require(fixture.call("stop", "assistant")["desired"] == "stopped")
        turns.close()
        require(bridge.poll() is not None)
        mention(tools, relay, owner, agent[1], "Stopped control")
        require(relay.readback(owner, {"kinds": [9], "authors": [agent[1]]}) == [events[-1]])
        enroll(root / "limited.json", limited, "profile")
        print("PASS CLI scope changes, signed reply with imported full proof and stopped control", flush=True)
    finally:
        if turns is not None:
            turns.close()
        fixture.doCleanups()


EXPORT_TEST = """
// @vitest-environment jsdom
import { writeFileSync } from "node:fs";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { invoke } from "@tauri-apps/api/core";
import { expect, it, vi } from "vitest";
import { ExternalIdentityAuthorization } from "./ExternalIdentityAuthorization";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(), isTauri: () => true, Channel: class {} }));

it("exports a full proof for the selected Buzz Server identity after explicit approval", async () => {
  const { agent, tag, path } = BUZZ_SERVER_EXPORT;
  const viewer = tag[1];
  vi.spyOn(navigator, "platform", "get").mockReturnValue("MacIntel");
  vi.stubEnv("VITE_BUZZ_LIVE", "0");
  vi.mocked(invoke).mockImplementation(async (command, args) => {
    if (command === "identity_restore") return viewer;
    if (command !== "identity_prepare_remote_agent_authorization") throw Error("Unexpected native call");
    expect(args).toEqual({ owner: viewer, agentPubkey: agent });
    return tag;
  });
  const user = userEvent.setup();
  render(<ExternalIdentityAuthorization viewer={viewer} />);
  await user.type(screen.getByLabelText("Application public key (hex)"), agent);
  await user.click(screen.getByRole("button", { name: "Authorize identity" }));
  expect(invoke).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Authorize this key" }));
  const field = await screen.findByLabelText("Ownership proof") as HTMLTextAreaElement;
  writeFileSync(path, field.value, { mode: 0o600, flag: "wx" });
});
"""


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
        full = proof(agent[1], owner, "")
        export = {"agent": agent[1], "tag": full, "path": str(root / "full.json")}
        with (tempfile.NamedTemporaryFile("w", prefix="BuzzServer", suffix=".test.tsx", dir=channels) as test,
              tempfile.NamedTemporaryFile("w", prefix="BuzzServer", suffix=".test.tsx", dir=app / "src/app") as signer):
            signer.write(EXPORT_TEST.replace("BUZZ_SERVER_EXPORT", json.dumps(export)))
            signer.flush()
            test.write(setup + DIALOG_TEST.replace("BUZZ_SERVER_CASES", json.dumps(cases)))
            test.flush()
            env = {"PATH": os.environ["PATH"], "HOME": scratch, "TZ": "UTC", "CI": "true", "BUZZ_TEST_WORKERS": "1"}
            command = [app / "node_modules/.bin/vitest", "run", str(Path(test.name).relative_to(app)),
                       str(Path(signer.name).relative_to(app))]
            subprocess.run(command, cwd=app, env=env, timeout=45, check=True)
        with TrialRelay(root, agent[1], owner[1], outsider[1]) as relay:
            Thread(target=relay.serve_forever, daemon=True).start()
            try:
                dedicated_trial(root, tools, relay, agent, owner, outsider, args.events, full)
            finally:
                relay.shutdown()


if __name__ == "__main__":
    main()
