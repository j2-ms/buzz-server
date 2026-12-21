# Selecting headless runtimes and hosts

For operators, start with [account choice and first reply](../README.md#run-an-agent-from-your-operator-login).
For a replacement that can run with Desktop closed, see the
[self-hosting decision and pilot criteria](hosted-agents.md).
This record explains [harness selection](#choosing-a-harness),
[where the bridge comes from](#can-we-get-buzz-acp-without-desktop)
and [which platforms still need testing](#platform-decision).

## Choosing a harness

[Pi](pi.md) is the default when you create a new agent interactively
with `--account`. The
[dedicated Pi trial](testing.md#dedicated-pi-reboot-trial) verified signed
replies across reboot with the real worker, Pi, pi-acp, Node and a local
model fixture. The host administrator maintains these three external tools.
Check them with `buzz-server doctor --account ACCOUNT --harness pi`.
Review the worker's unattended shell and file access before starting it.

Use `--harness goose` for the pinned [Goose integration](testing.md#v050-dedicated-goose-trial).
Same-account agents continue to use Goose. A configuration file selects
the harness explicitly. Reconfiguration, worker switches and CLI upgrades
preserve that choice. Provider access, restore coverage and platform
qualification remain specific to each tested combination.

## Can we get buzz-acp without Desktop?

**Yes from source.** The existing managed install already runs headless.
For v0.12.0 keep the two verified executables from the same upstream release.
The [installer](releases.md#optional-private-prerequisites) reads the Debian
package as an archive. It never installs or starts Desktop. A separate build
could eliminate the Desktop download, but would make us responsible for an
additional build and its security updates.

| Tool | What it does |
| --- | --- |
| `buzz-acp` | Maintains the Buzz relay connection, checks senders and runs the selected agent over the Agent Client Protocol (ACP). |
| `buzz` | Provides the Buzz CLI used for operations including posting replies. The worker signs profiles directly. |
| `goose-acp` or `pi-acp` | Runs on the agent side of ACP. A harness alone cannot take over the relay connection and policy checks. |

### Upstream status on 21 December 2026

Block [removed the ACP crates](https://github.com/block/buzz/pull/10347)
on 10 December after retiring the old Desktop host. It also
[removed Sprig](https://github.com/block/buzz/pull/10247).
We found no standalone Linux `buzz-acp` asset in the
[upstream releases](https://github.com/block/buzz/releases) checked.
The new [Buzz App host](https://github.com/block/buzz-app/blob/v1.0.21/crates/agent-controller/README.md)
delegates execution to plugins.

We inspected [Buzz App v1.0.21](https://github.com/block/buzz-app/releases/tag/v1.0.21)
at `f5188de0b85e9fe0e57009a77a1c135d632b8738`. Its
[build script](https://github.com/block/buzz-app/blob/v1.0.21/scripts/build-buzz-cli.mjs)
builds `buzz-cli` from the [pinned Buzz revision](https://github.com/block/buzz-app/blob/v1.0.21/src-tauri/Cargo.toml)
`b396029f6fa824f315979078b14361af408257ed`.
The 109541452-byte `Buzz_1.0.21_amd64.deb` matched GitHub's SHA-256
`975a19d9b53451ef3229f3046b59d60e0b77f438f60a044f337b41f3a86b5544`.
The archive contained `usr/bin/Buzz` and these tools under
`usr/lib/Buzz Foundation/bin/`. It contained no `buzz-acp`.
The [agent command helper](https://github.com/block/buzz-app/blob/v1.0.21/crates/agent-command/src/main.rs)
uses an app-managed MCP session and has no relay credentials.

| Member | SHA-256 |
| --- | --- |
| `buzz` | `6edec4228bf0eab39b9cd1063c8923cadc8becde4fe4b7f11f4ef9117cdd1341` |
| `buzz-agent-command` | `76bb0d12c7f37a1069457b86e99a2ec91b9f06d2e7f4b975824082f021a1fa53` |
| `goose-acp` | `86b7b4106b09d1b8081b9343a170cee059b0683572adb25238642ff1f79d4681` |

We listed and hashed the files without running vendor code. These checks
establish the package contents only. We did not establish independent
build provenance or runtime compatibility.

### Standalone build option for maintainers

We ruled out maintaining this build for [self-hosting](hosted-agents.md).
These details record the alternative we evaluated.

The [tagged bridge instructions](https://github.com/block/buzz/blob/desktop-v0.5.30/crates/buzz-acp/README.md)
and [CLI manifest](https://github.com/block/buzz/blob/desktop-v0.5.30/crates/buzz-cli/Cargo.toml)
identify two Rust targets. For a future trial, use a disposable unprivileged
builder with the full workspace at `dece76e7e28875b0fd24875fcb802150ef1abec0`
and the committed lockfile. The candidate build command is
`cargo build --release --locked -p buzz-acp -p buzz-cli`.
No source build was qualified in this release.

Prefer an upstream-maintained headless pair. Before adopting a separate
build, identify who will patch the retired bridge, pin the toolchain and
inputs, review dependencies, verify build provenance and record **new**
digests for both binaries. A matching version string cannot establish
equivalent behavior. Require [worker qualification](testing.md#qualify-a-dedicated-worker-release),
including sender denial, profile edits, signed replies with each supported
harness, protected routing, restart and offline rollback. Keep builds out
of operator installs.

## Buzz packaging decision, 17 December 2026

Keep [desktop-v0.5.30](https://github.com/block/buzz/releases/tag/desktop-v0.5.30)
at commit `dece76e7e28875b0fd24875fcb802150ef1abec0`. The [installer](releases.md#optional-private-prerequisites)
extracts two executables from the amd64 deb. Preflight checks
`buzz users set-profile` and the worker signs profiles directly via the relay HTTP API. It uses `buzz-acp` for
the persistent relay connection, sender checks and ACP child. Neither action
starts a desktop. [Qualification for #31](testing.md#v050-dedicated-goose-trial)
covers a signed threaded reply, sender checks and worker reselection.

I checked [Buzz App v1.0.19](https://github.com/block/buzz-app/releases/tag/v1.0.19)
at commit `8cdfc8845a26a85c3102eb344cb87846cfd70957`. Its
[CLI build](https://github.com/block/buzz-app/blob/v1.0.19/scripts/build-buzz-cli.mjs)
uses [revision](https://github.com/block/buzz-app/blob/v1.0.19/src-tauri/Cargo.toml)
`1d7cca83ec9a47de980c213c23489cd999549769` of block/buzz.
The 101464688-byte `Buzz_1.0.19_amd64.deb` matched GitHub's SHA-256
`d62a634528bde4b0c778b5ee924053098557c22d8f414a72384bbbf510353f95`.
Inspecting its data archive found `usr/bin/Buzz` and private binaries
`buzz`, `buzz-agent-command` and `goose-acp` under
`usr/lib/Buzz Foundation/bin/`. No `buzz-acp` was present. This rules out
a drop-in replacement. Archive inspection established neither an independent
build attestation nor runtime compatibility. No vendor code was executed.

For [#38](https://github.com/j2-ms/buzz-server/issues/38), repeat with
`dpkg-deb --contents FILE` on a hash-verified candidate and record both
upstream commits, extracted member digests and any attestations. Run the
[qualification procedure](testing.md#qualify-a-dedicated-worker-release)
including profile edits and signed reply readback before changing either pin.

## Platform decision

Defer both candidates in [#36](https://github.com/j2-ms/buzz-server/issues/36).
The project issue inventory showed no separate requests naming either platform
and the decision issue had no comments or reactions on 17 December. Demand
outside the tracker is unknown. The hosted workflow runs Ubuntu amd64.
No recurring disposable reboot setup was identified for either candidate.

- Ubuntu arm64 has the Ubuntu LTS Python and systemd baseline and
  [Goose arm64 builds](https://github.com/aaif-goose/goose/releases/tag/v1.60.2).
  The pinned Buzz release offers Linux amd64 only. Its Apple Silicon binaries
  cannot fill the missing Linux pair. A suitable upstream pair and repeatable
  arm64 guest are prerequisites.
- Debian amd64 is the better first trial if demand emerges. The existing
  CPU architecture and archive formats match. [Debian 13](https://www.debian.org/releases/trixie/release-notes/whats-new.en.html)
  ships Python 3.13 and systemd 257. Debian 12's system Python 3.11 misses
  the 3.12 floor. Verify dynamic libraries, systemd property serialization,
  credential delivery and cgroup behavior in a fresh Debian 13 guest.

Keep the managed platform check unchanged until repeated clean installs,
updates, first signed threaded replies and dedicated lifecycle including
reboot pass on the named OS and architecture. Start with Goose. Repeat
qualification separately for each additional harness.
