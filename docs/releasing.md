# Prepare a Buzz Server release

[Contributing](../CONTRIBUTING.md) · [Verification](testing.md) · [Operator upgrade guide](releases.md#before-upgrading)

Use an isolated checkout. Preparing a candidate ends at the release PR.
The human maintainer decides whether to merge, tag, publish or deploy.
Approval for one action does not authorize the others.
Never use a GitHub draft or prerelease as a test channel for the updater.
Keep the retired v0.10.0 Desktop candidate unpublished and preserve historical assets.

For the guided Pi setup milestone, [watch a newcomer try the candidate](first-run-trial.md).
Keep the observations separate from installed CLI tests and loopback
checks. Repeat the trial after fixing avoidable detours.

## Build and compare offline

1. Choose a numeric `X.Y.Z`. Update `__version__` in
   [the package](../buzz_server/__init__.py) and [the standalone bootstrap](../scripts/bootstrap.py).
   Check the [offline upgrade trial](testing.md#release-candidate-acceptance)
   against the previous stable CLI and installer.
   Put version-specific changes in the release notes. Keep the
   [operator guide](releases.md#before-upgrading) useful across releases,
   including backup compatibility, retained state and rollback limits.
2. [Run the bounded suite](../CONTRIBUTING.md#develop-and-verify). Use an
   unprivileged Linux shell in the same isolated environment.
3. Set `version` to the intended release number below. The script checks all
   three entry points, compares two builds and prints the staging directory
   only after verification. On any failure, discard the incomplete candidate.

```bash
(
  set -eu
  umask 077
  version=0.17.0
  stage=$(mktemp -d)
  test "$(/usr/bin/python3 -B entry.py --version)" = "$version"
  cp scripts/bootstrap.py "$stage/install-buzz-server.py"
  test "$(/usr/bin/python3 -I "$stage/install-buzz-server.py" --version)" = "$version"
  for name in buzz-server rebuild; do
    timeout 60s /usr/bin/python3 -B scripts/build_release.py \
      --version "$version" --output "$stage/$name.pyz"
  done
  cd "$stage"
  cmp buzz-server.pyz rebuild.pyz
  sha256sum -c buzz-server.pyz.sha256
  test "$(/usr/bin/python3 -I buzz-server.pyz --version)" = "$version"
  wc -c buzz-server.pyz buzz-server.pyz.sha256 install-buzz-server.py
  sha256sum buzz-server.pyz buzz-server.pyz.sha256 install-buzz-server.py
  printf 'Verified candidate in %s\n' "$stage"
)
```

The [builder](../scripts/build_release.py) writes a deterministic, uncompressed
zipapp and checksum. The bootstrap comes from the same checkout. The second
build is for comparison only. Neither the builder nor the unit tests publish
assets, change live services or call providers or relays.

## Collect evidence for review

For every release, compare **all changes since the last stable tag**, not
just the version bump. Include the release notes, commit, asset sizes and
SHA-256 digests, test results and limits in the PR. Require passing CI and
independent approval on the exact candidate. Rebuild and recheck after changes.
Use [CI](../.github/workflows/verify.yml) results for the same tree rather
than repeating successful checks locally. A skipped job is not a pass.

### Choose additional trials

Choose trials by behavior, not by filename. Changing only the version in
`scripts/bootstrap.py` needs no extra installer trial: CI checks version
agreement and runs the [bootstrap tests](../tests/test_bootstrap.py).
Changing autostart needs a real reboot, not just a user-manager restart.

| What changed? | What to exercise |
| --- | --- |
| Installer, updater or packaging behavior | [Test a clean install, a rejected download and an upgrade](testing.md#first-install-bootstrap-checks) from the previous stable CLI. Check identity and retained state. Use a fresh OS for new host prerequisites. |
| Saved state or backup format | Upgrade a disposable installation with existing state from the previous stable CLI. Check identity and retained data. For backup changes, test restore with the documented version. Record [downgrade and rollback limits](releases.md#before-upgrading). |
| Worker, harness or service lifecycle | [Both disposable modes](testing.md#disposable-lifecycle-test). For changes to dedicated accounts, boot or rollback, run the affected [dedicated worker checks](testing.md#qualify-a-dedicated-worker-release), including signed replies after a switch or rollback. |
| Identity, grants, moves or retirement | Test the affected [adoption](testing.md#standalone-adoption), [recovery](testing.md#dedicated-pi-recovery), [offline move](testing.md#offline-move-checks) or [retirement](testing.md#retirement-and-operator-trials) path and its failure cases. Check authority and verify only one worker can run. Test actual host isolation before relying on it. |
| First use or operator workflow | Ask an [uncoached operator](testing.md#retirement-and-operator-trials) to reach the changed outcome. An installer smoke test alone leaves that journey untested. |

Record the platform, tool versions and what was simulated. The maintainer
may defer an additional trial for a specific v0 release only. Record
what remains untested and the risk in the PR or release notes. This does
not waive failed checks, independent review or artifact verification.
Never claim untested support. Live models and production relays still
need explicit permission.

## Before and after publication

The maintainer may explicitly delegate tagging and publication for a named
version and commit. Check merged CI and rebuild from that commit. Stop if
the tree or assets differ from what was reviewed. Publish the matching
stable `vX.Y.Z` in `j2-ms/buzz-server` with exactly
the CLI assets `buzz-server.pyz`, `buzz-server.pyz.sha256` and the unchanged
`install-buzz-server.py`. The bootstrap needs the same review and access
controls as the app.

Confirm GitHub **Latest** points to that stable release. Compare each asset's
size and SHA-256 with GitHub's metadata. Missing or invalid digests block the
updater. Verify [anonymous downloads](releases.md#verify-the-download) and a
clean install from the public release separately. No alternate update server
or repository is supported.
