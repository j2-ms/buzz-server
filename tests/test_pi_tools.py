"""Offline Pi preparation. Synthetic files and an unprivileged substitute for sudo."""
import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from buzz_server import account_process, cli, dependencies, pi, pi_tools as tools, runtime, terminal
from buzz_server.errors import Error


def archive(entries, mode="w:gz"):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode=mode) as tar:
        for name, value, *kind in entries:
            member = tarfile.TarInfo(name)
            member.mode = 0o6777
            member.uid = 1234
            if not kind:
                member.size = len(value)
                tar.addfile(member, io.BytesIO(value))
            else:
                member.type, = kind
                member.linkname = "../other"
                tar.addfile(member)
    return data.getvalue()


def pin(name, data):
    return name, "1.2.3", len(data), base64.b64encode(hashlib.sha512(data).digest()).decode()


class ArchiveTests(unittest.TestCase):
    def test_rejects_links_traversal_ambiguous_files_and_unpinned_nested_modules(self):
        for entry in (("elsewhere/a", b"x"), ("package//abs", b"x"), ("package/../a", b"x"),
                      ("package/package.json", b"duplicate"), ("package/node_modules/a", b"x"),
                      ("package/a", None, tarfile.SYMTYPE), ("package/a", None, tarfile.LNKTYPE),
                      ("package/a", None, tarfile.FIFOTYPE), ("package/a", None, tarfile.CHRTYPE)):
            data = archive([("package/package.json", b"{}"), entry])
            with (self.subTest(entry=entry), tarfile.open(fileobj=io.BytesIO(), mode="w") as output,
                  self.assertRaises(Error)):
                tools.Bundle(output).package(pin("fixture", data), data)

    def test_canonical_package_size_and_integrity_precede_parsing(self):
        data = archive([("package/package.json", b"{}")])
        for broken in (data[:-1], data + b"x", b"x" * len(data)):
            with patch.object(tarfile, "open") as parse, self.assertRaises(Error):
                tools.Bundle(None).package(pin("fixture", data), broken)
            parse.assert_not_called()

    def test_fixed_tls_direct_download_cap_redirect_refusal_and_keepalive(self):
        response = Mock(status=200)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = b"hello"
        client = Mock()
        client.getresponse.side_effect = [tools.http.client.RemoteDisconnected(), response, response]
        with (patch.object(tools.http.client, "HTTPSConnection", return_value=client) as connect,
              patch.object(tools.ssl, "SSLContext") as tls, self.assertRaises(Error) as caught):
            with tools.downloads() as get:
                self.assertEqual(get("nodejs.org", "/a", 5), b"hello")
                response.read.assert_called_once_with(6)
                response.status = 302
                get("nodejs.org", "/b", 5)
        self.assertEqual(caught.exception.code, "pi_download_failed")
        tls.return_value.load_verify_locations.assert_called_once_with(cafile="/etc/ssl/certs/ca-certificates.crt")
        connect.assert_called_once_with("nodejs.org", timeout=15, context=tls.return_value)
        self.assertEqual(client.request.call_count, 3)

    def test_directory_trust_includes_all_ancestors_and_rejects_symlinks(self):
        for mode, uid in ((stat.S_IFLNK | 0o755, 0), (stat.S_IFDIR | 0o775, 0), (stat.S_IFDIR | 0o755, 1)):
            with (patch.object(Path, "lstat", return_value=SimpleNamespace(st_mode=mode, st_uid=uid)),
                  self.assertRaises(Error)):
                tools.trusted(Path("/usr/local/bin"))


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="buzz-pi-tools-")))
        for name in ("LIB", "BIN", "SYSTEM"):
            path = self.root / name
            path.mkdir()
            self.enterContext(patch.object(tools, name, path))
        for name in ("sudo", "mkdir", "tar", "mv", "ln", "rm"):
            path = tools.SYSTEM / name
            path.touch(0o755)
            path.chmod(0o755)
        self.enterContext(patch.object(dependencies, "supported"))
        self.enterContext(patch.object(tools, "trusted", side_effect=lambda p: self.assertTrue(p.is_relative_to(self.root))))
        verify = tools.verify_tree
        self.enterContext(patch.object(tools, "verify_tree", side_effect=lambda p, k: verify(p, k, uid=os.getuid())))
        check = tools.check_entries
        self.enterContext(patch.object(tools, "check_entries", side_effect=lambda p, k: check(p, k, uid=os.getuid())))
        self.probe = self.enterContext(patch.object(runtime, "read_node_version", return_value=(24, 24, 0)))
        self.interactive = self.enterContext(patch.object(terminal, "interactive", return_value=True))
        self.confirm = self.enterContext(patch.object(terminal, "confirm", return_value=True))
        self.say = self.enterContext(patch.object(terminal, "say"))
        self.enterContext(patch.object(terminal, "progress"))
        self.installed = self.enterContext(patch.object(pi, "installed", side_effect=self.installed_version))
        self.calls = []
        self.run = self.enterContext(patch.object(account_process, "run", side_effect=self.authorized_tool))

        node = archive([(tools.NODE_NAME + "/bin/node", b"node"), (tools.NODE_NAME + "/LICENSE", b"legal")], "w:xz")
        self.enterContext(patch.object(tools, "NODE_BYTES", len(node)))
        self.enterContext(patch.object(tools, "NODE_SHA256", hashlib.sha256(node).hexdigest()))
        self.sources = {tools.NODE_PATH: node}
        self.pins = []
        for launcher, package, entry, version in pi.PACKAGES.values():
            manifest = {"name": package, "version": version, "bin": {Path(launcher).name: entry}}
            body = archive([("package/package.json", json.dumps(manifest).encode()), ("package/" + entry, b"executable"),
                            ("package/dist/helper.js", b"dependency")])
            self.pins.append(pin(package, body))
            self.sources[tools.npm_path(package, "1.2.3")] = body
        self.enterContext(patch.object(tools, "PACKAGES", self.pins))
        self.fetch = Mock(side_effect=lambda host, path, size: self.sources[path])
        self.network = self.enterContext(patch.object(tools, "downloads", side_effect=lambda: contextlib.nullcontext(self.fetch)))
        self.hashes = {}
        for kind in tools.SOURCE:
            self.refresh(kind)
        self.fetch.reset_mock()
        self.enterContext(patch.object(tools, "HASHES", self.hashes))

    def refresh(self, kind):
        stream = io.BytesIO()
        tree = tools.assemble(kind, stream, self.fetch, self.pins)
        self.hashes[kind] = (tools.archive_hash(stream), tree)

    def installed_version(self, name):
        for path in tools.locations(name)[:2 if name == "node" else 1]:
            if path.exists():
                return tools.NODE if name == "node" else pi.PACKAGES[name][3]
        raise Error("prerequisite_missing", "PRIVATE")

    def authorized_tool(self, argv, *, stdin, env, cwd, umask, capture_output, timeout):
        self.assertEqual(argv[0], "/usr/bin/sudo")
        self.assertEqual(env, {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
        self.assertEqual((cwd, umask), ("/", 0o077))
        if argv[1:] == ["--validate"]:
            self.calls.append("authorize")
            return SimpleNamespace(returncode=0)
        self.assertEqual(argv[1:3], ["--non-interactive", "--"])
        command = argv[3:]
        name = Path(command[0]).name
        self.calls.append(name)
        self.assertIn(name, ("mkdir", "mv", "tar", "ln", "rm"))
        self.assertEqual(command[0], "/usr/bin/" + name)
        for path in command[1:]:
            if path.startswith("/"):
                self.assertTrue(Path(path).resolve().is_relative_to(self.root))
        if name == "tar":
            # Even the operator cannot modify input after verification.
            with self.assertRaises(PermissionError):
                os.write(stdin.fileno(), b"changed")
        else:
            self.assertEqual(stdin, subprocess.DEVNULL)
        # Run only the fixed system utilities in the private fixture as ourselves.
        self.assertNotEqual(os.getuid(), 0)
        return subprocess.run(command, cwd="/", env=env, umask=umask, stdin=stdin, capture_output=True, timeout=5)

    def test_installs_once_reuses_and_detects_changed_dependency(self):
        self.assertTrue(tools.prepare(verbose=True))
        self.assertEqual(self.calls, ["authorize", "mkdir", "tar", "mv", "mkdir", "tar", "mv", "ln", "ln", "ln"])
        self.assertTrue(tools.inspect()["ready"])
        self.assertIn("registry.npmjs.org", str(self.say.call_args_list))
        self.assertIn("nodejs.org", str(self.say.call_args_list))
        self.calls.clear()
        self.assertTrue(tools.prepare())
        self.network.assert_called_once()
        self.confirm.assert_called_once()
        self.assertEqual(self.calls, [])
        helper = tools.root_for("pi") / "node_modules/pi-acp/dist/helper.js"
        helper.write_bytes(b"tampered")
        with self.assertRaises(Error) as caught:
            tools.prepare()
        self.assertIn("administrator", str(caught.exception))
        self.assertEqual(self.calls, [])

    def test_does_not_download_replace_or_shadow_an_existing_node(self):
        node = tools.SYSTEM / "node"
        node.write_text("existing")
        self.assertEqual(tools.inspect()["checks"]["node"], {"status": "ready", "path": str(node)})
        self.assertTrue(tools.prepare())
        self.assertEqual(node.read_text(), "existing")
        self.assertFalse((tools.BIN / "node").exists())
        self.assertEqual({c.args[0] for c in self.fetch.call_args_list}, {"registry.npmjs.org"})
        self.assertFalse(tools.root_for("node").exists())
        self.probe.assert_not_called()

    def test_shadowed_node_is_neither_probed_nor_automatically_promoted(self):
        local, system = tools.locations("node")
        for path in (local, system):
            path.touch()
            path.chmod(0o755)
        self.installed.side_effect = Error("prerequisite_missing", "PRIVATE")
        with patch.object(runtime, "check_system_tool", return_value=local) as trust:
            report = tools.inspect()
            trust.assert_called_once_with(str(local))
            self.installed.assert_called_once_with("node")
            self.assertEqual(report["checks"]["node"],
                             {"status": "incompatible", "path": str(local), "shadows": str(system)})
            impact = {"pi_workers": ["scout"], "possible_node_workers": ["robin"], "complete": False}
            with patch("buzz_server.fleet.pi_impact", return_value=impact), self.assertRaises(Error) as caught:
                tools.prepare(state_dir=local.parent)
        message = str(caught.exception)
        for text in (str(local), str(system), "takes precedence", "22.19.0", "scout", "robin", "buzz-server fleet"):
            self.assertIn(text, message)
        self.assertNotIn("PRIVATE", message)
        self.assertNotIn(tools.NODE, message)
        self.confirm.assert_not_called()
        self.network.assert_not_called()
        self.run.assert_not_called()
        self.probe.assert_not_called()

        self.installed.side_effect = self.installed_version
        report = tools.inspect()
        self.assertEqual(report["checks"]["node"],
                         {"status": "ready", "path": str(local), "shadows": str(system)})
        self.assertEqual(report["blocked"], [])
        self.assertNotIn(str(system), tools.describe(report))
        self.assertIn(f"{system} (not checked)", tools.describe(report, verbose=True))

    def test_unsafe_inaccessible_and_would_hide_are_distinct_blockers(self):
        node, _ = tools.locations("node")
        node.touch()
        node.chmod(0o755)
        (tools.BIN / "pi").symlink_to(self.root / "gone")
        adapter, other = tools.locations("pi_acp")
        other.write_text("existing")
        self.installed.side_effect = Error("prerequisite_missing", "PRIVATE")
        with patch.object(runtime, "check_system_tool", side_effect=Error("prerequisite_missing", "PRIVATE")):
            report = tools.inspect()
            with self.assertRaises(Error) as caught:
                tools.prepare()
        self.assertEqual(report["checks"]["node"]["status"], "unsafe")
        self.assertEqual(report["checks"]["pi"]["status"], "inaccessible")
        self.assertEqual(report["checks"]["pi_acp"],
                         {"status": "conflict", "path": str(adapter), "would_shadow": str(other)})
        message = str(caught.exception)
        for text in ("root ownership", "link target", "would hide", str(adapter), str(other)):
            self.assertIn(text, message)
        self.assertNotIn("PRIVATE", message)
        self.confirm.assert_not_called()
        self.network.assert_not_called()
        self.run.assert_not_called()

    def test_package_mismatch_permissions_and_unsafe_metadata_are_reported_without_its_contents(self):
        target = self.root / "dist/index.js"
        target.parent.mkdir()
        target.touch()
        (tools.BIN / "pi-acp").symlink_to(target)
        manifest = self.root / "package.json"
        manifest.write_text(json.dumps({"name": "pi-acp", "version": "PRIVATE",
                                        "bin": {"pi-acp": "dist/index.js"}}))
        manifest.chmod(0o644)
        self.installed.side_effect = lambda name: pi.manifest_version(target, *pi.PACKAGES[name], uid=os.getuid())
        report = tools.inspect()
        self.assertEqual(report["checks"]["pi_acp"]["status"], "incompatible")
        self.assertIn("pi-acp@0.0.36", tools.describe(report))
        self.assertNotIn("PRIVATE", json.dumps(report))
        with patch.object(Path, "read_bytes", side_effect=PermissionError("PRIVATE")):
            report = tools.inspect()
        self.assertEqual(report["checks"]["pi_acp"]["status"], "inaccessible")
        self.assertNotIn("PRIVATE", json.dumps(report))
        manifest.chmod(0o666)
        with patch.object(Path, "read_bytes") as read:
            report = tools.inspect()
        self.assertEqual(report["checks"]["pi_acp"]["status"], "unsafe")
        read.assert_not_called()
        self.network.assert_not_called()
        self.run.assert_not_called()

    def test_noexec_stops_all_links_and_rechecks_reused_tree(self):
        blocked = tools.root_for("pi") / tools.ENTRIES["pi_acp"][1]
        access = os.access
        with patch.object(os, "access", side_effect=lambda p, m: False if p == blocked else access(p, m)):
            for _ in range(2):
                with self.assertRaises(Error) as caught:
                    tools.prepare()
                self.assertEqual(caught.exception.code, "pi_tools_unusable")
                self.assertNotIn("ln", self.calls)
                self.assertEqual(list(tools.BIN.iterdir()), [])
        self.assertTrue(tools.prepare())
        self.network.assert_called_once()

    def test_unused_damaged_trees_do_not_invalidate_independent_tools_or_get_reused(self):
        for kind in tools.SOURCE:
            tools.root_for(kind).mkdir()
        for name in tools.ENTRIES:
            local, system = tools.locations(name)
            path = system if name == "node" else local
            path.touch()
            path.chmod(0o755)
        self.assertTrue(tools.inspect()["ready"])
        self.assertTrue(tools.prepare())
        (tools.BIN / "pi").unlink()
        report = tools.inspect()
        self.assertFalse(report["ready"])
        self.assertEqual(report["checks"]["pi"]["status"], "missing")
        self.assertIn(str(tools.root_for("pi")), tools.describe(report))
        with self.assertRaises(Error):
            tools.prepare()
        (tools.BIN / "pi").symlink_to(tools.root_for("pi") / tools.ENTRIES["pi"][1])
        self.assertEqual(tools.inspect()["checks"]["pi"]["status"], "unverified")
        self.confirm.assert_not_called()
        self.network.assert_not_called()
        self.run.assert_not_called()

    def test_wrong_node_version_never_links_a_partial_set(self):
        self.probe.return_value = (24, 23, 0)
        with self.assertRaises(Error):
            tools.prepare()
        self.probe.assert_called_once_with(tools.root_for("node") / "bin/node")
        self.assertNotIn("ln", self.calls)

    def test_matching_hashes_cannot_bypass_either_manifest_check(self):
        body = archive([("package/package.json", b"{}"), ("package/dist/index.js", b"executable")])
        self.pins[-1] = pin("pi-acp", body)
        self.sources[tools.npm_path("pi-acp", "1.2.3")] = body
        self.refresh("pi")
        with patch.object(pi, "manifest_version", wraps=pi.manifest_version) as check, self.assertRaises(Error):
            tools.prepare()
        self.assertEqual([call.args[1] for call in check.call_args_list], [p[0] for p in pi.PACKAGES.values()])
        self.assertNotIn("ln", self.calls)

    def test_other_release_stays_managed_even_when_manifests_and_versions_match(self):
        self.assertTrue(tools.prepare())
        old_node = tools.root_for("node") / "bin/node"
        old_pi = tools.root_for("pi") / tools.ENTRIES["pi"][1]
        (tools.BIN / "node").unlink()
        (tools.SYSTEM / "node").symlink_to(old_node)
        (tools.BIN / "pi").unlink()
        (tools.BIN / "pi").symlink_to(os.path.relpath(old_pi, tools.BIN))
        # Keep exactly the same nominal versions, but change the current pins.
        for kind in self.hashes:
            self.hashes[kind] = ("0" * 64, "1" * 64)
        self.calls.clear()
        self.installed.reset_mock()
        self.probe.reset_mock()
        report = tools.inspect()
        self.assertFalse(report["ready"])
        self.assertEqual(report["found"], {})
        self.assertEqual(len(report["blocked"]), 3)
        self.assertEqual({check["status"] for check in report["checks"].values()}, {"unverified"})
        self.assertIn("cannot verify", tools.describe(report))
        with self.assertRaises(Error):
            tools.prepare()
        self.installed.assert_not_called()
        self.probe.assert_not_called()
        self.assertFalse(self.calls)
        self.network.assert_called_once()

    def test_concurrent_destination_is_never_replaced_or_removed(self):
        destination = tools.root_for("node")

        def race(argv, **kwargs):
            if argv[3:4] == ["/usr/bin/mv"]:
                destination.mkdir()
                (destination / "other").write_text("retained")
            return self.authorized_tool(argv, **kwargs)

        self.run.side_effect = race
        with self.assertRaises(Error):
            tools.prepare()
        self.assertEqual((destination / "other").read_text(), "retained")
        self.assertEqual(list(tools.LIB.iterdir()), [destination])
        self.assertNotIn("ln", self.calls)

    def test_rerun_after_interrupted_linking_only_adds_missing_links(self):
        def interrupt(argv, **kwargs):
            if argv[-1] == str(tools.BIN / "pi"):
                raise KeyboardInterrupt()
            return self.authorized_tool(argv, **kwargs)

        self.run.side_effect = interrupt
        with self.assertRaises(KeyboardInterrupt):
            tools.prepare()
        first = (tools.BIN / "node").lstat()
        self.calls.clear()
        self.run.side_effect = self.authorized_tool
        self.assertTrue(tools.prepare())
        self.assertEqual(self.calls, ["authorize", "ln", "ln"])
        self.assertTrue(os.path.samestat(first, (tools.BIN / "node").lstat()))
        self.network.assert_called_once()

    def test_conflicts_block_everything_and_include_all_checks(self):
        (tools.SYSTEM / "node").symlink_to(self.root / "gone")
        (tools.BIN / "pi").symlink_to(self.root / "gone")
        with self.assertRaises(Error) as caught:
            tools.prepare()
        message = str(caught.exception)
        for text in ("Node.js", "Pi 1.10.0", "pi-acp", "administrator", "buzz-server prepare"):
            self.assertIn(text, message)
        self.assertNotIn("PRIVATE", message)
        self.confirm.assert_not_called()
        self.network.assert_not_called()
        self.assertEqual(self.calls, [])

    def test_decline_redirected_and_structured_inspection_do_not_touch_host(self):
        impact = {"pi_workers": ["scout", "robin"], "possible_node_workers": [], "complete": True}
        self.confirm.side_effect = lambda *_: self.assertIn("scout, robin", self.say.call_args_list[0].args[0]) or False
        with patch("buzz_server.fleet.pi_impact", return_value=impact):
            self.assertFalse(tools.prepare(state_dir=tools.BIN))
        self.confirm.side_effect = None
        self.confirm.return_value = False
        self.confirm.reset_mock()
        for args in (["--json", "prepare"], ["prepare"]):
            self.interactive.return_value = "--json" in args
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(["--state-dir", str(self.root / "fresh"), *args]), 0, err.getvalue())
            if "--json" in args:
                result = json.loads(out.getvalue())
                self.assertTrue(result["ok"])
                self.assertFalse(result["data"]["ready"])
                self.assertFalse(result["data"]["impact"]["complete"])
                self.assertTrue(result["data"]["impact"]["state_missing"])
                self.assertEqual(len(result["data"]["missing"]), 3)
                self.assertEqual(result["data"]["checks"], {
                    name: {"status": "missing", "path": str(tools.locations(name)[0])} for name in tools.ENTRIES
                })
            self.assertEqual(err.getvalue(), "")
        self.confirm.assert_not_called()
        self.assertFalse((self.root / "fresh").exists())
        self.network.assert_not_called()
        self.run.assert_not_called()
        self.assertEqual(list(tools.BIN.iterdir()), [])

    def test_rechecks_host_after_consent(self):
        self.confirm.side_effect = lambda *_: (tools.SYSTEM / "node").touch() or True
        with self.assertRaises(Error) as caught:
            tools.prepare()
        self.assertEqual(caught.exception.code, "pi_tools_changed")
        self.assertEqual(self.calls, ["authorize"])
        self.assertEqual(list(tools.BIN.iterdir()), [])

    def test_digest_mismatch_blocks_every_change_before_sudo(self):
        self.hashes["pi"] = ("0" * 64, self.hashes["pi"][1])
        with self.assertRaises(Error):
            tools.prepare()
        self.assertEqual(self.calls, [])
        self.assertEqual(list(tools.LIB.iterdir()), [])

    def test_publication_rejects_unsealed_input_and_unapproved_tools(self):
        with os.fdopen(os.memfd_create("fixture", os.MFD_ALLOW_SEALING), "w+b") as stream:
            tools.assemble("node", stream, self.fetch, tools.PACKAGES)
            self.assertEqual(tools.archive_hash(stream), tools.HASHES["node"][0])
            with self.assertRaises(Error):
                tools.publish("node", stream)
            with self.assertRaises(Error):
                tools._sudo("/usr/bin/ln", stdin=stream)
        with self.assertRaises(Error):
            tools._sudo("/usr/bin/python3")
        self.run.assert_not_called()

    def test_failed_host_authorization_keeps_reviewed_tools_unpublished(self):
        self.run.return_value = SimpleNamespace(returncode=1)
        self.run.side_effect = None
        with self.assertRaises(Error) as caught:
            tools.prepare()
        self.assertEqual(caught.exception.code, "pi_install_failed")
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[0], ["/usr/bin/sudo", "--validate"])
        self.assertFalse(list(tools.BIN.iterdir()))
        self.assertFalse(list(tools.LIB.iterdir()))

    def test_partial_extraction_never_becomes_a_launcher(self):
        def incomplete(argv, **kwargs):
            result = self.authorized_tool(argv, **kwargs)
            if argv[3:4] == ["/usr/bin/tar"]:
                (Path(argv[-1]) / "unexpected").symlink_to(self.root / "outside")
            return result

        self.run.side_effect = incomplete
        with self.assertRaises(Error):
            tools.prepare()
        self.assertEqual(self.calls, ["authorize", "mkdir", "tar", "rm"])
        self.assertFalse(list(tools.BIN.iterdir()))
        self.assertFalse(list(tools.LIB.iterdir()))
