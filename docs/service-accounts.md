# Linux service accounts

Run `buzz-server` from your unprivileged operator login. Choose which
Linux account will run each agent.

| Route | Service manager | Access |
| --- | --- | --- |
| [Dedicated account](#dedicated-account) (recommended for isolation) | System unit, controlled through explicit operator sudo | One pre-existing unprivileged account per agent |
| [Same account](#same-account-alternative) | Your `systemd --user` manager, no sudo | Shares your login's files and authority |

The `owner` field is your **Buzz public key**. The agent gets its own
Buzz identity. Neither key selects a Linux account.

Already running a dedicated agent? [Upgrade its worker](#maintain-an-existing-agent),
[change its charter](#change-and-verify-an-agents-charter),
[diagnose a silent agent](#diagnose-a-silent-agent) or
[retire it](#retire-a-dedicated-agent). For expiring provider access,
use the [sign-in queue](renew.md).

## Dedicated account

### Before creating the agent

Ask the host administrator to verify these prerequisites.

- Linux with Python 3.12+, OpenSSL, systemd's system manager and cgroup v2.
- A dedicated account with a nonzero GID and a nonzero UID distinct
  from the operator's. Check its groups and direct grants. It must have no sudo
  or other administrative authority. Reserve those numeric IDs while the
  unit is installed. Systemd uses them for launch and prompt access.
- A real private mode-0700 home with root-owned parent directories and no
  group or world write access. Home paths use letters, digits, underscores,
  dots, slashes and hyphens.
- Existing [operator sudo authorization](#operator-sudo) for the fixed
  system tools and operations as the dedicated UID. The dedicated account
  needs neither a login session nor a user manager.

Buzz Server creates no Linux accounts, login access, sudo policy or relay
permissions. Review what the account can reach, including network services.
**Pi can execute shell commands and read or change files without asking.**
Anyone able to execute as the dedicated UID can read its prompts, keys
and credentials.

**Sharing the host?** Agree on memory, swap, CPU and task ceilings with your
administrator. After creation or adoption staging, [set the worker's
limits](limits.md) while it's stopped. Check them after the first start
with `buzz-server limits show assistant`. A manual systemd override
blocks management.

### Create and check the stopped service

For Pi with a direct OpenAI-compatible endpoint, use
[`buzz-server setup`](setup.md#from-your-terminal-to-a-thread).
It checks the account, offers to prepare shared tools and installs a
versioned worker with a private, approved snapshot of your instructions.
You can leave it stopped at the admission step and come back with
`buzz-server setup assistant`. Continue with the same ID after a lost
connection. Setup keeps an existing agent's key, instructions and sender
access. An existing agent with a different harness stays on that harness.

#### Individual commands and alternative harnesses

Replace `assistant` and `buzz-assistant` throughout with your chosen agent
ID and Linux account. Run this read-only check from the operator login
to see the proposed unit and target data directory.

```sh
buzz-server account-plan --account buzz-assistant --id assistant
```

Choose **one** harness. Run the corresponding preflight and resolve any
failure before creating the agent. Neither check requests sudo.

| Harness | Preflight | Guided creation |
| --- | --- | --- |
| [Pi](pi.md#host-prerequisites), the default | `buzz-server doctor --account buzz-assistant --harness pi` | `buzz-server create assistant --account buzz-assistant` |
| Bundled Goose | `buzz-server doctor --account buzz-assistant` | `buzz-server create assistant --account buzz-assistant --harness goose` |

Both checks cover account layout and system manager reachability.
`--harness pi` also checks host tools from your operator login.
[Prepare missing tools](pi.md#prepare-once-and-check-each-account) once.
To check launcher permissions as the dedicated account, use your
existing operator sudo access.

```sh
buzz-server doctor --account buzz-assistant --harness pi --check-access
```

These checks leave live tools, provider access, relay admission and
replies untested. See [other harnesses](harnesses.md) or use the
[configuration-file method](quickstart.md#configuration-file-method)
to select the harness and provider in JSON. The CLI reads the prompt
as the operator and transfers it over private stdin. It selects target
tool and prompt paths. Put `--json` before the subcommand for structured
output.

After creation, check `buzz-server status assistant` for the account and
stopped service. Add `--verbose` for the public key and worker details.
Later commands use the saved binding.

**Worker version unrecorded** can be normal after the individual `create` command.
To install a versioned worker, use the [single-agent upgrade](#upgrade-one-worker).

Starting enables the system unit at boot. Stopping disables it.
Interactive `inference configure` attaches the dedicated account to your
terminal. If you suspect compromise, skip setup and contact the host
administrator.

- For direct access, [configure Pi](quickstart.md#configure-pi) or
  [configure Goose](quickstart.md#configure-goose) in a private terminal.
  Then [check relay admission and start](quickstart.md#admit-the-key-and-start)
  and [verify a fresh reply](quickstart.md#first-reply).
- For [Iron Proxy](iron.md), keep Pi stopped and skip direct sign-in.
  Follow the protected route through first start and traffic verification.

### Restart the same worker

Wait for active work to finish. A restart can interrupt a reply.

```sh
buzz-server restart assistant
```

This requests one stop, verifies that the service is disabled and its
processes have exited, then starts the same identity with its selected
worker, instructions and access rules. It enables automatic starts at
boot, even if the agent was stopped. Use `buzz-server stop assistant`
to leave it offline. A hold or unfinished change can block a restart.

If the stop cannot be confirmed, the CLI requests no start. If startup
or your terminal connection fails, check before retrying. Systemd may
still be trying to start the service.

```sh
buzz-server status assistant --verbose
```

An older reply cannot verify the new process. [Check a fresh
reply](first-reply.md) when you need that assurance. Use
[status](#diagnose-a-silent-agent) for diagnostics. Dedicated `logs`
is unavailable.

### Maintain an existing agent

Replace `assistant` with the agent ID. Check the host, account, public
key, harness, requested state and observed service before making a change.

```sh
buzz-server status assistant --verbose
```

| What you see | Next step |
| --- | --- |
| **Worker version unrecorded** | The original installation can run without a recorded version, even after a CLI update. [Upgrade just this worker](#upgrade-one-worker) before using approved snapshots or including it in a batch. |
| Selected worker and tool versions | To upgrade one agent, use the procedure below. For a group, run `buzz-server maintain preview` and follow the [pilot and rollback procedure](maintenance.md). |
| An interrupted plan | Follow the existing [worker](maintenance.md), [charter](charters.md) or [renewal](renew.md) plan's recovery steps before making other changes. |

An [operator CLI update](releases.md) leaves dedicated workers in place.
`buzz-server dependencies refresh` replaces the operator's private pinned
tools at their existing paths. Fixed system tools still take precedence
when the CLI resolves a tool.

#### Upgrade one worker

Use the CLI release you intend to deploy. Allow space for up to three
worker payloads under `/var/lib/buzz-server` plus download and verification
scratch space. Check that the agent is idle and you can interrupt it.
A switch restarts an agent set to run, even if it was retrying.
An intentionally stopped agent stays stopped. If you want it to stay
offline, stop it explicitly and verify shutdown first.

```sh
buzz-server worker upgrade assistant &&
buzz-server status assistant --verbose
```

The CLI compares local tools with the exact platform pins, fetches missing
or unverifiable packages and stages a separate worker and tool set before
stopping the service. Identity, configuration, harness setup and private
state remain. Host-installed Pi, pi-acp and Node stay in place.

With [`selected` senders](quickstart.md#sender-policy), a worker switch checks
the candidate's support and pinned `buzz-acp` before replacing the service.
An older worker that supports `allowlist` alone cannot enforce `selected`.
Rollback to that worker is refused. Keep the current worker and ask the host
administrator to verify the pinned tools if the check fails. Changing to
`owner-only` would let every verified same-owner peer wake the agent.

Check the **selected worker** and its bundled Buzz and Goose versions.
For a running agent also check **running worker**, the same public key
and prompt revision, then [verify a new reply](quickstart.md#first-reply).
For [Iron](iron.md#verify-an-existing-route), verify traffic again.
For a stopped agent confirm it stayed inactive. Defer live checks until
its next intended start.

- **Interrupted upgrade.** Check status and retry with the CLI that staged
  the change. An explicit `buzz-server stop assistant` cancels an unpublished
  switch or stops the installed unit.
- **Undo a completed switch.** If startup fails, inspect status first.
  To reselect the retained payload without downloading, run
  `buzz-server worker rollback assistant` and repeat the checks above.
  A worker must preserve required Iron routing, ownership grants and
  sender policy. Returning to the original worker requires clearing any
  approved prompt first. Review the configured fallback before doing so.
  Keep the current CLI to manage the deployment after rollback.

### Change and verify an agent's charter

For instructions shared across roles, use the [charter rollout](charters.md).
It uses the same approved snapshots. Each new selection replaces the
previous rollback slot. Finish or roll back an outstanding plan before
changing prompts, workers or configuration.

For one dedicated agent, use its system prompt. This preserves identity,
profile, sender policy and provider setup. Replace `assistant` with the ID.

1. Confirm the host. Run `buzz-server status assistant --verbose`. Check the identity,
   requested state and **Buzz Server prompt source**. If the worker version is
   unrecorded, [upgrade it](#upgrade-one-worker) first.
2. Save the instructions in an operator-owned private UTF-8 file (mode
   0600, at most 64 KiB) inside a private directory. Include a harmless
   change you can observe in a fresh thread. Keep the original for recovery.
3. Check that work can be interrupted. A running agent restarts.
   Substitute the actual path and approve the snapshot.

   ```sh
   buzz-server prompt activate assistant --file /absolute/private/assistant.md &&
   buzz-server status assistant --verbose
   ```

4. Match the approved snapshot revision in status to the revision returned
   by activation. A stopped agent stays stopped. Defer the live check
   until its next intended start. For a running agent, confirm the same
   public key and running worker, then [request a new threaded reply](quickstart.md#first-reply)
   that follows the changed instructions. Local readiness alone cannot
   prove behavior.

Systemd loads the snapshot as a read-only credential for the dedicated
account. The worker passes it directly to the adapter. The operator's
source file and directory stay private. The snapshot overrides the
configured prompt across `configure`, retries and reboots. The harness can
also load instructions from agent-writable settings and its working directory.

| Intent | Choose one action, then repeat the checks |
| --- | --- |
| Approve later edits | Run `prompt activate` again. Editing the file alone has no effect. |
| Recover an interrupted activation | Retry with the original file bytes. If the source changed, stop the agent before starting a different activation. |
| Restore the prior approved snapshot | Run `buzz-server prompt rollback assistant` if there is a previous revision. |
| Use the configured prompt | Review it first, then run `buzz-server prompt clear assistant`. |

For a public profile change only, run `buzz-server profile show assistant`.
Save the edited `name`, `about` and `avatar` fields in a private JSON file
and use `buzz-server profile set assistant --file /absolute/private/profile.json`.
To replace the full configuration including the fallback prompt, prepare
the [configuration file](quickstart.md#configuration-file-method) with
the original harness. Use `buzz-server configure assistant --config /absolute/private/agent.json`.
Both edits can restart a running agent.

For further maintenance, see [worker upgrades](#maintain-an-existing-agent),
[sudo recovery](#operator-sudo) and [retirement](#retire-a-dedicated-agent).

### Diagnose a silent agent

`buzz-server status assistant --verbose` shows systemd state and the dedicated worker's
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
Run [`buzz-server check assistant`](first-reply.md) for a new signed thread
check. If you confirmed a reply by sight alone, you can record that instead
with `buzz-server diagnostics confirm-reply assistant`. Skip manual confirmation
after a signed check. A restart or reconfiguration makes the evidence
historical. Routine status does not send messages or call providers.

If a move or recovery is necessary, choose the procedure for
[dedicated Pi](recover.md) or [dedicated Goose](recovery.md). Their
backups and provider setup differ.

### Retire a dedicated agent

Use [a hold](fleet.md#block-restarts-for-one-agent) to temporarily block
managed restarts. For a Pi move, [retire the held source](recover.md#retire-the-held-copy)
through the recovery procedure.

For permanent removal from management, confirm you're on the right host.
Check the ID and Buzz identity with `buzz-server status assistant --verbose`. Then stop
the service and check that it is inactive and requested stopped.

```sh
buzz-server stop assistant &&
buzz-server status assistant --verbose
```

**If the stop fails, do not proceed.** Once you have confirmed shutdown
and intend to retire this agent, run `buzz-server delete assistant`.
Check `buzz-server list` to confirm removal.

Delete verifies disabled autostart, a stopped service and an empty cgroup
before removing the system unit. It retains the agent identity, harness
credentials, home and work files, staged worker and tools, approved prompts,
operator binding and removal proof. The ID stays reserved. Delete leaves the
Linux account and past Buzz messages intact. Revoke external access
separately. The CLI does not read retained credentials to verify deletion.

If you also need to remove the retired signing key from this host, use
`buzz-server purge preview assistant`. Follow the [irreversible local
removal procedure](purge.md) while the original binding and account are
still available. Compare the complete public key with your retirement
record. Keep rollback and transfer copies protected separately.

Uninstall refuses attached, incomplete, corrupt or unverifiably removed
dedicated bindings. Finish delete first. Verified deleted bindings retain
private data while allowing CLI uninstall. Account remapping after deletion
can still require offline administrator inspection before uninstall.

### Resume an interrupted operation

- For guided creation, run `buzz-server setup assistant` with the same
  ID and CLI build. Omit `--instructions` to keep the approved copy.
- For interrupted creation with `create` or installation of a dedicated unit, retry
  the same create command with the same account, harness and configuration.
  An earlier attempt keeps its original harness even if the default changed.
- For an interrupted stop or delete, retry the same command. `list` refuses
  incomplete lifecycles and directs you to retry them.
- Keep the private binding and journal. A failed stop never proves
  shutdown. Ask the administrator to investigate conflicting or unverifiable
  units. Avoid manual unit removal.

## Same-account alternative

Omit `--account` to run Goose and the worker under your login's
`systemd --user` manager. Check `buzz-server doctor` first. It checks the
user manager and runtime tools, including the Goose path if you supply
`--config`. Follow the [same-account quickstart](quickstart.md#create-and-configure).
The user unit refreshes on start. Dedicated worker upgrades do not apply.

Without linger the manager can stop after the last login ends. Check with
`loginctl show-user ACCOUNT --property=Linger`. If persistence is needed,
discuss `loginctl enable-linger ACCOUNT` with the administrator. Buzz
Server grants no sudo and changes no linger policy.

## Operator sudo

**If authorization expires**, inspect status and the failed operation.
Run `/usr/bin/sudo --validate` in the same operator terminal, then retry
the same command. If denied, contact the host administrator. Never pipe
passwords, run Buzz Server as root or relax grants to work around a refusal.

- **Interactive commands** with stdin, stdout and stderr on terminals
  and without `--json` run `/usr/bin/sudo --validate` before privileged
  actions. Authentication uses the controlling terminal under existing
  policy. The CLI holds its mutation and installation locks during this
  wait and child cleanup. Cancel with Ctrl+C. It rechecks the binding
  after authentication. Failed or cancelled validation prevents the
  privileged action.
- **JSON and non-terminal calls** skip interactive validation. They require
  existing passwordless authorization for the exact operations or a cached
  timestamp usable by the later sudo process and execution identity.
  Native provider setup always requires successful interactive validation.
- **Read-only service checks** such as ordinary `doctor`, `account-plan`,
  `fleet`, `status`, `show`, `list` and uninstall's system-manager removal
  proof need no sudo validation. The optional `doctor --check-access`
  uses sudo to check permissions as the selected account.

Effects use `sudo --non-interactive`. Fixed system tools have a 30-second
deadline and target operations 60 seconds. The operator authentication
wait and interactive provider wizard have no such deadline. If the cache
expires between effects, the next effect fails without prompting and
retained state supports retry. A process-scoped timestamp or
`timestamp_timeout=0` can prevent reuse. Even with existing exact-effect
NOPASSWD grants, interactive validation may require authentication. Without
a reusable timestamp or existing passwordless authorization, the dedicated
route is unsupported.

## Dedicated account reference

The private operator binding records the Linux account name, numeric UID
and GID, target data path and deterministic service ID. Keep the operator
state directory in place. Moving it changes the namespace and is unsupported.
Target data lives under the dedicated account's
`HOME/.local/share/buzz-server-managed/NAMESPACE/ID`.

Before effects, the operator's unit source path must be protected against
replacement by another UID. Ancestor directories belong to root or the
operator. Writable ancestors require protection by a private operator
ancestor or a root-owned sticky directory. The CLI checks the current
account mapping and the system manager's effective unit, including the
fragment path, execution identity, arguments and absence of overrides.

Root-owned units live under `/etc/systemd/system/buzz-server-account-*.service`.
Only fixed system tools run as root. Target reports cannot choose privileged
commands. File operations and provider setup for the dedicated account
run at its UID with a clean environment. The account receives a worker-only
archive and pinned tools. Operator management code, credentials and unrelated
account data stay private. Installed private tools are reused after ownership,
layout, mode and pinned-size checks. Their bytes are hashed for transfer.
Missing tools use pinned archive verification and extraction.

Maintenance uses fixed sudo effects. For operators with exact-effect
authorization, staging uses `/usr/bin/install -d` and `/usr/bin/install -T`
under `/var/lib/buzz-server`, then `/usr/bin/cmp --silent`,
`/usr/bin/mv -T`, and `/usr/bin/sync -f`. Recovery can remove an interrupted
stage with `/usr/bin/rm`. Switching also replaces the staged unit in
`/etc/systemd/system` with `mv -T` and synchronizes that directory before
`systemctl --system daemon-reload`. All effects use existing operator sudo.

The [disposable VM results](https://github.com/j2-ms/buzz-server/issues/4#issuecomment-7202259824)
cover operator logout, startup before login, an intentionally stopped agent
and identity retention on Ubuntu 24.04 and 26.04 amd64 using Buzz Server v0.3.0.
