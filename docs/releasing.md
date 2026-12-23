# Prepare a Buzz Server release

[Contributing](../CONTRIBUTING.md) · [Verification](testing.md) · [Operator upgrade guide](releases.md#before-upgrading)

Use an isolated checkout. Preparing a candidate ends at the release PR.
The human maintainer decides whether to merge, tag, publish or deploy.
Approval for one action does not authorize the others.
Never use a GitHub draft or prerelease as a test channel for the updater.
Keep the retired v0.10.0 Desktop candidate unpublished and preserve historical assets.

## Build and compare offline

1. Choose a numeric `X.Y.Z`. Update `__version__` in
   [the package](../buzz_server/__init__.py) and [the standalone bootstrap](../scripts/bootstrap.py).
   Document the upgrade order, backup compatibility, retained state and rollback limits
   in the [operator guide](releases.md#before-upgrading).
2. [Run the bounded suite](../CONTRIBUTING.md#develop-and-verify). Use an
   unprivileged Linux shell in the same isolated environment.
3. Set `version` to the intended release number below. The script checks all
   three entry points, compares two builds and prints the staging directory
   only after verification. On any failure, discard the incomplete candidate.

```bash
(
  set -eu
  umask 077
  version=0.13.0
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
  wc -c buzz-server.pyz install-buzz-server.py
  sha256sum buzz-server.pyz install-buzz-server.py
  printf 'Verified candidate in %s\n' "$stage"
)
```

The [builder](../scripts/build_release.py) writes a deterministic, uncompressed
zipapp and checksum. The bootstrap comes from the same checkout. The second
build is for comparison only. Neither the builder nor the unit tests publish
assets, change live services or call providers or relays.

## Collect evidence for review

For every v0 release, compare **all changes since the last stable tag**, not
just the version bump. Include the release notes, commit, asset sizes and
SHA-256 digests, test results and limits in the PR. Require passing CI and
independent approval on the exact candidate. Rebuild and recheck after changes.
Use [CI](../.github/workflows/verify.yml) results for the same tree rather
than repeating successful checks locally. A skipped job is not a pass.

### Choose additional trials

Test the behavior at risk. Do not repeat the whole VM and operator test
plan for every version. For example, a version bump alone needs the build
and public install checks, not a reboot. A change to autostart needs a real
reboot, not just a restart of the user manager.

| What changed? | What to exercise |
| --- | --- |
| Installer, update or packaging | [Clean install, rejected download and upgrade](testing.md#first-install-bootstrap-checks) from the previous stable CLI. Check retained identity and state. Use a fresh OS for new host prerequisites. |
| Worker, harness or service lifecycle | [Both disposable modes](testing.md#disposable-lifecycle-test). For changes to dedicated accounts, boot or rollback, run the affected [dedicated worker checks](testing.md#qualify-a-dedicated-worker-release), including signed replies after a switch or rollback. |
| Identity, grants, moves or retirement | Exercise the affected [move or recovery path](testing.md) and its failure cases. Check that authority is preserved and only one worker can run. Test actual host isolation before relying on it. |
| First use or operator workflow | Ask an [uncoached operator](testing.md#retirement-and-operator-trials) to reach the changed outcome. An installer smoke test alone leaves that journey untested. |

Record the platform, tool versions and what was simulated. For v0, the
maintainer may defer an additional trial for a specific release. Record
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
