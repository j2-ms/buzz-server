# Install, update or remove Buzz Server

| I need to… | Start here |
| --- | --- |
| Install on a new host | [First install](#first-install) · [Find the launcher](#find-the-launcher) · [Check my tools](#runtime-preflight) |
| Upgrade an existing host | [Before upgrading](#before-upgrading) · [Update the CLI](#update-the-cli) · [Control offers](#control-update-offers) |
| Review access and downloads | [Installer trust](#verify-the-download) · [Private tools and checksums](#optional-private-prerequisites) · [Custom paths](#custom-paths-and-automation) |
| Retire or replace an installation | [Uninstall and retained data](#uninstall-the-cli) · [Move from a source installation](#move-from-a-source-installation) |

Install from an unprivileged Linux login with `/usr/bin/python3` 3.12+.
The README bootstrap command also uses Bash and curl, and its HTTPS downloads
use the system CA bundle. The CLI installs in user-local directories without
sudo or a systemd session. Runtime requirements depend on the
[chosen account route](service-accounts.md).

## Before upgrading

If you used the Remote agents plugin, [revoke management access](desktop.md)
before accepting an update or reinstalling. The new CLI cannot revoke old
SSH keys or stop a running listener. Existing agents and signed grants need
no conversion. Keep using the same operator, prefix and state directories.

**Finish an interrupted creation first.** Run `buzz-server` to find work
in progress. Use the exact CLI build you started with and run
`buzz-server setup scout` with your agent ID. The staged worker must match
that build. Once the agent is saved and stopped, you can upgrade before
continuing model setup or admission.

**For scripts** the v1 JSON envelope remains the same. A missing state
directory now gives `buzz-server --json list` exit status 1 and
`state_missing` on stderr. The command no longer initializes state or
reports a successful empty list in that case. Use
`buzz-server --json fleet` to check coverage and inspect readable agents.

### Moving from v0.13.0 to v0.14.0

Finish any adoption, recovery, move or worker upgrade with the original CLI.
Keep it for backups made with that version. Recovery requires a matching CLI.
[Update the operator CLI](#update-the-cli) and check `buzz-server --version`.
This leaves identities, grants, private state and running workers in place.
Existing agents keep one session per channel and automatic core memory injection.

To [change either setting](quickstart.md#channel-sessions-and-core-memory),
upgrade an older dedicated worker first with `buzz-server worker upgrade ID`.
For [standalone adoption](adopt.md), set the choices in `pi.json` and compare
the preview with the original launch. The source record doesn't supply them.
Check `configuration` in `buzz-server --json status ID` before starting.

An older worker cannot enforce non-default settings. Before rolling back to
one, explicitly restore `"session_policy": "channel"` and `"memory_enabled": true`
with `configure ID --config`. If that would mix unrelated threads or expose
unwanted context, leave the agent stopped instead. Do not use an older CLI
to manage records written by v0.14.0.

### Moving from v0.12.0 to v0.13.0

Finish any recovery, move or interrupted worker upgrade with the original
CLI. Keep it for backups made with that version: recovery requires a matching
CLI. [Update the operator CLI](#update-the-cli), then check `buzz-server --version`
and `buzz-server adopt --help`. Updating leaves existing identities, grants,
private state and running workers in place. It does not install Pi or move agents.

To [adopt a standalone agent on Pi](adopt.md), use v0.13.0 throughout the
handover and any return to the original worker. Keep the original host
recoverable. Sessions, files and provider logins do not move with the identity.
If the agent has a full owner grant, decide whether to trust the destination
and its backups **before transfer**. Removing a worker cannot revoke that grant.

> [!WARNING]
> **Keep the approved inputs until staging completes.** If setup stops before
> the service is ready and you lose those inputs, there is no cancellation
> command. The ID, account and public key stay reserved. Keep the destination
> offline and follow the [interruption guide](adopt.md#after-an-interruption).

Once staged, [exclude Pi before restarting the original](adopt.md#return-to-the-original).
Review changes made during the trial; returning does not merge them. If you
cannot verify that only one copy can run, keep both offline.

### Moving from v0.11.0 to v0.12.0

Finish any [recovery or move](recover.md) or interrupted worker upgrade
with the original CLI first. The receiving CLI must match the version that
created the backup. Keep the verified v0.11.0 CLI available for backups
made with it.

Updating the operator CLI leaves running agents, staged dedicated workers
and external runtimes in place. After updating, check the CLI version and
preview the work ahead. These commands stay local and leave services alone.

```sh
buzz-server --version
buzz-server fleet --attention
buzz-server maintain renew preview
buzz-server maintain preview
```

Use [private sign-in queues](renew.md) for reminders and
[worker plans](maintenance.md) for eligible dedicated agents. Review
[shared charter changes](charters.md) separately. Finish or roll back one
plan before changing the same agents in another.

After a v0.12.0 switch, older CLIs may reject the deployment record even
if the prior worker or prompt is selected again. Keep the v0.12.0 CLI to
manage these agents. Use the original plan's rollback command to restore
the previous selection.

## First install

1. [Run the installer](../README.md#install-the-latest-stable-cli)
   as your operator. It downloads the latest stable release. To inspect
   the installer before running it, use the manual steps below.
2. Run [`buzz-server setup`](quickstart.md) for a dedicated Pi agent. The
   guide checks the account and host tools. Installation by itself starts
   no agents. If the shell can't find the command, [find the launcher](#find-the-launcher).

### Verify the download

For manual review, save `install-buzz-server.py` from the
[stable release](https://github.com/j2-ms/buzz-server/releases/latest)
in a private directory. Compare its size and `sha256sum` with the asset
details. After verifying the file, run `/usr/bin/python3 -I install-buzz-server.py`
from that directory.

The README command waits for curl to finish before running the bootstrap.
It trusts GitHub and the release publisher. If you need a separate source
review, compare the installer with `scripts/bootstrap.py` at the release tag.

Both bootstrap and updater pin `repos/j2-ms/buzz-server`. Neither supports an
endpoint or repository override.
The first-install asset is **install-buzz-server.py**, published from the standalone,
versioned `scripts/bootstrap.py`. It imports no Buzz Server code before verifying
the downloaded zipapp. Review the bootstrap itself before trusting it.

Bootstrap and updater use the same anonymous standard-library transport. No `gh`,
login, credential files, netrc or inherited authentication is used. Metadata starts
only at `https://api.github.com/repos/j2-ms/buzz-server/releases/latest`.
The binary starts independently at
`https://github.com/j2-ms/buzz-server/releases/download/vX.Y.Z/buzz-server.pyz`,
constructed from the validated stable numeric version and fixed asset name.
A supplied `browser_download_url` must equal that exact URL. REST asset endpoints
are not used for binary acquisition because they may return JSON metadata.

Downloads use direct HTTPS with TLS certificate/hostname verification and the
Ubuntu system CA bundle, `/etc/ssl/certs/ca-certificates.crt` (provided by
`ca-certificates`). Proxies and ambient TLS/config/credential overrides are excluded.
Each request has a 30-second total process deadline (including DNS, TLS, redirects
and body reads), a 10-second socket timeout and at most four redirects. Metadata
redirects stay on `api.github.com`; binary redirects allow only `github.com` and
`release-assets.githubusercontent.com`. Every destination requires HTTPS, no
userinfo or fragment, and default port or 443. There are no retries or alternate
endpoints. Metadata is limited to 1 MiB and the app to its exact declared size,
up to 8 MiB. Rate limits, private repositories and unavailable assets fail closed
with sanitized errors. Temporary downloads are private and removed on ordinary
failures or interruption; after a forced kill an abandoned private
`buzz-first-install-*` directory may need manual removal. Verified zipapp execution
retains the scrubbed child environment and existing installation output contract.

The bootstrap requires a stable numeric `vX.Y.Z`, `draft=false`,
`prerelease=false`, exactly one `buzz-server.pyz`, and GitHub's `sha256:` asset
digest. It verifies exact size, hash, ZIP structure and matching embedded version
before the first execution. No prerelease or draft is used as the stable channel.
GitHub’s digest checks integrity. It provides no independent publisher signature.

### Custom paths and automation

Supply `--prefix`, `--state-dir` and `--unit-dir` to the bootstrap for custom
locations. Only nonsecret directory paths belong in these arguments. Defaults
are `$HOME/.local/buzz-server-cli`, `$HOME/.local/share/buzz-server` and
`$HOME/.config/systemd/user`; ambient XDG overrides are deliberately ignored by
the bootstrap. Use the same explicit global state/unit arguments for subsequent
CLI operations when using custom locations. `--json` preserves the v1 CLI stdout/
stderr envelope and suppresses prose. The installed CLI serializes mutations
with its existing prefix lock; a failed download never activates code. Retry the
same prefix and directory arguments after interruption.

For a standard installation, your home, `~/.local` and `~/.local/bin` must be
real directories owned by you and free of group and other write bits. During
an interactive install, Buzz Server can remove just those two write bits from
an otherwise valid `~/.local/bin` after you approve the exact path and mode
change. Declining preserves the directory and prints the scoped command for
manual correction.

The interactive consent prompt has no bootstrap time limit; downloads and probes
have their own limits. The noninteractive bootstrap gives the verified installer
10 minutes. If it times out, Buzz Server may already be installed. Retry the
same command to finish.

The prefix must be private and empty on first installation, with no symlink
components. Do not use a source installation's prefix. An already verified offline
`buzz-server.pyz` still supports:

```sh
/usr/bin/python3 -I buzz-server.pyz install --prefix "$HOME/.local/buzz-server-cli"
```

### Find the launcher

The default installation adds `~/.local/bin/buzz-server`. If the shell cannot
find `buzz-server`, open a fresh login shell. Check the launcher directly:

```sh
"$HOME/.local/bin/buzz-server" --version
```

If that succeeds, ensure `$HOME/.local/bin` is on your login shell's PATH.
For a custom prefix, use that prefix's `bin/buzz-server`. The version check is
offline and independent of runtime preflight.

### Optional private prerequisites

The installer manages the pinned Buzz pair and Goose. A dedicated worker
includes these tools even when it uses another harness. For a dedicated
Pi agent, `buzz-server setup` offers a separate [shared installation of
Pi, pi-acp and Node.js](pi.md#host-prerequisites) with explicit operator
sudo. The host administrator approves the sources and maintains that installation.

Default installation downloads only verified Buzz Server. If tools are missing
and the installer has a terminal, installation lists missing tools and
asks `Install missing tools? [Y/n]`. Add `--verbose` to see roles,
pinned sources, versions and private destinations. Declining leaves the CLI
installed. When bootstrap input is piped, it reopens the controlling terminal for consent if output is terminal-bound. Noninteractive and `--json` invocations never prompt.

Both the bootstrap and the verified zipapp's `install` command accept mutually
exclusive `--install-dependencies` (explicit noninteractive consent) and
`--skip-dependencies` (suppress prompts). For example, pass `--install-dependencies` to the downloaded bootstrap, or retry
an already verified local artifact:

```sh
/usr/bin/python3 -I buzz-server.pyz install --prefix "$HOME/.local/buzz-server-cli" --install-dependencies
```

Use the original `--state-dir` and `--unit-dir` global arguments when customized.
Managed downloads refuse root and allow **Ubuntu 24.04 and 26.04 amd64**. On
compatible other Linux hosts, install compatible upstream tools manually in
`/usr/local/bin`, `/usr/bin` or `/bin`. No ambient PATH is searched. Existing system
tools take precedence, then private tools in the installation's bound
`STATE_DIR/tools/bin`. That directory accepts only regular, account-owned,
mode-0700 `buzz`, `buzz-acp` and `goose` files; symlinks, unsafe permissions and
unknown entries fail closed. Child PATH uses the same fixed system paths followed
by that validated private directory. A configured absolute Goose command remains
supported.

Downloads use direct verified HTTPS without proxies, inherited authentication or
TLS overrides. Public upstream assets are not rehosted. Exact full-file size and
SHA-256 are checked before parsing or executing anything:

| Upstream file | Bytes | SHA-256 |
| --- | ---: | --- |
| [Buzz_0.5.30_amd64.deb](https://github.com/block/buzz/releases/download/desktop-v0.5.30/Buzz_0.5.30_amd64.deb) | 120825052 | `1834e4db989637a800e481d48ea2d0a743d31d62bcb9d0361ca8d253828324d6` |
| [goose-x86_64-unknown-linux-gnu.tar.gz](https://github.com/aaif-goose/goose/releases/download/v1.60.2/goose-x86_64-unknown-linux-gnu.tar.gz) | 63566822 | `5f6e463621a8428617ae4870eecee7a00a253e9bbfccb6340dfaa4f0ec2aaf32` |

Only exact regular `usr/bin/buzz` (18855512 bytes), `usr/bin/buzz-acp`
(18202248 bytes) and `./goose` (213003128 bytes) are copied into private staging.
Buzz's deb is read using `/usr/bin/dpkg-deb --fsys-tarfile` with finite output and
time limits. No package installation, postinst, vendor script, archive path
extraction or link following occurs. Tar reading and decompression are bounded;
ordinary unrelated files/directories are ignored, while links, traversal and
extended metadata records are refused. Allow roughly 1 GiB of temporary disk
space for staging. Offline help probes check Buzz profile operations, required
buzz-acp flags, `goose acp` and `goose configure` before any tool is published.
All necessary packages stage successfully before publication. Only missing tools
are published; existing external or valid managed binaries are never replaced.
The installer does not hold the Store lock while waiting for consent. It rechecks
the approved tools before acquiring them, and holds the lock during staging and
publication to serialize cooperating acquisitions.

On dependency failure the working Buzz Server install remains. Output reports
exactly which tools were published, remaining missing tools and a safe retry
message. JSON keeps its v1 envelope: successful application installation has
`ok: true`, with `dependencies_installed`, `missing_runtime_tools`,
`runtime_tool_paths` and a non-null `dependency_error` when optional acquisition
fails. Retry `install --install-dependencies` with the same prefix/state/unit
arguments. That retry clears abandoned private staging under `STATE_DIR/tools/`
and completes only the missing tools. The `.stage-*` namespace there is reserved
for installer scratch; do not store operator data in it.

Tool detection checks availability. Verify upstream artifacts and check
compatibility on a fresh host separately from synthetic tests. Provider and
relay readiness require their own checks.

Managed downloads and private agent state remain on application uninstall.
Dependencies have no manifest, background acquisition or update mechanism.
Private-tool cleanup is a separate deliberate operation: stop all agents using
them, inspect the installation's original bound state directory, and remove only
its `tools` directory when those binaries are no longer needed. Never remove the
state root or agent directories to clean up dependencies. After a forced kill,
abandoned private `STATE_DIR/tools/.stage-*` directories may also need removal
once no install is running.

### Runtime preflight

For a same-account agent, run `buzz-server doctor` from your operator login
with a working systemd user manager. It checks local tool interfaces using the
standard tool lookup. Guided creation uses that lookup and needs no agent JSON.
If you have an [agent JSON file](quickstart.md#configuration-file-method) with
an explicit absolute `harness.command`, run `buzz-server doctor --config FILE`
to check and report that Goose executable.

For a dedicated agent, run `buzz-server doctor --account ACCOUNT`. It checks
the pre-existing account's layout and system manager reachability without sudo.
Add `--harness pi` to check the external tools for Pi. Both
`doctor` routes leave provider credentials, relay access and replies untested.
Continue with [agent setup](quickstart.md#create-and-configure).

## Upgrade and remove

### Update the CLI

Read [Before upgrading](#before-upgrading) first. For a source installation,
use [the conversion procedure](#move-from-a-source-installation). To check
for and apply the latest stable release now, run this as the same operator.

```sh
buzz-server update
```

Check `buzz-server --version` afterwards. Updating the CLI leaves private
runtime tools and running services in place. For dedicated workers, follow
[the single-agent procedure](service-accounts.md#maintain-an-existing-agent)
or [preview and pilot a batch](maintenance.md).

`--json` before the subcommand preserves the v1 stdout/stderr contract.
Run `buzz-server` in a terminal for a local view of pending setup and agents
that need attention. Without a terminal, a bare invocation still prints just
the version. Help, `-v`, `--version` and `version` stay offline. Add
`--verbose` for more detail in human reports. It leaves JSON unchanged.
Built-in update checks and downloads use the same fixed anonymous HTTPS contract
as the bootstrap above. No GitHub login or default credential file is consulted.
Offline, rate-limit or unavailable-release
errors leave the previous CLI usable. Explicit updates report the applied version
change, that the installed version is current, or a sanitized failure. Interactive
updates show progress before checking, downloading and verifying, and activating.
Offers stay quiet until a newer release is available, then show download and
activation progress after consent.
An already verified local artifact can also run `install --prefix SAME_PREFIX`.
An active installation cannot downgrade.

### Control update offers

| To… | Run |
| --- | --- |
| Stop interactive offers | `buzz-server update --auto off` |
| Allow offers when due | `buzz-server update --auto on` |

Changing this preference leaves the installed version alone.

On a fresh first install, interactive update offers are enabled. Existing installs
retain their stored on/off preference unchanged; `update --auto on/off` now controls
interactive offers only. There is no timer, detached probe, unattended download or
activation in this version. The old private probe command is a no-op; legacy cache
and lock files remain recognized by the installation inventory. If migrating from
an unpublished build with background updates, run `buzz-server update --auto off`
using that installation before upgrading. Old code already in memory keeps its
old behavior; the new CLI cannot replace it. After upgrading, use `update --auto on`
if you want the new interactive offers.

With offers enabled, only `create`, `configure`, `start` and `restart` can
offer a verified upgrade before running. Inspection, stops and the guided
setup stay free of update prompts. All three streams (stdin, stdout and
stderr) must be terminals, so offers
skip JSON and redirected invocations and avoid interrupting scripts.
Only `y` or `yes` (case insensitive, surrounding whitespace ignored) accepts;
EOF and every other answer decline. The exact checked version, asset ID, digest
and size bind the download. The first eligible command checks when due. That
metadata attempt starts the 24-hour interval even if you decline, an outage
prevents a result, or the CLI is already current. `buzz-server update` checks
immediately regardless of the interval or offer preference. If a confirmed update
cannot be applied, a brief diagnostic explains how to retry. The original command
then runs once with the installed CLI. Ctrl-C aborts before dispatch.
Workers, `doctor --account`, `account-plan`, explicit maintenance commands,
root, source invocations and invalid
installation bindings also skip offers.

### What happens during activation

Accepted activation executes the verified immutable new zipapp with the original
arguments once. It does not restart workers. Exec failure reports a command error
without dispatching the old CLI; the verified active pointer remains committed,
so retry the command through the launcher. Only accept if you trust everyone who
can publish releases in the repository to run code as this Linux account. The
asset digest checks bytes against GitHub metadata, not an independent signature.

The stable launcher resolves an immutable versioned zipapp before execution.
Activation replaces one symlink; foreground upgrades never restart live agents.
Old payloads remain until uninstall so running workers can reopen their original
code. This uses disk space for each upgrade. Eligible due offers validate the
installed archives before prompting. Lifecycle commands and release mutations
share a prefix lock, with a 10-second acquisition limit; state operations also
use the existing state lock.
Metadata requests, consent reads and downloads hold no lifecycle lock; activation
revalidates the binding, version, preference and exact downloaded artifact under
a short write lock.

### Uninstall the CLI

**Plan for downtime.** This stops and removes managed same-account services.
Keep a verified installer and backups if you intend to restore them. To
pause one agent, [stop it or put it on hold](fleet.md#block-restarts-for-one-agent)
instead. Check these prerequisites before uninstalling.

1. [Retire legacy Remote management](desktop.md) if you used it. A remaining
   management unit blocks uninstall.
2. If you scheduled [monitoring](monitor.md), arrange replacement coverage
   first. Run `buzz-server monitor disable` to remove its timer and service.
   Private settings remain.
3. [Retire dedicated agents](service-accounts.md#retire-a-dedicated-agent)
   only when you intend to remove them from management. Uninstall checks
   the bindings under the installation and state locks before touching
   user units or payloads. Attached, incomplete, corrupt or unverifiably
   removed bindings block uninstall. Finish any interrupted deletion.
   The original binding, removal proof and private agent files remain.

When you are ready to remove this installation, run the following as its operator.

```sh
buzz-server uninstall
```

For same-account agents, uninstall preflights every managed user unit in the bound state/unit directories,
then verifies stop, disable and empty cgroups before removing managed units and
installation payloads. Unknown ownership, overrides, unsafe files or unknown stop
state block removal. A later failure can leave some agents stopped; retry after
resolving the problem. Keys, definitions, prompts, agent state, accounts and
external tools are retained. A small private installation tombstone and lock files
remain for safe same-prefix reinstall; interactive offers reset to off. Same-prefix
reinstall preserves that off preference; only a fresh prefix defaults to on. Foreign
files in the prefix block installation/removal rather than being deleted.
Reinstall to the same prefix and directories, then `start ID` to restore a unit
with its original identity. After a completed uninstall you can use an older,
verified artifact to roll back only if it can read the retained state.
Check [version compatibility](#moving-from-v0110-to-v0120) first.
Keep a known-good artifact for recovery. Deleted agent definitions cannot be
recreated this way.

### Move from a source installation

For legacy/source installations, stop agents with the existing CLI first, install
the release into a new empty prefix using the same state/unit directories, and
start each agent from the new CLI to refresh its unit. This is an explicit local
conversion, not a host migration. The source installer remains for development;
it does not provide immutable payloads or release update support. Do not run it
over a release prefix.

## Maintainer build and publishing gate

Building a candidate? Use the [maintainer checklist](releasing.md).
