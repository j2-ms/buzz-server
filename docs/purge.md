# Remove a retired signing key from this host

Use this when a former agent's signing key should no longer be present in
its managed local directory. **Removing the key is irreversible.** A new
agent can reuse the same display name. Identify the old one by its complete
Buzz public key, Linux account, host and agent ID.

Ordinary `delete` still keeps the key, private files and account. If that
is what you want, stop after [retirement](service-accounts.md#retire-a-dedicated-agent).
If you're protecting a fallback during a move, keep the rollback copy.
Finish any [recovery](recover.md), [adoption](adopt.md) or [move](move.md)
before considering removal.

## 1. Check the retired identity

Work in a private terminal under the original operator login on the intended
host. Keep the original state and unit directories throughout. If the agent
is still managed, first check `buzz-server status assistant --verbose` and
compare the key with your trusted record. Wait for work to finish, stop the
agent, verify shutdown and use the ordinary `delete` command. A temporary
hold preserves the ability to resume and is ineligible for removal.

For an ID already removed from management, start here. Replace `assistant`
with the retired ID.

```sh
buzz-server purge preview assistant
```

The preview checks service absence and derives the public key from the
retained file. It changes no managed files. For a dedicated agent, existing
[operator sudo](service-accounts.md#operator-sudo) runs a fixed inspection
under the original service UID. The signing key stays in that account.
The operator needs a working systemd user manager for same-account agents.

**Read the host, account, ID, public key and selected file counts.** If
anything differs, leave the files intact. A display name, ID alone or
short key is insufficient. Never type a signing key, provider secret or
private prompt as part of this command.

## 2. Choose the scope before confirming

| Selection | Files in the retired agent's private directory |
| --- | --- |
| Always | `identity.key`, local `user-prompt.txt` and `prompt.txt` copies, the generated empty `buzz-acp.toml` and runtime event file `events.jsonl` when present |
| `--include-work` | Eligible ordinary files under the agent's `work/` directory |
| `--include-sessions` | Recognized local transcripts and session databases inside the agent's private harness home |

If you also intend to discard those work files and local conversations,
request those categories in the preview. Either option works independently.

```sh
buzz-server purge preview assistant --include-work --include-sessions
```

Work selection skips hidden entries, `recovery-note.txt`, common credential
and backup filenames, and common archive or key extensions. See the
[exact selection rules](../buzz_server/purge_target.py). Filenames cannot
identify every valuable file. **Only select work when you intend to discard
its contents.** Keep any archives you need outside this directory.

Session selection covers the [Goose session database](https://goose-docs.ai/docs/guides/sessions/session-management/)
and sidecars, local Goose JSONL files, Pi JSONL sessions for this workspace,
[Claude Code transcripts](https://code.claude.com/docs/en/claude-directory)
named by session UUID in the matching work project, and dated
[Codex rollout transcripts](https://github.com/openai/codex/blob/main/codex-rs/app-server/tests/common/rollout.rs)
under `sessions/YYYY/MM/DD/`. This leaves native sign-in files, prompt
history, archived sessions, indexes, attachments, subagent directories and
unknown layouts alone. Directory names and unselected contents remain.

### Shared references

For same-account agents, the check compares selected files with the
instructions, executable, older provider files and service unit of each
managed peer in this installation. It also checks shared Buzz and Goose
tools and prompts reserved for adoption. An alias to the same file
counts as a match. The error identifies the consumer without displaying
private paths.

If another agent needs the file, keep it. For a shared prompt, give the
other agent its own private copy outside the retired directory. Update
its `prompt_file` with [configure](quickstart.md#operate-and-recover)
and verify that agent before repeating the preview. For a pending
adoption, keep the approved input in place and [finish that attempt](adopt.md)
first. You can also omit a conflicting optional category before you
begin removal. Check other installations, scripts and backups separately.

## 3. Confirm once and verify the result

Use the command printed by the reviewed preview. Its shape is

```text
buzz-server purge remove assistant --confirm-key FULL_PUBLIC_KEY --review REVIEW_CODE
```

Use all 64 lowercase hex digits of the **public** key. Keep the exact
selection flags. The review code binds the selection to this installation,
account, host and files. Changes require a new preview. Choose the entire
scope now. Once removal succeeds, another request can only check the same
selection.

The command checks the service again, saves private removal evidence and
removes the key first. It independently checks the selected locations again
before reporting completion. The account and ID stay reserved. The receipt
keeps the public key, selection and opaque file identifiers without storing
file contents or a list of workspace names. If you set `--state-dir` or
`--unit-dir`, keep those global options before `purge` on every invocation.
The printed command includes custom paths with shell quoting. For a path
that cannot be displayed safely, replace `[same launcher and directory options]`
with the exact command you used up to `purge`.

### Resume after an interruption

Keep the worker offline. On the original machine, run
`buzz-server purge preview assistant` again. The preview recalls the
original selection, even if removal already deleted the signing key.
Compare the full public key with your trusted record and check which files
are absent and which remain. Use the **latest preview's command** to finish.

A reboot invalidates the old review code even when the hostname and
device numbers stay the same. A hostname or mount change also requires
a new preview. Verify that you're on the intended machine and the original
storage is mounted. A fresh preview can resume when the machine ID, account,
store, locks, agent directory and remaining file evidence still match.
Each attempt checks the live device and mount boundaries again. A retry
cannot add new files or authorize a replacement.

If the machine ID is unavailable, the filesystem no longer presents the
same files, or the CLI refuses a receipt from an earlier pre-release build,
leave the worker offline. Preserve the receipt and remaining files. Ask the
host administrator to verify the original installation, storage and private
records before trying again. **Never edit or remove a receipt to force a
retry.** The agent ID stays reserved.

## What this verifies

Both paths require an absent managed definition, no loaded service or
pending job and no service cgroup. Dedicated agents also require the
matching operator binding, completed deletion and unit removal journal.
An unresolved transfer blocks removal. Keep the complete recovery receipts
on this host, including peer confirmation after cutover. A held copy or
abandoned pre-trial adoption does not establish ordinary retirement. Keep
its data and exclusion evidence intact.

For a dedicated Goose agent, Buzz Server checks for a local key creation
record or a verified [move release](move.md#return-to-desktop-after-failure).
The operator's record must match the service account's original creation
file for that public key and creation attempt. A file in the service
account alone cannot establish where the key came from.

- **Older dedicated Goose agents and manual restores** may have no matching
  operator record. Upgrading or reconfiguring an agent cannot add missing
  proof. Leave the key intact and ask the backup administrator to check the
  original records. Never fabricate a creation record or a ticket.
- **An older Desktop move** needs the original ticket and challenge.
  Complete the release step before repeating the preview. Editing or removing
  `work/recovery-note.txt` cannot establish release.

A pending transfer for the same public key can block removal even under a
different ID. A stale readiness file after an abrupt shutdown can also
prevent verification. Keep the files and ask the host administrator to
reconcile the service and receipts before trying again.

The fixed selection is bounded to 512 entries and 16 directory levels.
Private regular files must be owned by the service user with one link and
mode `0600`, or `0700` for executable work. Unexpected links, unsafe
permissions and mount crossings block removal. Finish any service,
credential setup or administrative file changes first.

Local absence covers the checked paths at the time of inspection. A
dedicated account can retain independent copies. Shared credentials and
tools, Linux accounts, external instructions, deployment slots, approved
rollback prompts, transfer packages, backups and receipts remain. Secure
those separately. Relay profiles, published proofs, message history,
archives, external grants and other hosts are outside the check. Revoke
external access separately. This operation cannot guarantee secure media
erasure or prevent restoration of another copy.

For automation, `--json` uses the v1 envelope. Check `data.step` for
`preview`, `incomplete` or `complete`. The `selected`, `verified_absent`
and `remaining` counts refer to the original review. Treat `incomplete`
and every nonzero exit as requiring attention. A successful repeat reports
`changed: false`. Use [the synthetic tests](../tests/test_purge.py) for
verification coverage.
