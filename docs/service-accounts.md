# Linux service accounts

Install and run the user-local management CLI from your unprivileged operator
login. Choose the account that will run the agent.

- **Same account.** Use your login's working `systemd --user` manager, with no
  second account or sudo. The agent shares your login's files and authority.
- **Dedicated account (recommended for isolation).** Run the agent under a
  pre-existing unprivileged account using the system manager. Privileged actions
  require explicit operator sudo. The dedicated `doctor` check runs without sudo.

The `owner` configuration field is a **Buzz public key**, separate from the
Linux account and generated agent identity.

## Dedicated account

Ask the host administrator to supply one dedicated account per agent, with a
nonzero UID/GID distinct from the operator, a real private mode-0700 home and
root-owned parent directories without group/world write access. Home paths use
letters, digits, underscores, dots, slashes and hyphens. The account must have no
sudo or other administrative authority. Linux with Python 3.12+, OpenSSL,
systemd's system manager and cgroup v2 is required. The operator needs ordinary
explicit sudo authorization for the fixed system-tool operations and target-UID
operations. Buzz Server installs no sudo policy or permission grant. It never
creates or retires accounts, configures login access, enables linger, or changes
a relay. No target login or user manager is required.

For an interactive command (stdin, stdout and stderr all terminals, without
`--json`), Buzz Server runs fixed `/usr/bin/sudo --validate` once before its first
sudo effect. Authentication uses the operator's existing policy and controlling
TTY; its human wait is separate from command deadlines. It holds the existing
mutation/installation locks during this wait and child cleanup; cancel with
Ctrl+C rather than killing the CLI. The CLI rechecks the binding after
authentication and makes its service safety checks after that wait. Effects
always use `sudo --non-interactive`: fixed system tools retain their 30-second
deadline and target operations 60 seconds.
Interactive provider setup retains direct terminal forwarding and no wizard deadline.

JSON and non-TTY calls never run interactive validation. They require existing
passwordless authorization for the exact effects or a usable cached timestamp.
For recovery, from the same operator terminal run `/usr/bin/sudo --validate`,
then retry the original command (including `--json` for automation). A cache
must apply to the later sudo process and its execution identity under local
policy. If validation is cancelled or fails, no privileged effect follows it.
If the cache expires between effects, the next effect fails without prompting; retained
state/journals support retry. A policy such as `timestamp_timeout=0`, or a
process-scoped timestamp that cannot be reused, may prevent this split from
working even after successful validation. Existing exact-effect NOPASSWD grants
can still support noninteractive/JSON operation; interactive validation itself
may require authentication under local policy. Native provider setup cannot use the
JSON/non-TTY fallback: its interactive validation must succeed too. If neither a
reusable timestamp nor existing passwordless authorization is available, the
dedicated-account route is unsupported.
Do not pipe passwords, run the CLI as root, or add/relax grants to work around it.
Doctor, account-plan, fleet, status/show/list and uninstall's system-manager removal
proof remain read-only and do not request sudo validation.

