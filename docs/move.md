# Move one offline Desktop Goose agent

This attended procedure uses the [dedicated recovery workflow](recovery.md).
Use it first with a disposable identity. It needs a trusted backup operator,
a separate recovery system, the original Desktop volume and exclusive control
of both hosts. Buzz Server never mounts a disk or sends files to another host.
The human operator authenticates the transfer and enforces the host fence.

## What can move

The source is **one** local, unlinked, unattested Goose instance in the
[Desktop 0.5.30 Linux registry](https://github.com/block/buzz/blob/desktop-v0.5.30/desktop/src-tauri/src/managed_agents/storage.rs)
with an existing private inline key, the default data directory and a text
prompt. The [record](https://github.com/block/buzz/blob/desktop-v0.5.30/desktop/src-tauri/src/managed_agents/types.rs)
must have a matching public key. Keyring-backed identities, linked personas,
custom environments, teams, multiple records and nonlocal backends are outside
this path. Never disable key security to make a record eligible.
[Desktop 1.0.6](https://github.com/block/buzz-app/blob/v1.0.6/crates/agent-controller/README.md)
uses platform credential custody. Its sharing export cannot transfer signing
authority. Keep those agents in place.

| Preserved | Action or limitation |
| --- | --- |
| Agent identity | Retain relay admission. The destination verifies the original public key before installing its service. |
| Profile, relay, sender policy, prompt | Display name (otherwise name), description, avatar URL and configured UTF-8 prompt. Supply the **original** principal's public key privately. The legacy record cannot prove its owner. Do not continue if you cannot verify it separately. |
| Working state | Select exactly one private `recovery-note.txt` up to 1 MiB. Confirm it contains no credentials. No saved sessions, separate memory, tool configuration, runtime tuning, other work or unfinished turns transfer. |
| Inference | Select the original provider and model again and authorize Goose under the new account. No credential store transfer. |

## Check each side without making changes

Use the same CLI release at both ends. On a clean [supported host](releases.md#optional-private-prerequisites),
install the pinned tools and prepare a dedicated account. Use a private
directory as the operator on that host. Generate a fresh random challenge
once for this attempt. Keep it on the destination until rollback is complete.
The read-only check uses existing operator sudo to inspect paths as the target.
It checks operator records, target vacancy and the system manager. It reserves
nothing. Keep other operators from creating anything in that account or ID.
An ordinary CLI create cannot adopt a staged identity. If
an early attempt reserved the intended ID and account without accepting
a key, retry `move accept` with the original files. Once the restore has
begun, every retry must continue through the identity-checked restore path.

```sh
set -eu
umask 077
buzz-server doctor --account buzz-fixture
openssl rand 32 > challenge
sudo --validate
buzz-server --json move destination fixture --account buzz-fixture \
  --check-as-account --challenge challenge > destination.json
```

Return only `destination.json` to the source through the authenticated backup
channel. For SSH, verify the host key independently, pin the expected key
and use `scp -o StrictHostKeyChecking=yes` with a preauthorized login. Keep
all files in private directories with file mode 0600. Do not grant additional
logins or sudo rights for the move.

From the source user login, set `source_home` to the absolute Linux home and
`work` to the selected file. Put the principal's public key in `owner.pub`.
Run the preview before changing Desktop.

```sh
buzz-server move preview --home "$source_home" --owner-file owner.pub \
  --work-file "$work" --destination destination.json
```

Active runtime or PID records block the move because a turn may still be
running. Finish pending work, stop cleanly and quit Desktop. Do not erase
receipts to bypass the check. A compatible preview still reports unverified
stop and rollback authority until the offline step.

## Fence the original before staging

Downtime lasts from source shutdown through transfer, Goose authorization
and reply readback. Record both times. Power off the original host, verify
power state externally and prevent restart, including VM recovery, snapshots
and any other copy. Keep it fenced throughout. Have the administrator attach
the **original** single Linux system volume exclusively on another recovery
system. Use an unprivileged recovery login with the source UID. The source
home must be `MOUNT/home/USER`, on a separate mounted filesystem with its own
machine ID. Set `source_home` and `work` to their paths on that volume.
If exclusive ownership or rollback access cannot be established, stop.
The CLI checks mount and registry evidence. It cannot detect another bootable
copy, hypervisor actions, external signers or an incorrect operator assertion.

```sh
buzz-server move preview --offline --home "$source_home" --owner-file owner.pub \
  --work-file "$work" --destination destination.json
```

Review the categories and destination. Set `approval` to the approval value
from that offline preview. Recheck destination vacancy with the same challenge
immediately before cutover and compare the destination result. With no changes,
run the following command once.

```sh
buzz-server move fence --offline --approve "$approval" --home "$source_home" \
  --owner-file owner.pub --work-file "$work" --destination destination.json
```

The tool renames and syncs the registry under
`$source_home/.local/share/xyz.block.buzz.app/agents/.buzz-server-move`
before writing any backup. Check the success response and missing original
registry. Keep the original volume offline. Never transfer the entire directory.

If fencing fails before success, do not transfer any files. If you can
confirm that nothing left the offline source and no destination received
the key, inspect the original registry. If the rename completed, move
`.buzz-server-move/managed-agents.json` back to its original location
inside `agents` while offline. Never overwrite an existing registry.
Preserve the original owner and permissions and sync the volume before
reattaching it. Keep partial backups private and out of use. If transfer
or registry state is uncertain, keep the source offline until you can
prove exclusive ownership. After a transfer, use the retirement and
rollback procedure below.

1. Transfer only its `operator` subdirectory to the destination operator.
   Keep the prompt, configuration and ticket private.
2. Through the separate dedicated-account backup channel, deliver only the
   `target` subdirectory to that account. In the target staging directory
   run `sha256sum --check files.sha256`, then
   `tar -cf agent.tar -- identity.key work/recovery-note.txt` under
   `umask 077`. Follow [restore steps 1 and 2](recovery.md#restore-to-the-new-account)
   for the exact planned data path. Compare the installed files against the
   private manifest again. Never put the agent secret under the operator login.
3. From the destination operator's original private directory, run

   ```sh
   buzz-server move accept fixture --account buzz-fixture --backup operator --challenge challenge
   ```

   Acceptance checks the staged work digest as the target UID and the
   destination binding, challenge, prompt and config
   and invokes dedicated creation with the original expected identity. The
   unit stays stopped. Verify the identity and policy before signing in with
   `buzz-server inference configure fixture`. Verify fresh authorization and recheck
   source exclusion before `buzz-server start fixture`. Follow
   [first reply](quickstart.md#first-reply). Compare a new signed threaded
   reply against the original public key, channel and parent message. Confirm
   the profile and selected private file. Only then record success. Retain
   or dispose of private backups according to the recovery policy.

## Return to Desktop after failure

Exercise this route on a disposable identity after deliberately cancelling
provider setup or failing a reply. Keep the original volume offline. Stop
and delete the destination through the original operator and state directory.

Run `buzz-server stop fixture`. Confirm the intended identity and stopped
service with `buzz-server status fixture`. Check `buzz-server fleet fixture`
for **Autostart no**. Only then run `buzz-server delete fixture`. After
successful deletion, save the release receipt in a fresh private location.

```sh
(
  umask 077
  set -C
  buzz-server --json move release fixture --ticket operator/ticket.json \
    --challenge challenge > receipt.json
)
```

An error can leave an incomplete receipt. Keep the volume offline and
retry with a new output name. Only transfer a successful receipt.
Release requires the original binding and identity, completed deletion,
removal journal, absent service and staging fragments, and empty cgroup.
The receipt opens the one-use challenge from the destination check and
matches the move ticket. Never reuse the challenge. The receipt relies on
authenticated transport and trusted operators. It cannot prove the absence
of unauthorized manual copies. Preserve the retired binding and protect
the retained private state. Return `receipt.json` privately to recovery.

Acceptance stores a private destination record with the ticket digest.
Until release verifies retirement against the original ticket, [local
signing key removal](purge.md) is blocked. Keep the ticket and challenge
for this step, including for older moves. Release leaves the key in place.

```sh
buzz-server move rollback --offline --home "$source_home" --receipt receipt.json
```

Rollback refuses to replace an existing registry. After success, detach the
volume safely before booting Desktop. Confirm the original identity can reply
again. Rollback restores the original snapshot only. Destination edits and
work produced during the attempt stay at the destination.

If interrupted before acceptance, preserve the original registry, staged
files, ticket and challenge. Retry an interrupted dedicated create with the
same inputs. If no complete removal proof can be obtained, keep both sides
offline until a backup administrator independently verifies exclusion of
the destination and all staged copies. Never restore a second active worker.
