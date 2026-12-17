"""Display signed Buzz Server profiles in the upstream member dialog under jsdom.

Use a disposable unprivileged Linux runner with a separate trusted checkout
of block/buzz-app v1.0.19 (8cdfc8845a26a85c3102eb344cb87846cfd70957).
Install its frozen dependencies with scripts disabled before running this test.
"""
import argparse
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
        with tempfile.NamedTemporaryFile("w", prefix="BuzzServer", suffix=".test.tsx", dir=channels) as test:
            test.write(setup + DIALOG_TEST.replace("BUZZ_SERVER_CASES", json.dumps(cases)))
            test.flush()
            env = {"PATH": os.environ["PATH"], "HOME": scratch, "CI": "true", "BUZZ_TEST_WORKERS": "1"}
            subprocess.run([app / "node_modules/.bin/vitest", "run", str(Path(test.name).relative_to(app))],
                           cwd=app, env=env, timeout=60, check=True)


if __name__ == "__main__":
    main()
