"""Pairing, authentication and operator consent with no real peer or manager."""
import io
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from buzz_server import desktop_access as access, desktop_wire as wire
from buzz_server.errors import Error
import test_account_cli


class DesktopAccessTests(unittest.TestCase):
    def setUp(self):
        self.cli = test_account_cli.DedicatedCliTests()
        self.addCleanup(self.cli.doCleanups)
        self.cli.setUp()
        self.store = self.cli.store
        self.host = {"id": "n1", "name": "server.test", "ip": "100.64.0.1"}
        self.device = {"id": "n2", "name": "desk.test"}
        self.enterContext(patch.object(access.desktop_service, "local", return_value=self.host))
        self.start = dict(v=1, host="n1", client="12" * 8, nonce="34" * 16)
        self.key = "56" * 32
        self.args = SimpleNamespace(state_dir=self.store.root, unit_dir=self.cli.units)

    def pair(self):
        return wire.hello(self.store, self.host, self.device, dict(self.start, key=self.key))["code"]

    def approve(self, code, success=True):
        return self.cli.call("desktop", "approve", code, "--yes", "--grant", "assistant=fixture", success=success)

    def test_consent_guided_selection_single_use_and_offline_revoke(self):
        self.cli.create()
        code = self.pair()
        self.assertEqual(self.cli.call("desktop", "approve", code, success=False)["code"], "desktop_consent")
        terminal = io.StringIO("1\nn\n1\ny\n")
        terminal.isatty = lambda: True
        with patch("sys.stdin", terminal):
            self.cli.call("desktop", "approve", code, structured=False, success=False)
            output = self.cli.call("desktop", "approve", code, structured=False)
        for text in (code, "desk.test", "server.test", "assistant=fixture", "DELETE", "Approved", self.start["client"]):
            self.assertIn(text, output)
        self.assertNotIn(self.key, output)
        self.assertEqual(self.approve(code, False)["code"], "desktop_expired")
        with patch.object(access.desktop_service, "local", side_effect=AssertionError):
            self.assertEqual(self.cli.call("desktop", "clients")["clients"][0]["client"], self.start["client"])
            revoked = self.cli.call("desktop", "revoke", self.start["client"])
        self.assertNotIn(self.key, json.dumps(revoked))
        self.assertEqual(access.records(self.store), {})
        self.assertEqual(self.cli.call("list")["agents"][0]["id"], "assistant")

    def test_expiry_cancel_and_stale_approval(self):
        with patch.object(access.time, "time", return_value=100):
            code = self.pair()
        with patch.object(access.time, "time", return_value=400):
            self.assertEqual(self.approve(code, False)["code"], "desktop_expired")
        code = self.pair()
        item = access.records(self.store)[self.start["client"]]
        result = wire.execute(self.args, self.store, self.host, self.start["client"], item,
                              '{"protocol":1,"action":"cancel"}')
        self.assertTrue(result["cancelled"])
        self.assertEqual(self.approve(code, False)["code"], "desktop_expired")

    def test_unpaired_replaced_or_forged_identity_cannot_open_a_session(self):
        def expect_denied(peer, frame):
            with self.assertRaises(Error):
                wire.hello(self.store, self.host, peer, frame)
        expect_denied(self.device, self.start)
        code = self.pair()
        expect_denied(self.device, dict(self.start, key=self.key))
        self.approve(code)
        expect_denied(dict(self.device, id="n3"), self.start)
        expect_denied(self.device, dict(self.start, host="n4"))
        expect_denied(self.device, dict(self.start, **{"Tailscale-User-Login": "operator"}))
        with patch.dict(os.environ, SSH_ORIGINAL_COMMAND="buzz-server-desktop-v1"):
            self.cli.call("desktop", "--grant", "assistant=fixture", structured=False, success=False)

    def test_request_authentication_replay_and_revocation_while_in_flight(self):
        self.approve(self.pair())
        with patch.object(wire.desktop, "dispatch", return_value={}) as dispatch:
            def attempt(challenge, signed, revoke=False):
                frames = []
                body = '{"action":"list","protocol":1}'
                request = dict(body=body, mac=wire.mac(self.key, "request:" + signed + ":" + body))
                raw = "".join(json.dumps(row) + "\n" for row in (self.start, request))

                def send(line):
                    frames.append(json.loads(line))
                    if revoke and len(frames) == 1:
                        self.cli.call("desktop", "revoke", self.start["client"])

                sock = SimpleNamespace(makefile=lambda mode: io.BytesIO(raw.encode()), sendall=send)
                with patch.object(wire.secrets, "token_hex", return_value=challenge):
                    wire.session(self.args, sock, self.host, self.device)
                return json.loads(frames[-1]["body"])

            self.assertTrue(attempt("aa" * 32, "aa" * 32)["ok"])
            with self.assertRaises(Error):
                attempt("bb" * 32, "aa" * 32)
            self.assertEqual(attempt("cc" * 32, "cc" * 32, revoke=True)["error"]["code"], "desktop_denied")
            dispatch.assert_called_once()

    def test_grants_pin_uncreated_account_and_refuse_reuse(self):
        code = self.pair()
        self.approve(code)
        item = access.records(self.store)[self.start["client"]]
        approved = access.grants(self.store, item)["assistant"]
        self.cli.entry.pw_uid += 1
        with self.assertRaises(Error):
            self.cli.bindings.reserve("assistant", "fixture", expected=approved)
        self.assertFalse(self.cli.bindings.path("assistant").exists())
        with self.assertRaises(Error):
            access.grants(self.store, item)
        self.cli.run.assert_not_called()
        self.cli.bindings.reserve("other", "fixture")
        with self.assertRaises(Error):
            access.select(self.store, ["assistant=fixture"])

    def test_no_secrets_in_status_and_refuse_unsafe_storage(self):
        code = self.pair()
        path = self.store.root / "desktop-clients.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        status = dict(active=True, enabled=True, host=self.host, port=47638, issue=None)
        with patch.object(access.desktop_service, "manage", return_value=status):
            for pending in (True, False):
                data = self.cli.call("desktop", "status")
                self.assertNotIn(self.key, json.dumps(data))
                self.assertNotIn(code, json.dumps(data))
                self.assertIn(self.start["client"], access.render(data))
                if pending:
                    self.approve(code)
        path.chmod(0o644)
        with self.assertRaises(Error):
            wire.hello(self.store, self.host, self.device, self.start)

    def test_busy_while_waiting_for_operator_never_looks_like_network_loss(self):
        self.approve(self.pair())
        item = access.records(self.store)[self.start["client"]]
        sock = Mock()
        sock.makefile.return_value = io.BytesIO(json.dumps(self.start).encode() + b"\n")
        with (patch.object(wire.service, "peer", return_value=self.device),
              patch.object(wire, "LOCK_WAIT", 0.05), self.store.lock()):
            wire.handle(self.args, sock, self.host, ("100.64.0.2", 1234))
            self.assertEqual(json.loads(sock.sendall.call_args.args[0]), {"error": "desktop_busy"})
            with self.assertRaises(Error) as refused:
                wire.execute(self.args, self.store, self.host, self.start["client"], item,
                             '{"action":"list","protocol":1}')
            self.assertEqual(wire.error_code(refused.exception), "desktop_busy")
        self.assertEqual(wire.hello(self.store, self.host, self.device, self.start), item)

    def test_invalid_frames_and_pair_limit(self):
        for data in (b"x", b"[]\n", b"{}\n"):
            with self.assertRaises(Error):
                wire.receive(io.BytesIO(data), 2)
        for index in range(4):
            self.start["client"] = str(index) * 16
            self.pair()
        self.start["client"] = "5" * 16
        with self.assertRaises(Error) as refused:
            self.pair()
        self.assertEqual(refused.exception.code, "desktop_busy")
