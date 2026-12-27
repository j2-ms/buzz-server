"""Execute target file operations only in synthetic private directories."""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from buzz_server import worker_payload
from buzz_server.identity import public
from buzz_server.storage import Store, atomic


class TargetFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="buzz-target-files-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "home"
        self.home.mkdir(mode=0o700)
        self.data = self.home / ".local/share/buzz-server-managed/fixture/assistant"
        self.binding = {"version": 1, "id": "assistant", "account": "synthetic",
                        "uid": os.getuid(), "gid": os.getgid(), "home": str(self.home),
                        "data": str(self.data), "service": "buzz-server-account-fixture-assistant.service"}
        script = (b"#!/usr/bin/python3\nprint('--system-prompt-file --agent-command --agent-args --model "
                  b"--permission-mode --respond-to --session-title --config --respond-to-allowlist "
                  b"--session-policy --no-memory')\n")
        self.files = {"worker.pyz": worker_payload.build(), "buzz": script, "buzz-acp": script, "goose": script}
        header = {n: {"size": len(v), "sha256": hashlib.sha256(v).hexdigest()} for n, v in self.files.items()}
        raw = json.dumps(header).encode()
        self.bundle = struct.pack("!I", len(raw)) + raw + b"".join(self.files[n] for n in ("worker.pyz", "buzz", "buzz-acp", "goose"))

    def invoke(self, operation, request=None, raw=None, success=True):
        # Synthetic NSS only, with the current unprivileged test UID. No sudo,
        # account mutation, external binary, relay or provider is involved.
        program = (worker_payload.source("account_target") + "\nBINDING=" + repr(self.binding) +
                   "\nOPERATION=" + repr(operation) +
                   "\nfrom types import SimpleNamespace\npwd.getpwnam=lambda name: SimpleNamespace(pw_uid=BINDING['uid'],pw_gid=BINDING['gid'],pw_dir=BINDING['home'])\n" +
                   "REQUEST=" + ("{}" if raw is not None else "json.loads(sys.stdin.buffer.read(131073))") + "\nmain()\n")
        result = subprocess.run(["/usr/bin/python3", "-I", "-c", program], cwd=self.home,
                                env={"PATH": "/usr/bin:/bin", "HOME": str(self.home)},
                                input=raw if raw is not None else json.dumps(request or {}).encode(),
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr)
        self.assertEqual(result.stderr, b"")
        return json.loads(result.stdout) if success else None

    def apply(self, revision=1, identity=None, *, success=True, owner="ab" * 32, creation="ab" * 16):
        attempt = {"creation_id": creation} if identity is None else {}
        return self.invoke("apply", {**attempt, "identity": identity, "revision": revision, "prompt": "Synthetic private prompt",
            "config": {"relay_url": "wss://relay.example.test", "owner": owner,
                       "profile": {"name": "Fixture", "about": "", "avatar": ""},
                       "prompt_file": "/unused/operator/prompt", "harness": {"kind": "goose", "command": "/unused/operator/goose"},
                       "provider": {"kind": "goose-managed"}}}, success=success)

    def test_worker_grant_stays_bound_to_the_original_principal_and_agent(self):
        from buzz_server.identity import schnorr_sign
        from buzz_server.profile import owner_digest
        self.invoke("install", raw=self.bundle)
        key = "0" * 63 + "1"
        owner = public(key)
        identity = self.apply(owner=owner)["identity"]
        agent = self.data / "state/agents/assistant"
        state = agent / "home/.config/synthetic-private-state"
        atomic(state, b"synthetic")
        self.assertEqual(self.invoke("principal", {"identity": identity}), {"owner": owner})
        conditions = ""
        tag = ["auth", owner, conditions, schnorr_sign(key, owner_digest(identity, conditions)).hex()]
        request = {"identity": identity, "owner": owner, "revision": 2}
        self.invoke("enroll", {**request, "owner_auth": tag[:-1]}, success=False)
        self.invoke("enroll", {**request, "owner_auth": tag})
        self.invoke("enroll", {**request, "owner_auth": tag})
        self.apply(3, identity, success=False)
        self.apply(3, identity, owner=owner)
        doc = json.loads((agent / "definition.json").read_text())
        self.assertEqual(doc["owner_auth"], tag)
        self.assertEqual(doc["identity"], identity)
        self.assertEqual(state.read_bytes(), b"synthetic")
        self.invoke("enroll", request, success=False)
        self.invoke("enroll", {**request, "revision": 4})
        self.assertNotIn("owner_auth", json.loads((agent / "definition.json").read_text()))

    def test_selected_senders_refuse_an_unreviewed_bridge_and_drift(self):
        self.invoke("install", raw=self.bundle)
        identity = self.apply()["identity"]
        store = Store(self.data / "state")
        original = store.load("assistant")
        selected = {"mode": "selected", "allowlist": ["ef" * 32]}
        request = {"identity": identity, "revision": 2, "prompt": "Synthetic private prompt",
                   "config": {**original["config"], "sender_policy": selected}}
        self.assertEqual(self.invoke("apply", request), {"unsupported_selection": True})
        self.assertEqual(store.load("assistant"), original)
        start = {"identity": identity, "revision": 1, "desired": "running", "owner": original["config"]["owner"],
                 "sender_policy": selected}
        self.invoke("desired", start, success=False)
        store.save({**original, "config": request["config"]})
        self.invoke("desired", {**start, "owner": "cc" * 32}, success=False)
        self.invoke("desired", {**start, "revision": 2}, success=False)
        self.invoke("desired", {"identity": identity, "desired": "running"}, success=False)
        self.assertEqual(self.invoke("selection-check", start), {"unsupported_selection": True})
        self.assertEqual(store.load("assistant")["desired"], "stopped")

    def test_sender_patch_binds_owner_revision_and_grant_without_rewriting_fallback(self):
        from buzz_server.identity import schnorr_sign
        from buzz_server.profile import owner_digest
        self.invoke("install", raw=self.bundle)
        owner_key = "0" * 63 + "1"
        owner = public(owner_key)
        identity = self.apply(owner=owner)["identity"]
        grant = ["auth", owner, "", schnorr_sign(owner_key, owner_digest(identity, "")).hex()]
        self.invoke("enroll", {"identity": identity, "owner": owner, "revision": 2, "owner_auth": grant})
        store = Store(self.data / "state")
        agent = store.directory("assistant")
        original = store.load("assistant")
        options = {"session_policy": "thread", "memory_enabled": False}
        original["config"].update(options)
        store.save(original)
        work = agent / "work" / "sample"
        atomic(work, b"Synthetic retained work")
        private = {path: (path.stat().st_ino, path.read_bytes()) for path in
                   (agent / "identity.key", agent / "user-prompt.txt", work)}
        peer = "ef" * 32
        policy = {"mode": "allowlist", "allowlist": [peer]}
        request = {"identity": identity, "owner": owner, "revision": 3, "harness": "goose",
                   "previous": {"mode": "owner-only", "allowlist": []}, "sender_policy": policy, "options": options}
        selected = {**request, "sender_policy": {"mode": "selected", "allowlist": [peer]}}
        self.assertEqual(self.invoke("senders-check", selected), {"unsupported_selection": True})
        self.invoke("senders-check", {**selected, "owner": None}, success=False)
        for bad in ({"owner": peer}, {"identity": peer}, {"revision": 5}, {"harness": "pi"},
                    {"options": {**options, "memory_enabled": True}}, {"previous": policy}):
            self.invoke("senders-check", {**request, **bad}, success=False)
        proof = self.invoke("senders-check", request)
        self.assertEqual(set(proof), {"owner", "configuration"})
        self.assertEqual(proof["owner"], owner)
        self.assertEqual(store.load("assistant"), original)
        commit = {**request, **proof}
        for change in ({"desired": "running"}, {"owner_auth": grant[:-1]},
                       {"config": {**original["config"], "relay_url": "wss://changed.example.test"}}):
            store.save({**original, **change})
            self.invoke("senders-set", commit, success=False)
            self.assertEqual(store.load("assistant"), {**original, **change})
        store.save(original)
        self.invoke("senders-set", request, success=False)
        self.invoke("senders-set", {**commit, "sender_policy": {"mode": "anyone", "allowlist": []}}, success=False)
        self.assertEqual(store.load("assistant"), original)
        for _ in range(2):  # Retry before or after losing the acknowledgement.
            self.assertEqual(self.invoke("senders-check", commit), proof)
            self.assertEqual(self.invoke("senders-set", commit), {"applied": True})
        self.assertEqual(store.load("assistant"), {**original, "revision": 3,
                         "config": {**original["config"], "sender_policy": policy}})
        self.invoke("senders-set", {**commit, "sender_policy": {"mode": "anyone", "allowlist": []}}, success=False)
        for path, expected in private.items():
            self.assertEqual((path.stat().st_ino, path.read_bytes()), expected)

    def test_ordinary_create_cannot_adopt_staged_move_identity(self):
        self.invoke("install", raw=self.bundle)
        agent = Store(self.data / "state").directory("assistant")
        key = "0" * 63 + "1"
        atomic(agent / "identity.key", key.encode())
        atomic(agent / "work/recovery-note.txt", b"synthetic")
        for _ in range(2):
            self.apply(success=False)
            self.assertEqual((agent / "identity.key").read_text(), key)
            self.assertEqual((agent / "work/recovery-note.txt").read_bytes(), b"synthetic")
            self.assertFalse((agent / "definition.json").exists())
            self.assertFalse((agent / "user-prompt.txt").exists())
            self.assertFalse((agent / ".creation").exists())
        self.assertEqual(self.apply(identity=public(key))["identity"], public(key))
        self.apply(success=False)  # A staged definition alone is insufficient too.

    def test_generated_key_retry_requires_original_attempt_and_public_identity(self):
        self.invoke("install", raw=self.bundle)
        agent = self.data / "state/agents/assistant"
        tool = self.data / "state/tools/bin/goose"
        tool.chmod(0o600)  # Interrupt prepare after key creation, before definition.
        self.apply(success=False)
        key = (agent / "identity.key").read_text()
        self.assertFalse((agent / "definition.json").exists())
        tool.chmod(0o700)
        self.apply(creation="cd" * 16, success=False)
        atomic(agent / "identity.key", b"0" * 63 + b"1")
        self.apply(success=False)
        atomic(agent / "identity.key", key.encode())
        self.assertEqual(self.apply()["identity"], public(key))
        # A response lost after the definition write is also retryable.
        self.assertEqual(self.apply()["identity"], public(key))
        self.apply(creation="cd" * 16, success=False)
        self.assertEqual((agent / "identity.key").read_text(), key)

    def test_restore_public_key_guard_refuses_missing_and_wrong_identity(self):
        self.invoke("install", raw=self.bundle)
        agent = self.data / "state/agents/assistant"
        identity = public("0" * 63 + "1")
        self.apply(identity=identity, success=False)
        self.assertFalse((agent / "identity.key").exists())
        self.assertFalse((agent / "definition.json").exists())
        wrong_key = ("0" * 63 + "2").encode()
        atomic(agent / "identity.key", wrong_key)
        self.apply(identity=identity, success=False)
        self.assertEqual((agent / "identity.key").read_bytes(), wrong_key)
        self.assertFalse((agent / "definition.json").exists())
        atomic(agent / "identity.key", ("0" * 63 + "1").encode())
        self.assertEqual(self.apply(identity=identity)["identity"], identity)

    def test_profile_edit_is_revision_checked_public_only_and_preserves_private_state(self):
        from buzz_server.identity import schnorr_sign
        from buzz_server.profile import owner_digest
        self.invoke("install", raw=self.bundle)
        key = "0" * 63 + "1"
        owner = public(key)
        identity = self.apply(owner=owner)["identity"]
        ref = {"identity": identity, "revision": 2}
        conditions = "kind=0&created_at<4294967295"
        tag = ["auth", owner, conditions, schnorr_sign(key, owner_digest(identity, conditions)).hex()]
        self.invoke("enroll", {**ref, "owner": owner, "owner_auth": tag})
        agent = self.data / "state/agents/assistant"
        definition = agent / "definition.json"
        prompt = agent / "user-prompt.txt"
        original = json.loads(definition.read_text())
        original["config"]["sender_policy"] = {"mode": "allowlist", "allowlist": ["ef" * 32]}
        atomic(definition, json.dumps(original).encode())
        private = {path: (path.stat().st_ino, path.read_bytes()) for path in (agent / "identity.key", prompt)}
        self.assertEqual(self.invoke("profile-show", ref), {"profile": original["config"]["profile"]})
        profile = {"name": "New name", "avatar": "https://example.test/image.png", "about": "New description"}
        change = {"identity": identity, "revision": 3, "profile": profile}
        self.invoke("profile-show", {**ref, "revision": 3}, success=False)
        self.invoke("profile-show", {**ref, "revision": 4, "pending": True}, success=False)
        self.assertEqual(self.invoke("profile-show", {**ref, "revision": 3, "pending": True}),
                         {"profile": original["config"]["profile"]})
        self.invoke("desired", {"identity": identity, "desired": "running"})
        self.invoke("profile-set", change, success=False)
        self.invoke("desired", {"identity": identity, "desired": "stopped"})
        for bad in ({"identity": "ef" * 32}, {"revision": 2}, {"revision": 4},
                    {"profile": {**profile, "owner": owner}}, {"profile": {**profile, "name": ""}}):
            self.invoke("profile-set", {**change, **bad}, success=False)
        self.assertEqual(json.loads(definition.read_text()), original)
        self.assertEqual(self.invoke("profile-set", change), {"applied": True})
        self.assertEqual(self.invoke("profile-set", change), {"applied": True})
        self.invoke("profile-show", ref, success=False)
        self.assertEqual(self.invoke("profile-show", {**ref, "revision": 3}), {"profile": profile})
        original["config"]["profile"] = profile
        original["revision"] += 1
        self.assertEqual(json.loads(definition.read_text()), original)
        for path, expected in private.items():
            self.assertEqual((path.stat().st_ino, path.read_bytes()), expected)

    def test_real_target_install_configure_delete_retains_identity_and_state(self):
        self.invoke("install", raw=self.bundle)
        self.assertEqual((self.data / "worker.pyz").stat().st_mode & 0o777, 0o600)
        for name in ("buzz", "buzz-acp", "goose"):
            self.assertEqual((self.data / "state/tools/bin" / name).stat().st_mode & 0o777, 0o700)
        created = self.apply()
        agent = self.data / "state/agents/assistant"
        key = (agent / "identity.key").read_bytes()
        marker = agent / "home/.config/synthetic-private-state"
        atomic(marker, b"synthetic credentials and state")
        self.assertEqual(self.apply(2, created["identity"])["identity"], created["identity"])
        self.invoke("delete", {"identity": created["identity"]})
        self.invoke("delete", {"identity": created["identity"]})
        self.assertFalse((agent / "definition.json").exists())
        self.assertEqual((agent / "identity.key").read_bytes(), key)
        self.assertEqual(marker.read_bytes(), b"synthetic credentials and state")
        self.assertEqual(marker.stat().st_mode & 0o777, 0o600)

    def test_charter_preflight_checks_key_and_fallback_without_exporting_them(self):
        self.invoke("install", raw=self.bundle)
        request = {**self.apply(), "harness": "goose", "sender_policy": None}
        report = self.invoke("charter-check", request)
        self.assertEqual(set(report), {"configuration", "desired"})
        self.assertEqual(report["desired"], "stopped")
        self.assertRegex(report["configuration"], "^[0-9a-f]{64}$")
        for changed in ({"revision": 2}, {"harness": "pi"}, {"sender_policy": {"mode": "anyone", "allowlist": []}}):
            self.invoke("charter-check", {**request, **changed}, success=False)
        agent = self.data / "state/agents/assistant"
        atomic(agent / "user-prompt.txt", b"changed")
        self.assertNotEqual(report, self.invoke("charter-check", request))
        atomic(agent / "identity.key", b"0" * 63 + b"1")
        self.invoke("charter-check", request, success=False)

    def test_interrupted_stage_retry_and_hardlink_refusal_preserve_unrelated_file(self):
        self.invoke("install", raw=self.bundle[:-10], success=False)
        self.invoke("install", raw=self.bundle)
        unrelated = self.home / "unrelated"
        atomic(unrelated, b"retain exactly")
        stage = self.data / ".worker.pyz.stage"
        os.link(unrelated, stage)
        self.invoke("install", raw=self.bundle, success=False)
        self.assertEqual(unrelated.read_bytes(), b"retain exactly")


if __name__ == "__main__":
    unittest.main()
