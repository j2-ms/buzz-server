"""Synthetic unit, service-manager, CONNECT and installation checks."""
import hashlib
import io
import os
from pathlib import Path
import stat
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from buzz_server import iron, iron_route, runtime, worker_payload
from buzz_server.account_lifecycle import manifest_path
from buzz_server.errors import Error
from buzz_server.storage import read_json, write_json
import test_account_cli


ROUTE = {"proxy": "http://10.0.0.7:8080", "destination": "api.example.test",
         "ca": "/etc/iron.crt", "sha256": "ab" * 32}
CONNECT = ("iron", "connect", "assistant", "--proxy", ROUTE["proxy"], "--destination", ROUTE["destination"],
           "--ca", ROUTE["ca"], "--egress-restricted")


class RouteTests(unittest.TestCase):
    def test_route_is_one_canonical_argument_without_unsafe_urls_or_paths(self):
        token = iron_route.encode(ROUTE)
        self.assertRegex(token, "^[a-zA-Z0-9_-]+$")
        self.assertEqual(iron_route.decode(token), ROUTE)
        self.assertEqual(iron_route.encode(dict(reversed(ROUTE.items()))), token)
        for bad in ("", "direct", token + "=", token + "\n", "iron-e30"):
            with self.assertRaises(Error):
                iron_route.decode(bad)
        for override in ({"proxy": "http://user:password@10.0.0.7:8080"},
                         {"proxy": ROUTE["proxy"] + "/?secret=value"}, {"proxy": "http://host:80"},
                         {"proxy": "http://10.0.0.7:65536"}, {"proxy": "http://[::]:8080"},
                         {"destination": "example.test\n"}, {"destination": "https://example.test"},
                         {"destination": iron_route.DENIED}, {"ca": "/etc/../tmp/cert"},
                         {"sha256": None}, {"secret": "invalid"}):
            with self.subTest(override=override), self.assertRaises(Error):
                iron_route.encode({**ROUTE, **override})
        self.assertFalse(iron_route.valid_manifest({"iron": ROUTE}))
        self.assertFalse(iron_route.valid_manifest({"iron": ROUTE, "harness": "pi", "iron_observation": {}}))

    def test_worker_entry_passes_required_route_and_rejects_corrupt_argument(self):
        with tempfile.TemporaryDirectory() as temp:
            for token, code in ((iron_route.encode(ROUTE), 0), ("iron-corrupt", 1)):
                with (patch.object(sys, "argv", ["/payload/worker.pyz", temp, "assistant", "local", token]),
                      patch.object(runtime, "worker", return_value=0) as worker,
                      self.assertRaises(SystemExit) as exit):
                    exec(worker_payload.ENTRY, {"__name__": "__main__"})
                self.assertEqual(exit.exception.code, code)
                if not code:
                    self.assertEqual(worker.call_args.kwargs["iron"], ROUTE)
                else:
                    worker.assert_not_called()

    def test_launch_checks_deny_then_tls_and_ignores_inherited_exceptions(self):
        self.enterContext(patch("buzz_server.pi.package_version"))
        tls = MagicMock()
        with (patch.object(runtime, "node_version", return_value=(24, 5, 0)),
              patch.object(iron_route, "trust", return_value=(tls, ROUTE["sha256"])) as trust,
              patch("socket.create_connection") as connect,
              patch.dict(os.environ, {"NO_PROXY": "*", "HTTPS_PROXY": "http://bad.invalid"}),
              tempfile.TemporaryDirectory() as temp,
              patch.object(runtime, "check_system_tool")):
            stream = connect.return_value.__enter__.return_value
            stream.recv.side_effect = [b"HTTP/1.1 403 Forbidden\r\n\r\n", b"HTTP/1.1 200 ", b"OK\r\n\r\n"]
            from buzz_server.storage import Store
            env, _ = runtime.harness_context(Store(temp), {"id": "assistant", "config": {"harness": {"kind": "pi"}}},
                                              tools=Path(temp), iron=ROUTE)
            self.assertEqual(env["NODE_USE_ENV_PROXY"], "1")
            self.assertEqual(env["NODE_EXTRA_CA_CERTS"], ROUTE["ca"])
            self.assertEqual(env["SSL_CERT_FILE"], ROUTE["ca"])
            self.assertEqual(env["HTTPS_PROXY"], ROUTE["proxy"])
            self.assertNotIn("NO_PROXY", env)
            self.assertEqual(connect.call_count, 2)
            for call in connect.call_args_list:
                self.assertEqual(call.args, (("10.0.0.7", 8080),))
            tls.wrap_socket.assert_called_once_with(stream, server_hostname=ROUTE["destination"])
            for answers in ([b"HTTP/1.1 200 OK\r\n\r\n"], [b"HTTP/1.1 403 Forbidden\r\n\r\n", b""],
                            [ConnectionRefusedError()], [b"x" * 8192]):
                stream.recv.side_effect = answers
                with self.assertRaises(Error) as err:
                    iron_route.environment(ROUTE, "pi")
                self.assertEqual(err.exception.code, "iron_unavailable")
            connect.reset_mock()
            trust.return_value = (tls, "cd" * 32)
            for kind in ("pi", "goose"):
                with self.assertRaises(Error):
                    iron_route.environment(ROUTE, kind)
            connect.assert_not_called()

    def test_unsafe_ca_and_unsupported_node_refuse_before_network(self):
        with patch("socket.create_connection") as connect:
            with (patch("buzz_server.pi.package_version", side_effect=Error("prerequisite_missing", "changed")),
                  self.assertRaises(Error) as changed):
                iron_route.environment(ROUTE, "pi")
            self.assertEqual(changed.exception.code, "prerequisite_missing")
            self.enterContext(patch("buzz_server.pi.package_version"))
            for version in ((22, 20, 3), (23, 4, 0), (24, 4, 9)):
                with patch.object(runtime, "node_version", return_value=version), self.assertRaises(Error):
                    iron_route.environment(ROUTE, "pi")
            with (patch.object(runtime, "node_version", return_value=(22, 21, 0)),
                  patch.object(Path, "lstat", return_value=SimpleNamespace(st_mode=stat.S_IFLNK, st_uid=0)),
                  self.assertRaises(Error) as err):
                iron_route.environment(ROUTE, "pi")
            self.assertEqual(err.exception.code, "iron_trust")
            connect.assert_not_called()

    def test_install_checks_pinned_bytes_and_cannot_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            self.enterContext(patch.object(iron.platform, "machine", return_value="x86_64"))
            args = SimpleNamespace(archive=Path(directory) / "release.tar.gz", iron_operation="install")
            content = b"synthetic"
            with tarfile.open(args.archive, "w:gz") as package:
                entry = tarfile.TarInfo("iron-proxy")
                entry.size = len(content)
                package.addfile(entry, io.BytesIO(content))
                entry.name = "../escape"
                package.addfile(entry, io.BytesIO(content))
            data = args.archive.read_bytes()
            with (patch.object(Path, "home", return_value=Path(directory)),
                  patch.object(iron, "ARCHIVE_SIZE", len(data)),
                  patch.object(iron, "ARCHIVE_SHA256", hashlib.sha256(data).hexdigest())):
                args.archive.write_bytes(b"x" * len(data))
                with self.assertRaises(Error):
                    iron.execute(args)
                self.assertFalse((Path(directory) / ".iron-proxy").exists())
                args.archive.write_bytes(data)
                result = iron.execute(args)
                self.assertFalse(result["started"])
                binary = Path(result["binary"])
                self.assertEqual(binary.read_bytes(), content)
                self.assertEqual(stat.S_IMODE(binary.stat().st_mode), 0o700)
                self.assertFalse((binary.parent.parent / "escape").exists())
                with self.assertRaises(Error):
                    iron.execute(args)


