"""Synthetic host-tool and permissions checks, without invoking Node or Pi."""
import json
import os
from pathlib import Path
import stat
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from buzz_server import pi, runtime
from buzz_server.errors import Error


class PiTests(unittest.TestCase):
    def test_all_missing_prerequisites_in_one_safe_message(self):
        with (patch.object(runtime, "check_system_tool", side_effect=Error("prerequisite_missing", "PRIVATE")),
              self.assertRaises(Error) as caught):
            pi.preflight()
        self.assertEqual(caught.exception.code, "prerequisite_missing")
        for text in ("pi-coding-agent@1.10.0", "pi-acp@0.0.36", "Node.js 22.19.0+", "docs/pi.md"):
            self.assertIn(text, str(caught.exception))
        self.assertNotIn("PRIVATE", str(caught.exception))

    def test_node_version_uses_the_first_fixed_system_entry_and_a_clean_environment(self):
        for local in (False, True):
            path = "/usr/local/bin/node" if local else "/usr/bin/node"
            with (patch.dict(os.environ, {"NODE_OPTIONS": "PRIVATE", "PATH": "/tmp/override"}),
                  patch.object(os.path, "lexists", return_value=local),
                  patch.object(runtime, "check_system_tool") as checked,
                  patch.object(subprocess, "run", return_value=SimpleNamespace(stdout=b"v22.19.0\n")) as probe):
                self.assertEqual(runtime.node_version(), (22, 19, 0))
                checked.assert_called_once_with(path)
                probe.assert_called_once_with([path, "--version"], env={"PATH": runtime.dependencies.SYSTEM_PATH},
                                              cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                              stderr=subprocess.DEVNULL, timeout=5, check=True)

    def test_unsafe_node_is_never_executed(self):
        with (patch.object(runtime, "check_system_tool", side_effect=Error("prerequisite_missing", "unsafe")),
              patch.object(subprocess, "run") as probe, self.assertRaises(Error)):
            runtime.node_version()
        probe.assert_not_called()

    def test_node_refuses_old_unparseable_and_failed_checks_without_echoing(self):
        for result in (b"v22.18.9\n", b"v22.19.0-beta", b"v24.0.0\nPRIVATE", b"v24.0", b"v24.0.0" + b"0" * 3000,
                       FileNotFoundError("PRIVATE"), subprocess.TimeoutExpired(["PRIVATE"], 5),
                       subprocess.CalledProcessError(1, ["PRIVATE"])):
            with self.subTest(value=type(result)), patch.object(subprocess, "run") as probe:
                if isinstance(result, bytes):
                    probe.return_value = SimpleNamespace(stdout=result)
                else:
                    probe.side_effect = result
                with self.assertRaises(Error) as caught:
                    runtime.read_node_version("/usr/bin/node")
                self.assertEqual(caught.exception.code, "prerequisite_missing")
                self.assertNotIn("PRIVATE", str(caught.exception))

    def test_pi_packages_must_match_the_actual_executable_and_trusted_manifest(self):
        entry = "/usr/local/bin/pi-acp"
        root = Path("/usr/local/lib/node_modules/pi-acp")
        target = root / "dist/index.js"
        raw = {"name": "pi-acp", "version": "0.0.36", "bin": {"pi-acp": "dist/index.js"}}

        def verify():
            return pi.package_version(entry, "pi-acp", "dist/index.js", "0.0.36")

        with (patch.object(runtime, "check_system_tool", return_value=target) as check,
              patch.object(Path, "lstat", autospec=True) as lstat,
              patch.object(Path, "read_bytes", autospec=True) as read):
            info = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_uid=0, st_size=100)
            lstat.return_value = info
            read.return_value = json.dumps(raw).encode()
            self.assertEqual(verify(), "0.0.36")
            check.assert_called_once_with(entry)
            read.assert_called_once_with(root / "package.json")
            for invalid in ([], {**raw, "version": "PRIVATE"}, {**raw, "name": "other"},
                            {**raw, "bin": {"pi-acp": "other.js"}}):
                read.return_value = json.dumps(invalid).encode()
                with self.assertRaises(Error) as caught:
                    verify()
                self.assertNotIn("PRIVATE", str(caught.exception))
            read.reset_mock()
            for invalid in ({"st_uid": 123}, {"st_size": 65537}, {"st_mode": stat.S_IFREG | 0o666},
                            {"st_mode": stat.S_IFLNK | 0o644}, {"st_mode": stat.S_IFIFO | 0o644}):
                lstat.return_value = SimpleNamespace(**(vars(info) | invalid))
                with self.assertRaises(Error):
                    verify()
            lstat.return_value = info
            check.return_value = root / "dist/other.js"
            with self.assertRaises(Error):
                verify()
            read.assert_not_called()
