"""Exercise parallel monitoring against an independent loopback HTTPS receiver."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from fixture_monitor import monitoring
from buzz_server.storage import Store, atomic, write_json


ENTRY = Path(__file__).resolve().parents[1] / "entry.py"
# Only replace the fixed /usr/bin/systemctl call. Run the actual entry point,
# argument parser, fleet inspection, state transitions and delivery each time.
LAUNCH = """
from pathlib import Path
import runpy, sys
entry = sys.argv.pop(1)
sys.path.insert(0, str(Path(entry).parent))
from buzz_server.supervisor import Systemd
def show(self, *args, **kwargs):
    if args[:2] != ("show", "buzz-server-assistant.service"):
        raise AssertionError("unexpected service operation")
    return (self.unit_dir / "show").read_text()
Systemd.call = show
runpy.run_path(entry, run_name="__main__")
"""


class MonitorCutoverTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        receiver = self.receiver = self.enterContext(monitoring(self.root))
        self.setup_args = ("setup", "--host", "east", "--agent", "assistant=helper",
                           "--kuma-file", receiver.kuma_file, "--webhook-file", receiver.hook_file)
        store = Store(self.root / "state")
        config = {"owner": "ab" * 32, "relay_url": "wss://relay.example.test", "prompt_file": "/SYNTHETIC",
                  "profile": {"name": "SYNTHETIC", "about": "", "avatar": ""},
                  "provider": {"kind": "goose-managed"}, "harness": {"kind": "goose", "command": "/bin/goose"}}
        store.save({"id": "assistant", "identity": "cd" * 32, "desired": "running", "version": 1,
                    "revision": 1, "config": config})
        write_json(store.directory("assistant") / "ready.json", {"worker_pid": 23, "child_pid": 24, "revision": 1})
        self.service()

    def service(self, *, active="active", autostart="enabled"):
        units = self.root / "units"
        data = (f"LoadState=loaded\nFragmentPath={units}/buzz-server-assistant.service\n"
                "DropInPaths=\nNeedDaemonReload=no\nKillMode=control-group\nControlGroup=\n"
                f"ActiveState={active}\nUnitFileState={autostart}\nMainPID={23 if active == 'active' else 0}\n")
        atomic(units / "show", data.encode())

    def redacted(self, data):
        for value in (*self.receiver.tokens, "127.0.0.1", "SYNTHETIC", "relay.example.test", "ab" * 32, "cd" * 32):
            if value in data:
                self.fail("Private data escaped in the monitoring transcript")

    def cli(self, *args, trusted=True, ok=True):
        env = {"HOME": str(self.root), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
               "SSLKEYLOGFILE": str(self.root / "keys.log"), "HTTPS_PROXY": "http://127.0.0.1:1"}
        if trusted:
            env["SSL_CERT_FILE"] = str(self.receiver.cert)
        result = subprocess.run(["/usr/bin/python3", "-IB", "-c", LAUNCH, ENTRY, "--json",
                                 "--state-dir", self.root / "state", "--unit-dir", self.root / "units",
                                 "monitor", *args], cwd=self.root, env=env, timeout=10,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.redacted(result.stdout + result.stderr)
        self.assertFalse((self.root / "keys.log").exists())
        self.assertEqual(result.returncode, 0 if ok else 1, args[0])
        self.assertFalse(result.stderr if ok else result.stdout)
        report = json.loads(result.stdout if ok else result.stderr)
        self.assertEqual((report["schema_version"], report["operation"], report["ok"]), (1, "monitor", ok))

    def test_parallel_coverage_incident_changes_and_loss_after_rollback(self):
        receiver = self.receiver
        self.enterContext(receiver.existing_checker())
        before = len(receiver.pings["old"])
        self.cli(*self.setup_args)
        self.cli("preview")
        self.assertFalse(receiver.pings["new"] or receiver.events)
        self.cli("send")
        self.service(autostart="disabled")
        self.cli("send")
        self.cli("send")  # Another scheduled pass must not reopen the same incident.
        self.service(active="failed")
        self.cli("send")
        self.service()
        self.cli("send")
        self.redacted(json.dumps([receiver.pings, receiver.events]))
        self.assertEqual([s for s, _ in receiver.pings["new"]], ["up", "down", "down", "down", "up"])
        for _, message in receiver.pings["new"]:
            self.assertFalse("assistant" in message or "helper" in message)
        self.assertNotIn("assistant", json.dumps(receiver.events))
        self.assertEqual([(e["event"], e["status"], e["reason"]) for e in receiver.events],
                         [("opened", "warning", "autostart"), ("changed", "critical", "unexpected_stop"),
                          ("recovered", "ok", "worker_ready")])
        for event in receiver.events:
            self.assertEqual(set(event), {"schema_version", "host", "agent", "signal", "event", "status",
                                          "reason", "observed_at", "incident_id", "event_id"})
            self.assertEqual((event["schema_version"], event["host"], event["agent"], event["signal"]),
                             (1, "east", "helper", "worker"))
        self.assertEqual(len({e["incident_id"] for e in receiver.events}), 1)
        self.assertEqual(len({e["event_id"] for e in receiver.events}), 3)

        # Roll back by ceasing only the new schedule. No sender flips a status
        # to "down". The receiver must notice the missing pushes by itself.
        parallel = len(receiver.pings["old"])
        self.assertGreater(parallel, before)
        self.assertFalse(receiver.missing["new"].is_set())
        self.assertTrue(receiver.missing["new"].wait(5))
        self.cli("preview")
        self.assertTrue(receiver.missing["new"].is_set())
        self.assertEqual(len(receiver.pings["new"]), 5)
        self.assertGreater(len(receiver.pings["old"]), parallel)

    def test_untrusted_tls_and_redirect_do_not_deliver_to_another_monitor(self):
        receiver = self.receiver
        receiver.kuma_file.chmod(0o644)
        self.cli(*self.setup_args, ok=False)
        receiver.kuma_file.chmod(0o600)
        self.cli(*self.setup_args)
        self.cli("preview")
        self.assertEqual(receiver.connections, 0)
        self.cli("send", trusted=False, ok=False)
        self.assertGreater(receiver.connections, 0)
        self.assertFalse(receiver.last or receiver.events)
        receiver.redirect = True
        self.cli("send", ok=False)
        self.assertGreater(receiver.redirects, 0)
        self.assertFalse(receiver.last or receiver.events)
