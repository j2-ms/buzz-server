# Selecting headless runtimes and hosts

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
