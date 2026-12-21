"""Local Git only. Private synthetic inputs never leave the fixture."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from buzz_server import charter_sources as sources
from buzz_server.errors import Error
from buzz_server.storage import atomic, write_json


def git(repository, *args):
    return subprocess.run(
        ["/usr/bin/git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", *args],
        cwd=repository, env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
                             "GIT_ALLOW_PROTOCOL": "", "GIT_TERMINAL_PROMPT": "0"},
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5, check=True).stdout.strip()


class CharterSourceTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manifest = self.base / "approved.json"
        self.local = self.base / "exception.md"
        atomic(self.local, b"PRIVATE\n\nexception\n")
        self.initialize("sha1")

    def initialize(self, algorithm):
        self.repo = self.base / algorithm
        self.repo.mkdir()
        git(self.repo, "init", "-b", "main", "--object-format=" + algorithm)
        (self.repo / "roles").mkdir()
        (self.repo / "rules.md").write_text("rule 🌱\n")
        (self.repo / "second.md").write_text("second")
        (self.repo / "roles/a.md").write_text("A")
        (self.repo / "roles/b.md").write_text("B")
        self.doc = {"version": 1, "repository": str(self.repo), "branch": "main", "commit": self.commit(),
                    "shared": ["rules.md", "second.md"], "roles": {"writer": ["roles/a.md"], "editor": ["roles/b.md"]},
                    "agents": {"alice": {"role": "writer", "owner": "ac" * 32, "check": "Writer-v2", "local": str(self.local)},
                               "bob": {"role": "editor", "owner": "ac" * 32, "check": "Editor-v2"}}}
        write_json(self.manifest, self.doc)

    def commit(self):
        git(self.repo, "add", "--all")
        git(self.repo, "commit", "-m", "local test")
        return git(self.repo, "rev-parse", "HEAD")

    def refused(self, doc=None):
        if doc is not None:
            write_json(self.manifest, doc)
        with self.assertRaises(Error) as failure:
            sources.load(self.manifest)
        for marker in ("PRIVATE", str(self.base), "Writer-v2"):
            self.assertNotIn(marker, str(failure.exception))

    def test_pinned_bytes_ignore_checkout_replacements_and_config(self):
        plan = sources.load(self.manifest)
        alice, bob = plan["targets"].values()
        self.assertEqual(alice["text"], "rule 🌱\n\n\nsecond\n\nA\n\nPRIVATE\n\nexception\n")
        self.assertEqual(bob["text"], "rule 🌱\n\n\nsecond\n\nB")
        self.assertEqual([s["kind"] for s in alice["sources"]], ["shared", "shared", "role", "local"])
        self.assertNotIn("path", alice["sources"][-1])
        self.assertNotIn(str(self.base), json.dumps(plan))
        (self.repo / "rules.md").write_text("unapproved")
        replacement = self.commit()
        git(self.repo, "update-ref", "refs/heads/main", self.doc["commit"])
        git(self.repo, "replace", self.doc["commit"], replacement)
        (self.repo / ".git/config").write_text("[invalid\n")
        with patch.dict(os.environ, {"GIT_DIR": "/missing", "GIT_OBJECT_DIRECTORY": "/missing", "PATH": "/missing"}):
            self.assertEqual(sources.load(self.manifest), plan)

    def test_packed_sha256_and_offline_validation(self):
        self.initialize("sha256")
        git(self.repo, "pack-refs", "--all")
        git(self.repo, "repack", "-ad")
        plan = sources.load(self.manifest)
        self.repo.rename(self.base / "unavailable")
        self.manifest.unlink()
        self.local.unlink()
        self.assertEqual(sources.validate(json.loads(json.dumps(plan))), plan)
        for change in ({"text": "tampered"}, {"sources": []}, {"owner": "invalid"}, {"check": None},
                       {"sender_policy": "anyone"}, {"role": "editor"}):
            edited = deepcopy(plan)
            edited["targets"]["alice"].update(change)
            with self.assertRaises(Error):
                sources.validate(edited)
        for change in ({"bytes": True}, {"bytes": 1}, {"sha256": "0" * 64}, {"path": "PRIVATE"}, {"kind": []}):
            edited = deepcopy(plan)
            edited["targets"]["alice"]["sources"][-1].update(change)
            with self.assertRaises(Error):
                sources.validate(edited)

    def test_state_and_private_review_copies_stay_outside_the_shared_clone(self):
        with self.assertRaisesRegex(Error, "state directory"):
            sources.load(self.manifest, state_dir=self.repo)

    def test_rechecks_branch_approval_and_private_choice(self):
        old = sources.load(self.manifest)
        (self.repo / "rules.md").write_text("amended")
        commit = self.commit()
        self.refused()
        self.refused({**self.doc, "commit": commit[:12]})
        self.refused({**self.doc, "commit": "main"})
        write_json(self.manifest, {**self.doc, "commit": commit})
        new = sources.load(self.manifest)
        self.assertNotEqual(old["approval"], new["approval"])
        for ident in ("alice", "bob"):
            self.assertTrue(new["targets"][ident]["text"].startswith("amended"))
            self.assertEqual(new["targets"][ident]["sources"][1:], old["targets"][ident]["sources"][1:])
        atomic(self.local, b"PRIVATE change")
        changed = sources.load(self.manifest)
        self.assertNotEqual(changed["targets"]["alice"], new["targets"]["alice"])
        self.assertEqual(changed["targets"]["bob"], new["targets"]["bob"])

    def test_sources_must_remain_stable_during_git_reads(self):
        (self.repo / "rules.md").write_text("changed")
        other = self.commit()
        original = sources.account_process.run
        for item in ("local", "manifest", "branch"):
            with self.subTest(item=item):
                git(self.repo, "update-ref", "refs/heads/main", self.doc["commit"])
                write_json(self.manifest, self.doc)
                atomic(self.local, b"PRIVATE")

                def concurrent_edit(argv, **kwargs):
                    result = original(argv, **kwargs)
                    if argv[-2:] == ["commit", self.doc["commit"]]:
                        if item == "local":
                            atomic(self.local, b"PRIVATE changed")
                        elif item == "manifest":
                            atomic(self.manifest, self.manifest.read_bytes() + b"\n")
                        else:
                            git(self.repo, "update-ref", "refs/heads/main", other)
                    return result

                with patch.object(sources.account_process, "run", side_effect=concurrent_edit):
                    self.refused()

    def test_tampered_object_at_approved_digest(self):
        oid = git(self.repo, "rev-parse", "HEAD:rules.md")
        wrong = git(self.repo, "rev-parse", "HEAD:second.md")
        objects = self.repo / ".git/objects"
        atomic_path = objects / oid[:2] / oid[2:]
        atomic_path.unlink()
        atomic_path.write_bytes((objects / wrong[:2] / wrong[2:]).read_bytes())
        self.refused()

    def test_permissions_and_paths_are_not_prompt_inputs(self):
        raw = self.manifest.read_bytes()
        atomic(self.manifest, raw.replace(b'"version":', b'"version":1,"version":'))
        self.refused()
        for change in ({"sender_policy": {}}, {"version": True}, {"branch": "main~1"},
                       {"branch": "refs/heads/main"}, {"roles": {"writer": ["rules.md"]}},
                       {"repository": "../PRIVATE"}, {"shared": ["rules.md", "rules.md"]},
                       {"shared": ["../PRIVATE"]}, {"shared": ["roles"]}, {"shared": ["/etc/passwd"]}):
            self.refused({**self.doc, **change})
        for change in ({"role": "missing"}, {"permissions": ["tool"]}, {"check": "PRIVATE\n"},
                       {"local": str(self.manifest)}, {"local": str(self.repo / "rules.md")},
                       {"local": str(self.repo / "roles/../rules.md")}, {"local": "/invalid\udcff"}):
            edited = deepcopy(self.doc)
            edited["agents"]["alice"].update(change)
            self.refused(edited)
        write_json(self.manifest, self.doc)
        for path in (self.manifest, self.local):
            path.chmod(0o640)
            self.refused()
            path.chmod(0o600)
            extra = self.base / "link"
            extra.hardlink_to(path)
            self.refused()
            extra.unlink()
            path.rename(extra)
            path.symlink_to(extra)
            self.refused()
            path.unlink()
            extra.rename(path)

    def test_git_symlinks_executables_invalid_and_oversize_files(self):
        (self.repo / "link").symlink_to("rules.md")
        for name, value in (("empty", b"\n"), ("control", b"PRIVATE\0data"), ("invalid", b"\xff"),
                            ("executable", b"PRIVATE"), ("huge", b"x" * 65537), ("near", b"x" * 65536)):
            (self.repo / name).write_bytes(value)
        (self.repo / "executable").chmod(0o755)
        commit = self.commit()
        for name in ("link", "empty", "control", "invalid", "executable", "huge", "near", "missing"):
            with self.subTest(name=name):
                self.refused({**self.doc, "commit": commit, "shared": [name]})