class DedicatedRouteTests(unittest.TestCase):
    def setUp(self):
        # Use the shared fake sudo, NSS and systemd implementation without
        # inheriting (and rerunning) the entire dedicated CLI suite.
        self.host = host = test_account_cli.DedicatedCliTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        self.call = host.call
        self.path = manifest_path(host.bindings, "assistant")
        self.enterContext(patch.object(runtime, "check_system_tool"))
        self.enterContext(patch("buzz_server.pi.package_version"))
        self.enterContext(patch.object(runtime, "node_version", return_value=(24, 5, 0)))
        self.enterContext(patch.object(iron_route, "trust", return_value=(None, ROUTE["sha256"])))
        write_json(host.config, {**read_json(host.config), "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"},
                                 "provider": {"kind": "pi-managed"}})
        host.create()
        self.assertEqual(self.call(*CONNECT, success=False)["code"], "worker_upgrade_required")
        packages, staging = host.upgrade_fixture()
        with packages, staging:
            self.call("worker", "upgrade", "assistant")

    def test_protection_survives_configure_and_prompt_switch_and_blocks_downgrade(self):
        self.assertEqual(self.call(*CONNECT[:-1], success=False)["code"], "iron_egress")
        bad = (*CONNECT[:4], "http://SYNTHETIC-PRIVATE@127.0.0.1:8080", *CONNECT[5:])
        self.assertEqual(self.call(*bad, success=False)["code"], "iron_invalid")
        result = self.call(*CONNECT)["iron"]
        self.assertTrue(result["configured"])
        self.assertFalse(result["running"] or result["verified"])
        unit = self.host.model.loaded_definition
        token = iron_route.encode(ROUTE).encode()
        self.assertIn(token, unit)
        self.assertEqual(self.call("worker", "rollback", "assistant", success=False)["code"], "iron_required")
        self.assertEqual(self.host.model.loaded_definition, unit)
        with patch("sys.stdin.isatty", return_value=True):
            self.call("inference", "configure", "assistant", structured=False, success=False)
        self.assertNotIn("inference", [op for op, _ in self.host.requests])
        self.call("start", "assistant")
        self.assertEqual(self.call(*CONNECT, success=False)["code"], "stop_required")
        self.call("configure", "assistant", "--config", str(self.host.config))
        self.call("prompt", "activate", "assistant", "--file", str(self.host.prompt))
        self.assertIn(token, self.host.model.loaded_definition)
        self.assertTrue(self.call("status", "assistant")["iron"]["running"])
        self.call("hold", "assistant")
        self.assertFalse(self.call("status", "assistant")["iron"]["running"])
        self.call("release", "assistant")
        self.assertIn(token, self.host.model.loaded_definition)
        self.assertTrue(self.call("delete", "assistant")["data_retained"])

    def test_interrupted_install_requires_resume_and_verifies_loaded_unit(self):
        self.host.model.fail = "reload"
        self.call(*CONNECT, success=False)
        self.assertEqual(read_json(self.path)["iron_pending"], ROUTE)
        self.host.model.fail = None
        self.assertEqual(self.call("start", "assistant", success=False)["code"], "iron_incomplete")
        self.assertFalse(self.host.model.active)
        self.assertTrue(self.call("stop", "assistant")["iron_pending"])
        self.assertFalse(self.host.model.active or self.host.model.enabled)
        self.assertEqual(self.call("start", "assistant", success=False)["code"], "iron_incomplete")
        self.assertTrue(self.call("iron", "connect", "assistant", "--resume")["iron"]["configured"])
        self.assertNotIn("iron_pending", read_json(self.path))
        self.host.model.loaded_definition = self.host.model.loaded_definition.replace(iron_route.encode(ROUTE).encode(), b"")
        self.assertEqual(self.call("start", "assistant", success=False)["code"], "unit_conflict")
        self.assertFalse(self.host.model.active)

    def test_traffic_confirmation_tracks_this_invocation_only(self):
        self.call(*CONNECT)
        token = "ab" * 16
        verify = ("iron", "verify", "assistant")
        self.assertEqual(self.call(*verify, "--confirm", token, success=False)["code"], "iron_stale")
        self.host.model.overrides["InvocationID"] = token
        self.call("start", "assistant")
        self.assertFalse(self.call(*verify)["iron"]["verified"])
        self.assertIn("--confirm " + token, self.call(*verify, structured=False))
        self.assertTrue(self.call(*verify, "--confirm", token)["iron"]["verified"])
        self.host.model.overrides["InvocationID"] = "cd" * 16
        result = self.call("status", "assistant")["iron"]
        self.assertFalse(result["verified"])
        self.assertEqual(result["verification"], "historical")
        self.assertEqual(self.call(*verify, "--confirm", token, success=False)["code"], "iron_stale")
