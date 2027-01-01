# Prepare a Buzz Server release

[Contributing](../CONTRIBUTING.md) · [Verification](testing.md) · [Operator upgrade guide](releases.md#before-upgrading)

Use an isolated checkout. Preparing a candidate ends at the release PR.
The human maintainer decides whether to merge, tag, publish or deploy.
Approval for one action does not authorize the others.
Never use a GitHub draft or prerelease as a test channel for the updater.
Keep the retired v0.10.0 Desktop candidate unpublished and preserve historical assets.

**Before the first signed release**, include these changes in the release PR.

- Choose a version above 0.18.0. Remove the temporary `BRIDGE` exception
  and both checks that allow unsigned files in the [installer](../buzz_server/bootstrap.py).
  Replace the [bridge acceptance test](../tests/test_publisher.py) with a test
  that rejects even the exact v0.18.0 files without signatures.
  Remove the temporary `--source-commit` unsigned install trial from
  [Verify](../.github/workflows/verify.yml) and
  [the public compatibility script](../scripts/acceptance_publisher.py).
  Retain the real Cosign check and the post-publication README check.
  Update the transition text in the [README](../README.md#install-the-cli),
  [operator guide](releases.md#move-to-signed-releases) and
  [test guide](testing.md#release-signatures) in the same PR. Keep the
  instructions for people whose installed updater still lacks verification.
- Advance the [offline upgrade trial](../scripts/acceptance_upgrade.py) from
  v0.17.0 to v0.18.0. Set `OLD`, `COMMIT` and `PUBLISHED` together using the
  v0.18.0 pins in `transition`. Test the old updater and installer as well as
  the transition through the new installer with the actual candidate.

Plan the first publication window with the maintainer. After that PR merges,
the new README command will refuse the unsigned Latest until GitHub serves
the first signed release. If approval or publication is delayed, keep the
checks in place and tell operators to wait.
An older installed CLI cannot authenticate its first signed update. Once the
signed release is available, direct operators still on v0.18.0 or earlier to
use the [current README command](https://github.com/j2-ms/buzz-server#install-the-cli)
with the original login and installation paths.

## Build and compare offline

1. Choose a numeric `X.Y.Z`. Update `__version__` in
   [the package](../buzz_server/__init__.py) and [the standalone bootstrap](../buzz_server/bootstrap.py).
   [Renew the installer pin](#maintain-the-trust-pins) in the same PR.
   Review the release workflow's `--notes` introduction. Include version-specific
   changes, upgrade advice and verification limits there. Keep the
   [operator guide](releases.md#before-upgrading) useful across releases,
   including backup compatibility, retained state and rollback limits.
2. [Run the bounded suite](../CONTRIBUTING.md#develop-and-verify). Use an
   unprivileged Linux shell in the same isolated environment.
3. In Bash, set `version` to the intended release number. The script checks all
   three entry points, compares two builds and prints the staging directory
   only after verification. On any failure, discard the incomplete candidate.

```bash
(
  set -eu
  umask 077
  : "${version:?Set version to the intended numeric X.Y.Z}"
  stage=$(mktemp -d)
  test "$(/usr/bin/python3 -B entry.py --version)" = "$version"
  cp buzz_server/bootstrap.py "$stage/install-buzz-server.py"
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

Set `stage` in the current shell to the absolute directory the build printed.
From the root of the full Git checkout, run the
[offline upgrade trial](testing.md#release-candidate-acceptance)
against the previous stable CLI and installer.

The [builder](../scripts/build_release.py) writes a deterministic, uncompressed
zipapp and checksum. The bootstrap comes from the same checkout. The second
build is for comparison only. Neither the builder nor the unit tests publish
assets, change live services or call providers or relays.

## Maintain the trust pins

The [README command](../README.md#install-the-cli) checks the installer
before running any downloaded Python. Every change to `buzz_server/bootstrap.py`,
including a version change, needs an updated SHA-256 in that command.
Use the exact LF bytes from the reviewed Linux checkout. Compare the result of
`sha256sum buzz_server/bootstrap.py` with the staged `install-buzz-server.py`.
Check the URL, digest and [README tests](../tests/test_bootstrap.py) together.
If a saved command stops matching `main`, direct operators to the current
README. Never replace a pin just to match an unexpected download.

The same module supplies the verifier for installed updates. To change
Cosign, review the [upstream release](https://github.com/sigstore/cosign/releases)
and [verification instructions](https://docs.sigstore.dev/cosign/system_config/installation/).
Check the Linux amd64 binary with an already trusted verifier. Independently
compare its size and SHA-256 with upstream metadata. Update the URL, length
and digest in both the installer and [release workflow](../.github/workflows/release.yml).
Update the [offline fixture](../tests/fixture_release.py) with the new
verifier URL. Keep the previous URL in the fixture if the previous updater
still uses it.
Review the diff and repeat the [publisher check](../scripts/acceptance_publisher.py)
on an isolated runner. It exercises a real signature from another project.
Verify the Buzz Server identity separately on the published files.
Test updates with the previously shipped verifier as well. If a retired pin
prevents an update, use the newly reviewed README command with the same paths.

## Collect evidence for review

For every release, compare **all changes since the last stable tag**, not
just the version bump. Include the release notes, commit, asset sizes and
SHA-256 digests, test results and limits in the PR. Require passing CI and
independent approval on the exact candidate. Rebuild and recheck after changes.
Use [CI](../.github/workflows/verify.yml) results for the same tree rather
than repeating successful checks locally. A skipped job is not a pass.

Describe verification gaps for each changed workflow in the PR and release
notes. If only scripted checks ran, say that completing the workflow
without help remains untested.

### Choose additional trials

Choose trials by behavior. CI checks version agreement and runs the
[bootstrap tests](../tests/test_bootstrap.py) and
[offline publication guards](../tests/test_release_workflow.py).
Changing autostart needs a real reboot, not just a user-manager restart.

| What changed? | What to exercise |
| --- | --- |
| Installer, updater or packaging behavior | [Test a clean install, a rejected download and an upgrade](testing.md#first-install-bootstrap-checks) from the previous stable CLI. Check identity and retained state. Use a fresh OS for new host prerequisites. |
| Saved state or backup format | Upgrade a disposable installation with existing state from the previous stable CLI. Check identity and retained data. For backup changes, test restore with the documented version. Record [downgrade and rollback limits](releases.md#before-upgrading). |
| Worker, harness or service lifecycle | [Both disposable modes](testing.md#disposable-lifecycle-test). For changes to dedicated accounts, boot or rollback, run the affected [dedicated worker checks](testing.md#qualify-a-dedicated-worker-release), including signed replies after a switch or rollback. |
| Identity, grants, moves or retirement | Test the affected [adoption](testing.md#standalone-adoption), [recovery](testing.md#dedicated-pi-recovery), [offline move](testing.md#offline-move-checks) or [retirement](testing.md#retirement-and-operator-trials) path and its failure cases. Check authority and verify only one worker can run. Test actual host isolation before relying on it. |

Record the platform, tool versions and what was simulated. The maintainer
may defer an additional trial for a specific v0 release only. Record
what remains untested and the risk in the PR or release notes. This does
not waive failed checks, independent review or artifact verification.
Never claim untested support. Live models and production relays still
need explicit permission.

## Before and after publication

**Signing creates a public record.** The
[manual workflow](../.github/workflows/release.yml) uses GitHub Actions OIDC
and [Sigstore](https://docs.sigstore.dev/cosign/signing/signing_with_blobs/).
The workflow identity, tag, source revision, artifact digests and times can
remain public even if publication fails. A repository writer can dispatch the
workflow. It checks the approval statement but cannot establish who granted
permission. Restrict write and tag access, protect reviews of `main` and check
the repository's [release immutability settings](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases).

1. Before merge, confirm a successful Verify run and an approving GitHub
   review on the final PR commit. The workflow counts reviews from owners,
   members and collaborators other than the PR author. Resolve any
   outstanding requests for changes from those reviewers and renew approval
   after changes. Some checks run only on pull requests. Confirm that
   Verify also passed on the merged `main` commit and that both Git trees
   are identical. Rebuild from the merged commit.
   Stop if the artifacts differ from the reviewed digests. Review the release
   introduction and the PR titles GitHub will include in the change list.
2. Obtain explicit maintainer approval for the named version, full commit,
   both executable digests, tag creation, public signing and publication.
   Keep that decision separately. A maintainer may delegate these actions
   for this release only.
3. After merging an installer change, allow at least five minutes for
   GitHub's raw file cache to refresh before tagging or dispatching. Compare
   the public installer at the README URL with the reviewed bytes. If they
   differ, stop and investigate. A stale response can also stop the build
   before signing and consume the approved dispatch.
   Check there is no matching branch, draft or release. Create the approved
   lightweight `vX.Y.Z` tag at that exact `main` tip. Never move or recreate
   a release tag. Creating a tag does not start publication.
4. Set `tag`, `commit`, `cli_sha256` and `installer_sha256` from the approval
   record. The following command authorizes **signing and immediate stable
   publication**. Dispatch only from the approved tag.

```bash
gh workflow run release.yml --repo j2-ms/buzz-server --ref "$tag" \
  -f reviewed_commit="$commit" -f cli_sha256="$cli_sha256" \
  -f installer_sha256="$installer_sha256" \
  -f publish="publish $tag at $commit with public Sigstore metadata"
```

The read-only build job checks the public README installer and compares two
builds. The signing job signs and verifies `install-buzz-server.py` and
`buzz-server.pyz`. The publication job uploads those two files, their two
`.sigstore.json` bundles and the reproducible `buzz-server.pyz.sha256`.
Each handoff uses the exact workflow artifact ID with digest checks. The
signing and publishing jobs recheck the approved bytes, review, CI and tag.
Neither checks out the project or runs its code. Only signing can request an
OIDC token. Only publication can write a release.

After publication, inspect the [anonymous check](../scripts/check_public_release.py).
It confirms the public tag, **Latest**, the exact commit in `target_commitish`,
and the sizes, SHA-256 values and bytes of all five assets. It runs the reviewed
README command in a fresh home, skips optional tools and compares the active
CLI and launcher version with the signed release. Report this scripted check
separately from watching a newcomer install unaided.

**If interrupted**, inspect the workflow, tag, drafts and public release
before any further write. A failed check can follow successful publication.
If only public discovery was delayed, rerun just the read-only `verify` job
during the signed artifact's one-day retention window. Investigate a mismatch
privately. Never replace public files.

Signing and publication run only on the first attempt of a dispatch. If the
release is still unpublished and there is no draft, resolve the cause and
obtain fresh maintainer approval before dispatching again on the unchanged
tag. Signing again creates another public record. If the candidate changed,
prepare a new version and tag for review.