Run `buzz-server doctor --account ACCOUNT` from the operator login to check the
account layout and reachability of the system manager without sudo. Add
`--harness pi` to check the [host-installed Pi tools](pi.md#host-prerequisites)
and review their unattended access. Without this flag, the dedicated check
skips runtime tools. The administrator must verify the account's effective
permissions, including direct grants and group membership. Doctor doesn't
test provider credentials, relay admission or a live reply.
`account-plan --account ACCOUNT` is a read-only account-selection aid.

For a new dedicated agent, choose the harness at creation.

- `buzz-server create ID --account ACCOUNT` defaults to [Pi](pi.md).
  Pi can execute shell commands and read or change files without asking.
- `buzz-server create ID --account ACCOUNT --harness goose` uses the
  worker's pinned Goose. See [host-installed harnesses](harnesses.md) for
  other choices.
- `buzz-server create ID --account ACCOUNT --config /absolute/private.json`
  uses the harness and provider in the file. Put `--json` before the
  subcommand for the versioned stdout/stderr contract.

The prompt referenced by that JSON is read under the operator UID and transferred
on private stdin. Buzz Server selects the target tool and prompt paths.
Configure, inference setup, start, status, stop and delete then use the saved
binding, without repeating the account argument. See the [quickstart](quickstart.md).

The private operator binding records the account name, numeric UID/GID, target
data path and deterministic service ID. Keep it and the operator state directory.
Moving that directory changes the namespace and is unsupported. Before effects,
its ancestry must also prevent another UID from replacing the operator's unit
source path: directories belong to root or the operator, and writable ancestors
must be protected by a private operator ancestor or root-owned sticky directory.
The CLI also checks the current account mapping and trusted system manager's effective
unit: fragment path, execution identity/argv and absence of overrides. Corruption,
remapped accounts, foreign units and unverifiable stops fail closed. Fix conflicts
with the responsible administrator; a failed stop is never evidence of shutdown.
Keep the bound UID and GID reserved for their dedicated account while its unit is
installed. Systemd uses these numeric identities for launch and prompt access.

Native root-owned units live under `/etc/systemd/system/buzz-server-account-*.service`.
Ordinary explicit sudo invokes only fixed system tools for placement and control;
project Python and target-owned code never run as root. Target file operations and
provider setup run only at the bound target UID with a clean environment. The target
receives a worker-only archive and pinned tools, with private files/directories;
operator management code, credentials and unrelated account data are not copied
or made readable. Private installed tools are reused after ownership, layout,
mode and pinned-size checks; their bytes are hashed for transfer. Missing files
are acquired through the existing pinned archive verification and extraction path.

This is a Unix account boundary, not a sandbox. Agent tools retain that account's
permissions, including network access. Anyone able to execute as that UID can
read its prompts, keys and credentials. Interactive `inference configure`
attaches the target account to the operator's terminal. Do not use it
from your operator session if you suspect the account is compromised; ask the host
administrator to handle recovery. Target reports never select a privileged
command. Status reports system-service activity separately from runtime/provider
or Buzz verification. Starting enables the system unit at boot, and stopping
disables it. The [disposable VM results](https://github.com/j2-ms/buzz-server/issues/4#issuecomment-7202259824)
record operator logout, startup before login, an intentionally stopped agent and
identity retention on Ubuntu 24.04 and 26.04 amd64 using Buzz Server v0.3.0.

Create/install interruptions retain an operator binding and private retry journal.
Retry the same create command with the same account, harness and configuration.
The new default doesn't change the harness saved by an earlier attempt. A retained
binding reserves the ID. Stop/delete interruptions retain authority and state;
retry the same command. Do not erase journals or guess at root-owned unit removal.
`list` refuses incomplete lifecycles and directs you to retry them. Dedicated
`logs` and `restart` are currently unavailable; use status and explicit stop/start.

Delete verifies disabled autostart, stopped service and an empty cgroup before
removing the system unit. It retains the target identity, harness credentials,
home/work files, staged worker/tools, approved prompts and the private operator binding/removal
proof. It removes neither the Linux account nor past Buzz messages. The target
data location is beneath `HOME/.local/share/buzz-server-managed/NAMESPACE/ID`;
the CLI does not read retained credentials to verify deletion.

Uninstall refuses attached, incomplete, corrupt or unverifiably removed
dedicated bindings; finish delete first. Verified deleted bindings retain private
data while allowing CLI uninstall. Account remapping after deletion can still
require offline administrator inspection before uninstall.

### Maintain an existing agent

For a group with versioned workers, start with
`buzz-server maintain preview`. The [batch procedure](maintenance.md)
checks rollback files, requires a verified pilot and records interrupted
switches. Use [the sign-in queue](renew.md) separately for provider access.

Use these commands from the operator login for a named dedicated-account agent.

```sh
buzz-server status assistant
buzz-server worker upgrade assistant
buzz-server worker rollback assistant
```

`status` shows the selected worker and the worker systemd observed ready,
including the bundled Buzz and Goose versions. Check the harness field to
see which runtime the agent actually uses. Worker switches leave host-installed
Pi, pi-acp and Node in place. The worker version for an original installation
is unrecorded. `worker upgrade` compares local tool bytes to the hashes for the
current CLI's exact platform pins. It fetches missing or unverifiable packages
and stages a complete separate worker and tool set before stopping the service.
Rollback uses the retained bundle and requires no download. An agent
requested running is restarted. A stopped agent stays stopped. The switch
preserves the agent identity, configuration, harness setup and private state.
If startup fails, check `status` and use `worker rollback` to select the
previous payload. Retry an interrupted upgrade with the CLI that staged it.
An explicit `stop` cancels an unpublished switch or stops the installed unit.
Allow disk space for up to three worker payloads plus download and verification
scratch space. Root-owned payloads are under `/var/lib/buzz-server`.

Maintenance uses fixed sudo effects. For operators with exact-effect
authorization, staging uses `/usr/bin/install -d` and `/usr/bin/install -T`
under `/var/lib/buzz-server`, then `/usr/bin/cmp --silent`,
`/usr/bin/mv -T`, and `/usr/bin/sync -f`. Recovery can remove an interrupted
stage with `/usr/bin/rm`. Switching also replaces the staged unit in
`/etc/systemd/system` with `mv -T` and synchronizes that directory before
`systemctl --system daemon-reload`. All effects use existing operator sudo.

After the worker upgrade, approve an operator-owned prompt file with private
permissions such as mode 0600. The file must be UTF-8 and at most 64 KiB.

```sh
buzz-server prompt activate assistant --file /absolute/private/assistant.md
buzz-server prompt rollback assistant
buzz-server prompt clear assistant
```

`prompt activate` snapshots the file and selects that revision for the service.
Run it again to approve edits. Automatic retry and reboot use the selected
snapshot. Systemd loads it as a read-only credential for the bound account, and
the root-owned worker passes it directly to the adapter. The source file and its
surrounding directory stay private to the operator. `status` shows revision IDs.
To finish an interrupted activation, supply a file with the originally staged
bytes. Use `stop` before starting a new activation if the source has changed.
The harness can also load instructions from agent-writable configuration and
its working directory.
`prompt rollback` reselects the prior approved revision, and `prompt clear`
returns to the prompt from the agent configuration. Clear the active prompt
before rolling back to the original worker.

`buzz-server dependencies refresh` replaces the operator's private pinned tools
at their existing paths. Fixed system tools still take precedence when the
operator's CLI resolves a tool. CLI self-update, operator dependency refresh,
and per-agent worker upgrade are distinct operations.

### Change and verify an agent's charter

For instructions shared across roles, follow the [charter rollout](charters.md).
It uses these same approved snapshots. Each new selection replaces the
rollback slot. Finish or roll back an outstanding plan before making other
prompt, worker or configuration changes.

Use the agent's system prompt to change its instructions. These steps keep
the existing identity, profile, sender policy and provider setup. Replace
`assistant` with the dedicated agent's ID. Check the host, identity,
running state and **Buzz Server prompt source** first.

```sh
buzz-server status assistant
```

If the worker version is unrecorded, run `buzz-server worker upgrade assistant`
first. Use an operator-private directory and save the revised instructions
in a UTF-8 file with mode 0600. Include a harmless, observable change you can
check in a fresh thread. Keep the original file for recovery.

```sh
buzz-server prompt activate assistant --file /absolute/private/assistant.md
buzz-server status assistant
```

Check that status shows the approved snapshot revision returned by activation.
This overrides the configured prompt, including after `configure`. Editing the
file alone has no effect. A running agent restarts. A stopped one requires
`buzz-server start assistant` when you are ready. Confirm the same public key,
the running worker and a [new threaded reply](quickstart.md#first-reply)
that follows the revised instructions. Service readiness alone cannot verify
the behavior. For a previous snapshot use `prompt rollback`. To use the
configured prompt again run `buzz-server prompt clear assistant`.

For a public profile change only, run `buzz-server profile show assistant`.
Save the edited `name`, `about` and `avatar` fields in a private JSON file
and use `buzz-server profile set assistant --file /absolute/private/profile.json`.
To replace the full configuration including the fallback prompt, follow
the [configuration-file method](quickstart.md#configuration-file-method).

For a [worker upgrade](#maintain-an-existing-agent), check status again after
`buzz-server worker upgrade assistant`. Compare the selected and running
versions, identity and prompt revision, then repeat the reply check. If sudo
fails, inspect status, run `/usr/bin/sudo --validate` in the same operator
terminal and retry the same command. If denied, contact the administrator.

**Only to retire the agent**, verify the host and ID again. Run
`buzz-server stop assistant`, check `buzz-server status assistant`, then
`buzz-server delete assistant`. Confirm removal with `buzz-server list`.
The ID stays reserved and private data is retained.

### Diagnose a silent agent

`buzz-server status assistant` shows systemd state and the dedicated worker's
last observations. Worker readiness concerns the local adapter process.
Profile publication confirms that the relay accepted the profile write.
Connection and harness observations come from a fixed set of messages in the
pinned adapter. `unknown` means Buzz Server has no observation for that stage.
The system manager can drop older worker observations on restart or reboot.
Observations are marked historical when the worker is no longer current or the
observation is older than 15 minutes.

Use the stage and next step printed by status if the worker retries or fails.
For a deliberate stop, start the agent when it is meant to be active. For a
running agent, check [routing and provider setup](quickstart.md#if-no-reply-appears).
After reading a new reply from this identity in the original Buzz thread, run
`buzz-server diagnostics confirm-reply assistant`. That records the operator's
confirmation time for the running worker. A restart or reconfiguration makes
that confirmation historical. The command takes no message or credential
details. Routine status does not send messages or call providers.

For Goose recovery onto a clean host, see [Back up and restore a dedicated Goose agent](recovery.md).
That procedure doesn't cover Pi sessions or provider settings.

## Same-account alternative

Omit `--account` to keep the existing CLI, data layout and `systemd --user`
services under the invoking account. This is explicitly nonisolated from that
login's other files and authority. `doctor` without `--account` retains the user
manager and runtime checks, including existing `--config` scripts. This route
requires a functioning user session/manager; arrange persistence separately with
the administrator if needed. The CLI grants no sudo and changes no linger policy.
Read the current setting with `loginctl show-user ACCOUNT --property=Linger`.
Without linger the user manager can stop after the last login ends. Enabling
linger with `loginctl enable-linger ACCOUNT` is an explicit administrator action.
Existing guided creation, JSON/config-file commands and same-account update and
uninstall remain available. Same-account unit refresh on start differs from the
frozen dedicated worker/tool payload described above.

For either route, follow the [quickstart](quickstart.md#create-and-configure)
from preflight and creation through provider setup, relay admission and a
first reply.
