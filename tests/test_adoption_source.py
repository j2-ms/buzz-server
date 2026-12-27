"""Synthetic standalone service, scoped startup summary and independent Pi review."""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from buzz_server import adoption_source as source
from buzz_server import cli, identity, inputs, release
from buzz_server.storage import atomic, read_json, write_json


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.agent, self.owner, self.allowed = "a1" * 32, "b2" * 32, "c3" * 32
        self.unit = "assistant.service"
        self.relay = "wss://SYNTHETIC-PRIVATE.example.test"
        self.state = self.root / "operator"
        self.output = self.root / "handoff"
        self.profile = self.root / "profile.json"
        self.config = self.root / "pi.json"
        self.prompt = self.root / "prompt"
        self.policy = {"mode": "allowlist", "allowlist": [self.allowed]}
        self.info = {"name": "Assistant", "about": "SYNTHETIC-PRIVATE profile", "avatar": ""}
        self.settings = {"relay_url": self.relay, "owner": self.owner, "profile": self.info,
                         "sender_policy": self.policy, "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"},
                         "provider": {"kind": "pi-managed"}, "prompt_file": str(self.prompt)}
        atomic(self.prompt, b"SYNTHETIC-PRIVATE approved instructions")
        write_json(self.config, self.settings)
        write_json(self.profile, self.info)
        self.sensitive = ["SYNTHETIC-PRIVATE", self.allowed, self.relay]
        self.offers = self.enterContext(patch.object(release, "before_command"))
        self.run = self.enterContext(patch.object(source.account_process, "run",
                                                 side_effect=AssertionError("Unexpected subprocess")))

    def call(self, action, *args, structured=True, ok=True):
        out, err = io.StringIO(), io.StringIO()
        argv = ["--state-dir", str(self.state), "adopt", action, "assistant", "--expect-identity", self.agent, *map(str, args)]
        if structured:
            argv.insert(0, "--json")
        with redirect_stdout(out), redirect_stderr(err):
            result = cli.main(argv)
        for private in self.sensitive:
            self.assertNotIn(private, out.getvalue() + err.getvalue())
        self.assertFalse(self.state.exists())
        self.offers.assert_not_called()
        self.assertEqual(result, 0 if ok else 1, err.getvalue())
        self.assertEqual((err if ok else out).getvalue(), "")
        message = (out if ok else err).getvalue()
        if not structured:
            return message
        response = json.loads(message)
        self.assertEqual(response["schema_version"], 1)
        self.assertEqual(response["operation"], "adopt")
        self.assertIs(response["ok"], ok)
        return response["data" if ok else "error"]

    def sample(self, **changes):
        return {"identity": self.agent, "owner": self.owner, "harness": "claude-code", "relay_url": self.relay,
                "sender_policy": self.policy, "subscription": source.SUBSCRIPTION,
                "grant": "absent", "grant_sha256": None,
                "session_policy": "channel", "memory_enabled": True, "invocation": "67" * 16, **changes}

    def host(self, *, proc=True):
        self.boot = "77" * 16
        self.executable = "/usr/bin/buzz-acp"
        self.manager = {"Id": self.unit, "LoadState": "loaded", "ActiveState": "active", "SubState": "running",
                        "MainPID": "231", "ExecMainPID": "231", "InvocationID": "55" * 16,
                        "ControlGroup": "/system.slice/" + self.unit, "ExecMainStartTimestampMonotonic": "101",
                        "NeedDaemonReload": "no"}
        self.declarations = {"Environment": "BUZZ_ACP_NO_MEMORY=true API_TOKEN=SYNTHETIC-PRIVATE",
                             "UnsetEnvironment": "BUZZ_ACP_NO_MEMORY"}
        self.argv = ["--respond-to=allowlist", "--respond-to-allowlist", self.allowed, "--agent-owner", self.owner,
                     "--agent-command", "/usr/bin/claude-agent-acp", "--relay-url", self.relay,
                     "--agent-args", "", "--system-prompt", "SYNTHETIC-PRIVATE instructions"]
        self.environ = b"BUZZ_PRIVATE_KEY=SYNTHETIC-PRIVATE\0SOME_TOKEN=SYNTHETIC-PRIVATE\0"
        self.access = True
        self.launch = (f"buzz-acp starting: relay={self.relay} pubkey={self.agent} agent_cmd=/usr/bin/claude-agent-acp "
                       " mcp_cmd= idle_timeout=60s max_turn=300s agents=1 heartbeat=0s subscribe=Mentions "
                       "dedup=Queue session_policy=channel meh=Steer ignore_self=true context_limit=12 "
                       "max_turns_per_session=0 presence=true typing=true memory=true model=(agent default) "
                       "permission_mode=dontAsk respond_to=allowlist(1)")
        self.entries = [self.entry(self.launch), self.entry("agent owner: " + self.owner)]
        self.enterContext(patch.object(source, "boot_id", return_value=self.boot))
        if proc:
            self.proc = self.enterContext(patch.object(source, "process", side_effect=self.process))
        self.run.side_effect = self.system

    def process(self, state, *, identify=None):
        self.assertEqual(state, self.manager)
        if identify is not None:
            identify(self.executable)
        return self.executable, source.options(self.argv, self.environ if self.access else None), self.access

    def entry(self, message, **changes):
        return {"_SYSTEMD_UNIT": self.unit, "_SYSTEMD_INVOCATION_ID": self.manager["InvocationID"],
                "_BOOT_ID": self.boot, "_PID": self.manager["MainPID"], "_EXE": self.executable,
                "__MONOTONIC_TIMESTAMP": "115",
                "MESSAGE": "2026-12-23T12:00:00.000Z  INFO buzz_acp: " + message, **changes}

    def system(self, argv, **options):
        self.assertEqual(options["env"], {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
        self.assertEqual(options["cwd"], "/")
        self.assertLessEqual(options["timeout"], 10)
        self.assertIn("--system", argv)
        self.assertIn("--no-pager", argv)
        if argv[0] == "/usr/bin/systemctl":
            self.assertEqual(argv[-2:], ["--", self.unit])
            self.assertIn("show", argv)
            state = self.declarations if "--property=Environment,UnsetEnvironment" in argv else self.manager
            output = "\n".join(f"{key}={value}" for key, value in state.items())
        else:
            self.assertEqual(argv[0], "/usr/bin/journalctl")
            for arg in ("--boot=0", "--lines=8", "_PID=231", "_EXE=" + self.executable,
                        "_SYSTEMD_UNIT=assistant.service", "_SYSTEMD_INVOCATION_ID=" + "55" * 16):
                self.assertIn(arg, argv)
            self.assertTrue(any(x.startswith("--grep=") and "relay observer enabled" in x for x in argv))
            self.assertFalse(any(self.agent in x or self.allowed in x or "SYNTHETIC-PRIVATE" in x for x in argv))
            output = "\n".join(json.dumps(row) for row in self.entries)
        return SimpleNamespace(stdout=output.encode(), returncode=0)

    def inspect(self, *args, **options):
        return self.call("inspect", "--unit", self.unit, *args, **options)

    def test_direct_proc_reader_checks_the_image_cgroup_and_nul_records_before_preparing(self):
        self.host(proc=False)
        executable = self.root / "buzz-acp"
        self.executable = str(executable)
        for row in self.entries:
            row["_EXE"] = self.executable
        body = b"synthetic bridge, never executed"
        package = {"version": "desktop-v0.5.30", "members": {"usr/bin/buzz-acp": ("buzz-acp", len(body))},
                   "member_sha256": {"buzz-acp": sha256(body).hexdigest()}}
        self.enterContext(patch.object(source.dependencies, "PACKAGES", (package,)))
        self.enterContext(patch.object(source, "PROC", self.root))
        proc = self.root / self.manager["MainPID"]
        proc.mkdir()
        (proc / "exe").symlink_to(executable)
        command = "\0".join([self.executable, *self.argv, ""]).encode()
        fixtures = {executable: body, proc / "cmdline": command, proc / "environ": self.environ,
                    proc / "cgroup": ("0::" + self.manager["ControlGroup"] + "\n").encode()}
        for path, contents in fixtures.items():
            atomic(path, contents)
        _, settings, complete = source.process(self.manager)
        self.assertTrue(complete)
        self.assertEqual(set(settings), {"agent-owner", "respond-to", "respond-to-allowlist", "agent-command", "relay-url"})
        self.assertEqual(self.inspect()["blocked"], [])
        for path, invalid in ((executable, b"!" + body[1:]), (executable, body[:-1]),
                              (proc / "cmdline", command[:-1]), (proc / "cmdline", command + b"--respond-to=anyone\0"),
                              (proc / "cgroup", b"0::/system.slice/neighbor.service\n"),
                              (proc / "environ", self.environ + b"BUZZ_ACP_MEMORY=true\0" * 2),
                              (proc / "environ", b"x" * 65536 + b"\0")):
            with self.subTest(path=path.name):
                atomic(path, invalid)
                self.inspect("--profile", self.profile, "--no-grant", "--prepare", self.output, ok=False)
                self.assertFalse(self.output.exists())
                atomic(path, fixtures[path])

    def test_reports_current_launch_separately_from_an_overridden_declaration(self):
        self.host()
        before = list(self.root.iterdir())
        checked = self.inspect()
        self.assertEqual(checked["blocked"], [])
        self.assertEqual(checked["subscription"], "mentions")
        self.assertEqual(checked["evidence"]["sender_keys"], "inferred")
        self.assertEqual(checked["evidence"]["memory_enabled"], "observed")
        self.assertEqual(checked["declarations"]["environment"], {"BUZZ_ACP_NO_MEMORY": "true"})
        self.assertEqual(checked["declarations"]["unset"], ["BUZZ_ACP_NO_MEMORY"])
        self.assertIs(checked["memory_enabled"], True)
        self.assertEqual(checked["sender_policy"], {"mode": "allowlist", "allowlist_count": 1})
        self.assertFalse(checked["source_checked"] or checked["signature_verified"])
        self.assertEqual(self.proc.call_count, 2)
        terminal = self.inspect(structured=False)
        for value in ("Claude Code", "Subscription", "mentions", "Auto memory", "UnsetEnvironment",
                      "same-owner agents", "Inferred", "Observed"):
            self.assertIn(value, terminal)
        self.assertEqual(before, list(self.root.iterdir()))

    def test_all_four_settings_prepare_the_existing_record_and_an_independent_review(self):
        self.host()
        for scope in ("channel", "thread"):
            for enabled in (False, True):
                with self.subTest(scope=scope, enabled=enabled):
                    self.output = self.root / (scope + str(enabled))
                    line = self.launch.replace("policy=channel", "policy=" + scope)
                    line = line.replace("memory=true", "memory=" + str(enabled).lower())
                    self.entries[0] = self.entry(line)
                    self.environ = f"BUZZ_ACP_SESSION_POLICY={scope}\0".encode()
                    if not enabled:
                        self.environ += b"BUZZ_ACP_NO_MEMORY=true\0"
                    result = self.inspect("--profile", self.profile, "--no-grant", "--prepare", self.output)
                    self.assertEqual(result["session_policy"], scope)
                    self.assertIs(result["memory_enabled"], enabled)
                    self.assertTrue(result["prepared"])
                    record = self.output / "source.json"
                    doc = read_json(record)
                    self.assertNotIn("memory_enabled", doc)
                    self.assertNotIn("session_policy", doc)
                    self.assertEqual(doc["sender_policy"], self.policy)
                    self.assertEqual(doc["owner"], self.owner)
                    self.assertEqual(self.inspect("--source", record)["check"], result["check"])
                    write_json(self.config, {**self.settings, "session_policy": scope, "memory_enabled": enabled})
                    self.assertTrue(self.compare(result["check"])["matched"])
                    self.inspect("--source", record, "--prepare", self.output, ok=False)
                    self.assertEqual(read_json(record), doc)

    def test_stale_changed_or_ambiguous_invocations_are_never_used(self):
        self.host()
        baseline = self.entries.copy()
        for fields in ({"_SYSTEMD_INVOCATION_ID": "ab" * 16}, {"_PID": "71"}, {"_SYSTEMD_UNIT": "neighbor.service"},
                       {"_EXE": "/other/buzz-acp"}, {"_BOOT_ID": "ef" * 16}, {"__MONOTONIC_TIMESTAMP": "75"},
                       {"MESSAGE": "SYNTHETIC-PRIVATE"}, {"MESSAGE": ["SYNTHETIC-PRIVATE"]}):
            self.entries = [{**baseline[0], **fields}, baseline[1]]
            self.inspect(ok=False)
        for rows in ([], baseline + baseline, [baseline[1]], [self.entry(self.launch.replace(self.agent, "a0" * 32))],
                     [self.entry(self.launch.replace("memory=true", "memory=false memory=true"))],
                     [self.entry(self.launch.replace("allowlist(1)", "allowlist(2)"))]):
            self.entries = rows
            self.inspect(ok=False)
        self.entries = baseline
        with patch.object(source, "current", side_effect=[self.manager, {**self.manager, "MainPID": "991"}]):
            self.inspect("--profile", self.profile, "--no-grant", "--prepare", self.output, ok=False)
        self.assertFalse(self.output.exists())

    def test_wrong_public_identity_stops_before_collecting_launch_or_unit_settings(self):
        self.host()
        self.entries[0] = self.entry(self.launch.replace(self.agent, "94" * 32))
        with patch.object(source, "options", side_effect=AssertionError), patch.object(
                source, "declarations", side_effect=AssertionError):
            self.assertIn("different Buzz identity", self.inspect(ok=False)["message"])

    def test_nondefault_summary_requires_corroboration_from_the_complete_launch(self):
        self.host()
        original = self.argv.copy()
        for option in ("--agent-owner", "--agent-command", "--relay-url", "--respond-to=allowlist"):
            with self.subTest(option=option):
                self.argv = original.copy()
                start = self.argv.index(option)
                del self.argv[start:start + (1 if "=" in option else 2)]
                self.inspect("--profile", self.profile, "--no-grant", "--prepare", self.output, ok=False)
        self.argv = original
        for change in ("memory=false", "session_policy=thread"):
            before = "memory=true" if change.startswith("memory") else "session_policy=channel"
            self.entries[0] = self.entry(self.launch.replace(before, change))
            self.inspect(ok=False)
        self.assertFalse(self.output.exists())

    def test_relay_observer_is_an_additional_subscription_even_with_mentions(self):
        self.host()
        self.declarations["Environment"] += " BUZZ_ACP_RELAY_OBSERVER=true"
        self.declarations["UnsetEnvironment"] += " BUZZ_ACP_RELAY_OBSERVER"
        self.environ += b"BUZZ_ACP_RELAY_OBSERVER=false\0"
        self.assertFalse(self.inspect()["blocked"])
        argv, env, records = self.argv, self.environ, self.entries
        for via in ("flag", "environment", "journal"):
            with self.subTest(via=via):
                self.argv = argv + (["--relay-observer"] if via == "flag" else [])
                self.environ = env.replace(b"false", b"true") if via == "environment" else env
                self.entries = records + ([self.entry("relay observer enabled")] if via == "journal" else [])
                result = self.inspect()
                self.assertEqual(result["subscription"], "mentions")
                self.assertEqual(result["extra_rules"], ["relay-observer"])
                self.assertEqual(result["evidence"]["subscription"], "unsupported")
                self.assertIn("relay-observer", self.inspect(structured=False))
                self.inspect("--profile", self.profile, "--no-grant", "--prepare", self.output, ok=False)
        self.assertFalse(self.output.exists())

    def test_unknown_or_unsupported_values_block_preparation_without_implying_defaults(self):
        self.host()
        self.access = False
        info = self.inspect()
        self.assertEqual(info["evidence"]["subscription"], "unknown")
        self.assertIn("launch environment", info["next"])
        self.inspect("--profile", self.profile, "--no-grant", "--prepare", self.output, ok=False)
        self.access = True
        self.entries.pop()
        self.assertIn("owner", self.inspect()["blocked"])
        self.entries.append(self.entry("agent owner: " + self.owner))
        for flag in ("--channels=private", "--kinds=1", "--no-mention-filter"):
            self.argv.append(flag)
            info = self.inspect()
            self.assertEqual(info["evidence"]["subscription"], "unsupported")
            self.assertEqual(info["extra_rules"], [flag[2:].split("=")[0]])
            self.argv.pop()
        self.entries[0] = self.entry(self.launch + " allowed_respond_to=[allowlist,owner-only]")
        self.assertIn("allowed_respond_to", self.inspect()["blocked"])
        self.inspect("--profile", self.profile, "--no-grant", "--prepare", self.output, ok=False)
        for variant in ("All", "Config"):
            self.entries[0] = self.entry(self.launch.replace("Mentions", variant))
            self.argv.append("--subscribe=" + variant.lower())
            self.assertIn("subscription", self.inspect()["blocked"])
            self.inspect("--profile", self.profile, "--no-grant", "--prepare", self.output, ok=False)
            self.argv.pop()
        self.entries[0] = self.entry(self.launch)
        self.argv.remove("--respond-to-allowlist")
        self.argv.remove(self.allowed)
        self.assertIn("sender_keys", self.inspect()["blocked"])
        self.argv[0] = "--respond-to=anyone"
        self.inspect(ok=False)
        self.assertFalse(self.output.exists())

    def test_never_accept_different_sender_or_expose_rejected_input(self):
        self.host()
        checked = self.inspect("--profile", self.profile, "--no-grant", "--prepare", self.output)
        record = read_json(self.output / "source.json")
        altered = self.root / "other.json"
        for change in ({"sender_policy": {"mode": "allowlist", "allowlist": ["7d" * 32]}},
                       {"extra": "SYNTHETIC-PRIVATE"}, {"version": True}, {"owner_auth": ["SYNTHETIC-PRIVATE"]}):
            write_json(altered, {**record, **change})
            self.inspect("--source", altered, ok=False)
            self.inspect("--source", altered, structured=False, ok=False)
        self.assertTrue(self.compare(checked["check"])["matched"])
        self.argv.append("--no-memory")
        self.inspect(ok=False)

    def test_grant_presence_is_never_treated_as_signature_evidence(self):
        self.host()
        self.entries.append(self.entry("owner resolved from BUZZ_AUTH_TAG: " + self.owner))
        bogus = ["auth", self.owner, "", "dd" * 64]
        self.sensitive.append(bogus[-1])
        self.environ += b"BUZZ_AUTH_TAG=" + json.dumps(bogus).encode() + b"\0"
        data = self.inspect()
        self.assertEqual(data["grant_metadata"], "full")
        self.assertFalse(data["signature_verified"])
        grant = self.root / "grant"
        write_json(grant, bogus)
        self.inspect("--profile", self.profile, "--grant", grant, "--prepare", self.output, ok=False)
        self.inspect("--profile", self.profile, "--no-grant", "--prepare", self.output, ok=False)
        self.environ = b"BUZZ_AUTH_TAG=SYNTHETIC-PRIVATE\0"
        self.assertIn("grant", self.inspect()["blocked"])
        self.entries.append(self.entry("BUZZ_AUTH_TAG verification failed: SYNTHETIC-PRIVATE"))
        self.inspect(ok=False)
        self.assertFalse(self.output.exists())

    def test_only_identical_grant_resolutions_are_repeatable(self):
        self.host()
        tag = ["auth", self.owner, "", "ab" * 64]
        self.sensitive.append(tag[3])
        self.environ += b"BUZZ_AUTH_TAG=" + json.dumps(tag).encode() + b"\0"
        grant = self.entry(source.GRANT + self.owner)
        self.entries.extend((grant, {**grant, "__MONOTONIC_TIMESTAMP": "122"}))
        data = self.inspect()
        self.assertEqual(data["grant_metadata"], "full")
        self.assertFalse(data["signature_verified"])
        for conflict in (grant, self.entry(source.GRANT + "37" * 32), self.entries[0], self.entries[1],
                         self.entry(source.NO_OWNER), self.entry(source.NO_OWNER + " SYNTHETIC-PRIVATE")):
            self.entries.append(conflict)
            self.inspect(ok=False)
            self.entries.pop()

    def test_new_conflicting_startup_record_during_review_prevents_publication(self):
        self.host()
        read = source.private_json

        def changed(path):
            self.entries.append(self.entry(self.launch.replace("memory=true", "memory=false")))
            return read(path)

        with patch.object(source, "private_json", side_effect=changed):
            self.inspect("--profile", self.profile, "--no-grant", "--prepare", self.output, ok=False)
        self.assertFalse(self.output.exists())

    def test_interrupted_source_preparation_can_recheck_the_published_pair(self):
        self.host()
        args = ("--profile", self.profile, "--no-grant", "--prepare", self.output)
        with patch.object(source.files, "write_tree", side_effect=KeyboardInterrupt):
            self.assertEqual(self.inspect(*args, ok=False)["code"], "interrupted")
        self.assertFalse(self.output.exists())
        publish = source.publish

        def lost_ack(*params):
            publish(*params)
            raise KeyboardInterrupt

        with patch.object(source, "publish", side_effect=lost_ack):
            self.assertIn("adopt inspect --source", self.inspect(*args, structured=False, ok=False))
        result = self.inspect("--source", self.output / "source.json")
        self.assertEqual(result["check"], sha256((self.output / "review.json").read_bytes()).hexdigest())
        self.inspect(*args, ok=False)

    def test_bad_unit_or_identity_never_reaches_a_subprocess(self):
        for value in ("*.service", "../agent.service", "agent.service\n", "worker@.service", "worker.timer",
                      "buzz-server-account-fixture.service"):
            self.call("inspect", "--unit", value, ok=False)
        self.agent = "SYNTHETIC-PRIVATE"
        self.inspect(ok=False)
        self.run.assert_not_called()

    def seed(self, **changes):
        launch = self.sample(**changes)
        args = SimpleNamespace(source=None, profile=self.profile, grant=None, no_grant=True)
        original = source.prepare_record(args, launch)
        note = source.review("assistant", original, launch)
        source.publish(self.output, original, note)
        return source.fingerprint(note)

    def compare(self, check, *, file="review.json", **options):
        return self.call("compare", "--config", self.config, "--source", self.output / file,
                         "--check", check, **options)

    def test_review_checks_exact_private_values_without_exposing_them(self):
        check = self.seed()
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o700)
        self.assertEqual({p.name for p in self.output.iterdir()}, {"source.json", "review.json"})
        for path in self.output.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        note = (self.output / "review.json").read_text()
        for private in self.sensitive:
            self.assertNotIn(private, note)
        self.assertEqual(read_json(self.output / "source.json")["sender_policy"], self.policy)
        match = self.compare(check)
        self.assertTrue(match["matched"])
        self.assertFalse(match["key_checked"] or match["signature_verified"])
        self.assertIn("adopt preview", self.compare(check, structured=False))
        for field, value in (("profile", {**self.info, "about": "different"}),
                             ("relay_url", "wss://alternate.example.test"), ("owner", "22" * 32),
                             ("sender_policy", {"mode": "allowlist", "allowlist": ["61" * 32]}),
                             ("session_policy", "thread"), ("memory_enabled", False)):
            write_json(self.config, {**self.settings, field: value})
            error = self.compare(check, ok=False)
            self.assertEqual(error["code"], "adoption_mismatch")
            self.assertIn(field, error["message"])
        self.run.assert_not_called()

    def test_comparison_checks_review_and_independent_local_approval_separately(self):
        review = self.seed()
        settings = {**self.settings, "session_policy": "channel", "memory_enabled": True}
        settings.pop("prompt_file")
        doc = inputs.validate({"version": 1, "id": "assistant", "purpose": "adopt",
                               "origin": {"kind": "local", "files": 1, "additions": 0},
                               "defaults": [], "config": settings, "prompt": self.prompt.read_text()})
        target = self.root / "approved"
        inputs.publish(doc, target)
        local = inputs.checksum(inputs.encode(doc))
        other = "ab" * 32
        for original, approval, ok in ((review, local, True), (other, local, False), (review, other, False)):
            self.call("compare", "--config", target / "pi.json", "--source", self.output / "review.json",
                      "--check", original, "--inputs-check", approval, ok=ok)
        self.call("compare", "--config", self.config, "--source", self.output / "review.json",
                  "--check", review, "--inputs-check", local, ok=False)
        self.run.assert_not_called()

    def test_rejects_links_tampered_review_unapproved_files_and_ambiguous_json(self):
        check = self.seed()
        self.compare("00" * 32, ok=False)
        file = self.output / "review.json"
        self.compare(sha256((self.output / "source.json").read_bytes()).hexdigest(), file="source.json", ok=False)
        original = file.read_bytes()
        for raw in (original + b"\n", b'{"id":"assistant",' + original[1:],
                    b'{"leak":"SYNTHETIC-PRIVATE",' + original[1:],
                    original.replace(self.agent.encode(), b"5e" * 32)):
            atomic(file, raw)
            self.compare(check, ok=False)
            self.compare(sha256(raw).hexdigest(), ok=False)
        atomic(file, original)
        file.chmod(0o644)
        self.compare(check, ok=False)
        file.chmod(0o600)
        file.rename(self.root / "other")
        file.symlink_to(self.root / "other")
        self.compare(check, ok=False)
        self.run.assert_not_called()

    def test_real_private_grant_is_verified_only_from_approved_bytes(self):
        secret, owner = identity.generate()
        signature = identity.schnorr_sign(secret, identity.owner_digest(self.agent, "")).hex()
        self.sensitive.extend((secret, signature))
        tag = ["auth", owner, "", signature]
        grant = self.root / "tag"
        write_json(grant, tag)
        self.owner = owner
        self.host()
        # The pinned bridge resolves a valid grant even without --agent-owner.
        self.argv.remove("--agent-owner")
        self.argv.remove(owner)
        self.entries.append(self.entry("owner resolved from BUZZ_AUTH_TAG: " + owner))
        self.environ += b"BUZZ_AUTH_TAG=" + json.dumps(tag).encode() + b"\0"
        data = self.inspect("--profile", self.profile, "--grant", grant, "--prepare", self.output)
        self.assertTrue(data["signature_verified"])
        self.assertNotIn(signature, (self.output / "review.json").read_text())
        self.assertEqual(read_json(self.output / "source.json")["owner_auth"], tag)
        write_json(self.config, {**self.settings, "owner": owner})
        self.run.reset_mock()
        result = self.compare(data["check"])
        self.assertTrue(result["full_grant"])
        self.assertFalse(result["signature_verified"])
        self.run.assert_not_called()
        for bad in (None, tag[:-1] + ["00" * 64], ["auth", owner, "kind=0", signature]):
            write_json(grant, bad)
            self.inspect("--profile", self.profile, "--grant", grant, ok=False)
