"""Synthetic Tailscale, user manager and release fixtures. No actual tailnet."""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, call, patch

from buzz_server import desktop_service as service, release
from buzz_server.errors import Error


HOST = {"id": "nHost1", "ip": "100.64.0.1", "name": "lab.example.ts.net"}
PEER = ("100.64.0.2", 54321)


class NetworkTests(unittest.TestCase):
    @patch.object(service, "run")
    def test_local_node_and_peer_come_only_from_tailscale(self, run):
        status = {"BackendState": "Running", "Self": {
            "ID": HOST["id"], "DNSName": "Lab.example.ts.net.", "TailscaleIPs": ["fd00::1", HOST["ip"]]}}
        node = {"StableID": "nClient", "Addresses": ["100.64.0.2/32"], "Name": "CLIENT.example.ts.net.",
                "Tags": ["tag:shared"]}
        run.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(data).encode())
                           for data in (status, {"Node": node, "UserProfile": {"LoginName": "ignored"}}, status)]
        self.assertEqual(service.local(), HOST)
        self.assertEqual(service.peer(PEER, HOST), {"id": "nClient", "name": "client.example.ts.net", "ip": PEER[0]})
        self.assertEqual([c.args[0] for c in run.call_args_list], [
            ["/usr/bin/tailscale", "status", "--json", "--peers=false"],
            ["/usr/bin/tailscale", "whois", "--json", "100.64.0.2:54321"],
            ["/usr/bin/tailscale", "status", "--json", "--peers=false"]])
        for c in run.call_args_list:
            self.assertEqual(c.kwargs["timeout"], 5)
            self.assertEqual(c.kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(set(c.kwargs["env"]), {"PATH", "LANG"})

    @patch.object(service, "run")
    def test_no_fallback_and_static_diagnostics_for_failed_local_lookup(self, run):
        run.side_effect = [FileNotFoundError(), subprocess.TimeoutExpired("tailscale", 5),
                           subprocess.CompletedProcess([], 1, b"private"),
                           subprocess.CompletedProcess([], 0, b"private")]
        for code in ("tailscale_missing", *["tailscale_unavailable"] * 3):
            with self.assertRaises(Error) as caught:
                service.local()
            self.assertEqual(caught.exception.code, code)
            self.assertNotIn("private", str(caught.exception))
        for state, ip in (("NeedsLogin", HOST["ip"]), ("Running", "::1"), ("Running", "192.168.1.1")):
            data = {"BackendState": state, "Self": {"ID": "nLocal", "DNSName": "test", "TailscaleIPs": [ip]}}
            with patch.object(service, "_tailscale", return_value=data), self.assertRaises(Error):
                service.local()

    @patch.object(service, "_tailscale")
    def test_deny_local_unknown_routed_and_untrusted_peers(self, lookup):
        for ip in (HOST["ip"], "127.0.0.1", "10.1.0.2", "100.128.0.1"):
            with self.assertRaises(Error):
                service.peer((ip, 12345), HOST)
        lookup.assert_not_called()
        node = {"StableID": "nClient", "Name": "client.test.", "Addresses": ["100.64.0.2/32"]}
        lookup.return_value = {"Node": node}
        with patch.object(service, "local", return_value=dict(HOST, id="nNew")), self.assertRaises(Error) as caught:
            service.peer(PEER, HOST)
        self.assertEqual(caught.exception.code, "desktop_host")
        for changes in ({"StableID": HOST["id"]}, {"StableID": ""}, {"Name": "host\naction"},
                        {"Addresses": None}, {"Addresses": "100.64.0.2/32"}, {"Addresses": ["100.64.0.0/10"]}):
            lookup.return_value = {"Node": {**node, **changes}}
            with patch.object(service, "local", return_value=HOST), self.assertRaises(Error):
                service.peer(PEER, HOST)

    @patch.object(service.socket, "socket")
    def test_listener_bound_to_tailnet_device_and_address_only(self, socket_factory):
        sock = socket_factory.return_value
        self.assertIs(service.listener(HOST), sock)
        sock.assert_has_calls([call.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"tailscale0\0"),
                               call.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1),
                               call.bind(("100.64.0.1", 47638)), call.listen(16)])
        with patch.object(service, "local", return_value=HOST) as local:
            sock.getsockopt.return_value = b"tailscale0\0"
            self.assertTrue(service.current(sock, HOST))
            local.return_value = dict(HOST, id="nReplacement")
            self.assertFalse(service.current(sock, HOST))
            local.return_value = HOST
            sock.getsockopt.side_effect = OSError()
            self.assertFalse(service.current(sock, HOST))
        sock.reset_mock()
        sock.setsockopt.side_effect = PermissionError()
        with self.assertRaises(Error):
            service.listener(HOST)
        sock.bind.assert_not_called()
        sock.close.assert_called_once()

    @patch.object(service, "notify_startup")
    def test_manual_serve_does_not_bypass_user_manager(self, notify):
        with patch.dict(os.environ, NOTIFY_SOCKET=""), self.assertRaises(Error):
            service.ready()
        notify.assert_not_called()
        with patch.dict(os.environ, NOTIFY_SOCKET="@fixture"):
            service.ready()
        notify.assert_called_once_with("listening", ready=True)


class DesktopServiceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.prefix = self.root / "cli"
        self.args = SimpleNamespace(state_dir=self.root / "state", unit_dir=self.root / "units")
        self.path = self.args.unit_dir / service.UNIT
        self.active = self.enabled = False
        self.dropins = ""
        self.effects = []
        self.enterContext(patch.object(service.DesktopUnit, "call", self.manager))
        self.enterContext(patch.object(release, "location", return_value=self.prefix))
        self.local = self.enterContext(patch.object(service, "local", return_value=HOST))
        self.listener = self.enterContext(patch.object(service, "listener", return_value=MagicMock()))

    def manager(self, operation, *args, **kwargs):
        if operation == "show":
            self.assertEqual(args[0], service.UNIT)
            data = dict(LoadState="loaded" if self.path.exists() else "not-found",
                        FragmentPath=str(self.path) if self.path.exists() else "",
                        ActiveState="active" if self.active else "inactive",
                        MainPID="567" if self.active else "0", ControlGroup="",
                        UnitFileState="enabled" if self.enabled else "disabled",
                        DropInPaths=self.dropins, KillMode="control-group", NeedDaemonReload="no")
            return "".join(f"{key}={value}\n" for key, value in data.items())
        if operation != "daemon-reload":
            self.assertEqual(args[-1], service.UNIT)
        self.effects.append(operation)
        if operation in {"enable", "disable"}:
            self.enabled = operation == "enable"
        elif operation in {"start", "restart", "stop"}:
            self.active = operation != "stop"

    def test_lifecycle_survives_upgrade_then_disables_offline_before_uninstall(self):
        archive = self.root / "fixture.pyz"
        for version in ("0.10.0", "0.10.1"):
            release.build(Path(__file__).resolve().parents[1], archive, version)
            release.install(archive, self.prefix, self.args.state_dir, self.args.unit_dir)
            result = service.manage(self.args, "enable" if version == "0.10.0" else "restart")
            self.assertTrue(result["active"] and result["enabled"])
            self.assertEqual(result["host"], HOST)
            unit = self.path.read_text()
            self.assertIn(f'ExecStart=:"{self.prefix}/bin/buzz-server"', unit)
            self.assertIn('"desktop" "serve"', unit)
            self.assertIn("Type=notify", unit)
            self.assertNotIn("sudo", unit)
            self.assertNotIn("payloads", unit)
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.listener.assert_called_once_with(HOST)
        with self.assertRaisesRegex(Error, "desktop disable"):
            release.uninstall(self.prefix)
        self.local.side_effect = Error("tailscale_offline", "Join your tailnet")
        self.assertEqual(service.manage(self.args, "status")["issue"], "Join your tailnet")
        self.assertFalse(service.manage(self.args, "disable")["active"])
        self.assertFalse(self.enabled or self.path.exists())
        self.assertEqual(self.effects.count("stop"), 1)
        service.manage(self.args, "disable")
        self.assertEqual(self.effects.count("stop"), 1)
        self.assertTrue(release.uninstall(self.prefix)["uninstalled"])

    def test_bind_failure_and_disabled_restart_do_not_install(self):
        self.listener.side_effect = Error("desktop_bind", "Failed")
        for action in ("restart", "enable"):
            with self.assertRaises(Error):
                service.manage(self.args, action)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.effects, [])

    def test_do_not_touch_foreign_unit_overrides_or_unverified_process(self):
        service.manage(self.args, "enable")
        self.effects.clear()
        self.dropins = "/foreign.conf"
        with self.assertRaises(Error):
            service.manage(self.args, "disable")
        self.dropins = ""
        self.path.write_text("different")
        for action in ("enable", "disable", "restart"):
            with self.assertRaises(Error):
                service.manage(self.args, action)
        self.assertEqual(self.path.read_text(), "different")
        self.path.unlink()
        with self.assertRaises(Error):
            service.manage(self.args, "disable")
        self.assertEqual(self.effects, [])
