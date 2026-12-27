# Recover or move one dedicated Pi agent

**Keep one copy in service.** Run Buzz Server locally on each host.
You arrange authenticated, encrypted transfer and decide which host may run.
The CLI can stop the managed service, check its cgroup and remove its unit.
Only you can exclude the rest of the machine, other logins, VM snapshots,
external signers and recovery automation.

Use the same CLI release on both hosts. For a lost host, start with a
completed pair of backups and its independently saved check code at
[Rehearse on the destination](#rehearse-on-the-destination). Without the
original private key, a new agent would have a different identity.

[Compare recovery options](#what-travels) · [Before downtime](#before-downtime) ·
[Rehearse](#rehearse-on-the-destination) · [Prove the reply](#start-once-and-prove-it) ·
[Resume](#if-interrupted) · [Roll back](#roll-back-after-transfer) ·
[Return without transfer](#keep-a-backup-offline)

## What travels

| Harness and source | Memory and sessions | Working files | Access on the new host |
| --- | --- | --- | --- |
| Dedicated Pi, this workflow | Visible workspace instructions such as `AGENTS.md` and saved native Pi v3 sessions for this workspace. No separate memory service, extensions, pending turns or pi-acp conversation map. | Visible regular files and directories under `work/`, subject to the exclusions below. | Sign in again and select the provider and model. For Iron, arrange new destination authorization on the gateway. |
| Dedicated Goose | [Manual offline recovery](recovery.md) excludes saved sessions and other memory. | One selected `recovery-note.txt`. | Fresh Goose setup with the original provider and model. |
| Standalone `buzz-acp` | [Adopt on Pi](adopt.md) with the original key and fresh sessions. | Files stay with the original worker. | Prepare a new prompt and direct Pi authorization. |
| Legacy Desktop Goose | [Limited offline move](move.md) excludes sessions and memory. | One selected `recovery-note.txt`. | Fresh Goose setup. Only the documented legacy inline-key case qualifies. |
| Same-account Goose, dedicated Claude Code or Codex, modern Desktop agents | No supported session or memory transfer. | No supported working-file transfer. | Keep these installations in place. |

The Pi workflow preserves the **agent ID and public key**, owner principal,
relay, profile, sender policy, Pi adapter and provider kind, configured
prompt and, if selected, the separately approved prompt bytes. A new host
gets its own binding, deployment and revision numbers. An enrolled owner
grant, an unfinished configuration change or an unsupported worker blocks
preview. Signed ownership grants convey authority. Do not discard a grant
or change harnesses to pass a check.

- **Operator backup** is one private `operator.json`. It includes the reviewed
  configuration and prompts, public identity, counts, data digest, requested
  [resource limits](limits.md) and whether Iron is required. It excludes the
  agent key, proxy settings and sign-ins.
- **Agent backup** is a private directory under the dedicated account's home.
  It contains `identity.key`, `work/`, `sessions/` and `manifest.json`.
  The CLI rewrites the Pi session directory and header working directory
  for the new home. Conversation entries keep their original bytes. An old
  absolute path mentioned in a conversation or file may need human review.
  Resume a saved native session from the restored workspace with Pi's
  session selector. A new Buzz thread can start a fresh ACP session.
- **Exclusions** include dotfiles and hidden directories anywhere in work,
  files named `auth.json`, `models.json` or `settings.json`, other session
  directories, the remaining harness
  home, caches, logs, login reminders, service definitions and old deployments.
  A forked session with a parent link or another unsupported entry in
  the selected session directory stops preview and backup.
  Messages and channel membership stay with the relay.
- **Bounds** are 2,048 entries, 64 MiB in total, 16 MiB per file, 2 MiB
  per session line and 32 nested workspace directories. Use private
  directories (0700), single-link regular files (0600) and executable
  working files (0700). Links and special files in the selection are refused.
  Review visible files and conversation history for embedded secrets or
  instructions before approving. There is no automatic content redaction.

## Before downtime

Use the [supported Pi tools](pi.md#host-prerequisites), ordinary operator
sudo and an existing dedicated Linux account with a private home. On the
destination, install the CLI and its pinned tools beforehand. For an
offline restore, stage the exact pinned tools with
`buzz-server dependencies refresh` while connected. Restore can acquire
missing tools. Rehearsal makes no network requests.

```sh
# Destination
buzz-server recover check assistant --account buzz-assistant
```

This checks Pi prerequisites, absence of a conflicting system unit and
vacancy under the selected account. It reserves nothing. Keep the account
and ID free. Verify backup access, disk space and an independent way to
exclude either host. For [Iron](iron.md), arrange destination egress
controls, a trusted CA and fresh authorization before the trial.

On the source, finish pending changes. A guided agent can export a private
copy of its current configuration and fallback prompt for review.

```sh
# Source
umask 077
buzz-server recover capture assistant --output review
```

Use a new directory. Review `review/config.json` and `review/prompt.txt`
privately against your approved settings. The account controls its files.
An existing approved operator config works too. If an approved snapshot
is active, add `--approved-prompt /private/approved.md` to both preview
and backup. The CLI checks those exact bytes against the root-owned
credential. The separate fallback prompt must also match.

```sh
buzz-server recover preview assistant --config review/config.json
```

Check the key, session count, coverage, requested limits and Iron requirement.
Rehearsal checks for required cgroup controllers on the receiving host.
The restored service inherits the approved limits. After trial startup,
check the live ceilings there with `buzz-server limits show assistant`.

Finish any open turns. Use the complete backup command printed by preview. For example,
with the printed value in `$approval` and no approved snapshot, run

```sh
buzz-server recover backup assistant --config review/config.json --approve "$approval"
```

**Downtime begins here.** Backup checks the preview again, stops and disables
the service, verifies zero main PID and an empty cgroup, then puts the agent
on hold. It checks the private data again before publishing both backups.
If the preview changes, inspect the receipt. Before any hold, preview
again. If already held and nothing has left this host, see
[Keep a backup offline](#keep-a-backup-offline).

## Transfer the two backups separately

Check `buzz-server recover status assistant` for **Both backups verified**
and the two paths. Preserve the check code separately from the transfer.
Both local backups are plaintext. Use private, encrypted storage and
authenticate the source, destination and contents through your established
backup system.

1. Send **only** `operator.json` to a private operator directory. Keep the
   file operator-owned with mode 0600. Never send the whole receipt folder.
2. Through the separate account backup channel, restore the **entire**
   `~/.buzz-server-recovery/ATTEMPT` directory to that same relative path
   under the new dedicated account. Keep its attempt name, file modes and
   directory structure. The destination dedicated UID must own this copy.
   Keep `identity.key` out of the operator login and command arguments.
3. Keep the source held throughout. Before allowing the destination to run,
   fence the source independently, including all bootable or restorable
   copies. Keep the original files available for rollback.

## Rehearse on the destination

Use the original agent ID, a clean dedicated account and the check code
from the source. Run from the private directory containing `operator.json`.

```sh
buzz-server recover rehearse assistant --account buzz-assistant \
  --backup operator.json --check "$check"
```

Rehearsal rechecks vacancy and validates the private tree, session mapping,
public key, policy and both backups. It creates no worker or managed agent.
Check the public key independently. A rehearsal code is tied to this
operator installation, host, account and exact backup. Use the printed
command to restore. For a direct Pi agent, it looks like this.

```sh
buzz-server recover restore assistant --account buzz-assistant \
  --backup operator.json --approve "$approval"
```

For a protected agent, replace that command with the following after
authorizing the destination at the gateway and blocking direct egress.
Use your actual proxy listener, HTTPS hostname and trust file.

```sh
buzz-server recover restore assistant --account buzz-assistant \
  --backup operator.json --approve "$approval" \
  --proxy http://10.0.0.7:8080 --destination api.example.org \
  --ca /etc/iron.crt --egress-restricted --iron-authorized
```

The first published service already requires Iron. The destination never
inherits the source route, authorization, credential or a previous routing
confirmation. The operator owns network enforcement and gateway policy.
After a successful protected restore, use the destination operator login
and the same state directory, account and agent ID you used for restore.

```sh
buzz-server --json account-plan --account buzz-assistant --id assistant
```

Verify the destination account and unit. Use the absolute path in
`data.target_data` as `DATA` for [the Iron placeholder files](iron.md#configure-the-placeholder).
Leave the service stopped. Skip `iron connect` and direct provider sign-in.
Use the recovery commands below for startup.

## Start once and prove it

Restore finishes **stopped with autostart disabled**. It verifies the key,
configuration, active prompt selection and restored data. For direct Pi,
run `buzz-server inference configure assistant`, sign in and select the
original provider and model. Recheck the provider, relay admission and
tool permissions. Pi can run commands unattended under the dedicated UID.

Only after verifying the source and every other copy cannot run, start
one trial on the destination.

```sh
buzz-server recover start assistant --source-excluded --access-ready
```

Autostart stays off. As the configured owner, start a new top-level
message in a Buzz channel. Mention only this agent and send the printed
request for the fresh code.
Wait for the agent to reply with just that code in the same thread.
For Iron, check the fresh request and credential substitution in the
gateway audit and run the printed `buzz-server iron verify assistant
--confirm INVOCATION` for this worker.

```sh
buzz-server recover finish assistant
```

This explicitly queries the configured relay as the agent. Alternatively,
pass `--events pair.json` to check a private JSON array containing the
signed owner mention and signed reply, in that order, without a relay
query. Both paths verify signatures, authors, challenge, times, channel and
reply linkage. A signed provider error fails. A changed worker invalidates
the trial. Only a verified thread and any required current Iron confirmation
allow autostart and ordinary management. Keep the other side excluded.
Record downtime through this check and verify the restored work.

## Retire the held copy

Keep the other host fenced while deciding whether to roll back. After
the rollback window closes, transfer only the active host's private
`complete.json` over the authenticated operator channel. Verify the
agent, thread and active host independently. The receipt connects the
attempt, backup, host and signed reply ID. It relies on your confirmation
and authenticated transport.

On the **held** host, run

```sh
buzz-server recover retire assistant --proof complete.json --confirm-complete
```

This ends rollback permanently for this installation. It checks the
removed unit and empty cgroup again and keeps the service absent. The
retired copy leaves the attention list. Neither start nor release can
reopen it. Keep it for reference or run `buzz-server delete assistant`
to remove it from management. Private state and the reserved ID remain.
For a future move use a clean destination. After a successful rollback,
the same procedure retires the held destination using the source's
completion receipt.

## If interrupted

```sh
buzz-server recover status assistant
buzz-server status assistant
```

The first command reads a private receipt without sudo or network access.
It shows the last recorded step and the next action. The second checks
current service state where a unit exists. Use `--json` before `recover`
for the versioned response. Check `buzz-server fleet --attention` for
recoveries still in progress.

Use `buzz-server recover resume assistant` on the interrupted host.
An uncertain start is observed without issuing another start. If it
never became ready, explicitly stop it with `buzz-server stop assistant`
before repeating the trial. A stopped trial may have written new sessions
or work. Review changes before accepting the exact new state with the
printed `--accept-trial-state` code. The first trial always requires the
intact backup. A new trial needs a new signed thread.

If no receipt exists, retry the original command only after checking the
binding and absence of conflicting effects. If evidence is incomplete,
keep both sides offline. Preserve partial files and inspect them privately.
Never bypass a guard by removing a journal or creating another agent.

## Roll back after transfer

1. On the destination, finish any interrupted restore to the stopped
   state. Run `buzz-server recover exclude assistant`. This stops and
   removes the service, checks the cgroup and writes `excluded.json`.
   It works during a trial or after completion. Keep this host fenced.
2. Return **only** that receipt over the authenticated operator channel.
   Independently confirm the destination and all other copies are excluded.
   The receipt correlates the attempt and backup. It cannot attest to
   physical exclusion or authenticate an untrusted sender.
3. On the original source, run

   ```sh
   buzz-server recover rollback assistant --proof excluded.json --destination-excluded
   ```

   Check the restored, stopped service and original data. Reauthorize
   access as needed. For Iron, ensure the original route remains valid,
   direct egress is denied and the proxy authorizes only the intended host.
   Run a new trial and repeat the signed reply and routing checks.

   ```sh
   buzz-server recover start assistant --destination-excluded --access-ready
   ```

   Send the fresh challenge and wait for the exact code in the same thread.
   Complete any required Iron confirmation as in [the first trial](#start-once-and-prove-it).
   Run `buzz-server recover finish assistant`. It verifies the signed reply
   and enables autostart only after all checks pass.

Rollback uses the original source state. Destination changes stay on the
excluded host. The held service, operator binding and journal, deployments,
private account files, sign-ins, both backup sets, review copies and any
partial staging directories require separate retention decisions. Stop or
hold does not revoke credentials or delete the Linux account. Keep the
receipt and operator plan for recovery. Revoke unused external access
and retire private copies under your backup policy.

## Keep a backup offline

If **no copy has been transferred or restored**, secure the backup locally
and run `buzz-server recover return assistant --never-transferred` on the
source. This also lets you abandon an interrupted local backup before
transfer. The original service returns stopped. Start it explicitly when
safe. Preserve the matching check code before archiving a completed pair.
Any later recovery from those backups still requires exclusion of the
source, including newer copies. Expect loss of changes after the snapshot.

See [the disposable recovery trials](testing.md#dedicated-pi-recovery) for
the tested boundaries.
