# Prepare a Buzz Server release

[Contributing](../CONTRIBUTING.md) · [Verification](testing.md) · [Operator upgrade guide](releases.md#before-upgrading)

Use a reviewed, isolated checkout. **This procedure stops at a release PR.**
Merging, tagging, publishing and deploying each need separate authorization.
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
  version=0.12.0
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

- [Bootstrap and updater](testing.md#first-install-bootstrap-checks) use synthetic
  release responses. Test a clean installation, a failed verification and an
  upgrade from the previous stable CLI. Confirm identity and state survive.
- Run [both disposable lifecycle modes](testing.md#disposable-lifecycle-test).
  [Qualify the dedicated worker](testing.md#qualify-a-dedicated-worker-release)
  with the pinned upstream tools. Check a signed reply, including after rollback.
- Account separately for [migration and operator trials](testing.md#retirement-and-operator-trials),
  a fresh Ubuntu install, first use and [signed reply evidence](testing.md#what-the-tests-prove).
  Name the OS, architecture, tool versions, actual services and simulated parts.
  Record any missing trials. Obtain explicit permission for any live model or
  production relay.
- Open a PR with the proposed release notes, commit, sizes, SHA-256 digests,
  results and limits. Check CI and the independent verdict on that exact commit.
  Rebuild and recheck after changes.

## Before and after publication

**Maintainer only, with separate approval.** Complete the outstanding release
gates above. Rebuild from the authorized revision and verify the reviewed
bytes. Publish the matching stable `vX.Y.Z` in `j2-ms/buzz-server` with exactly
the CLI assets `buzz-server.pyz`, `buzz-server.pyz.sha256` and the unchanged
`install-buzz-server.py`. The bootstrap needs the same review and access
controls as the app.

Confirm GitHub **Latest** points to that stable release. Compare each asset's
size and SHA-256 with GitHub's metadata. Missing or invalid digests block the
updater. Verify [anonymous downloads](releases.md#verify-the-download) and a
clean install from the public release separately. No alternate update server
or repository is supported.
