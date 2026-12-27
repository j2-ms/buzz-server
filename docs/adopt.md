# Adopt a standalone Buzz agent on Pi

Keep the original **Buzz public key** when replacing one standalone
`buzz-acp` worker with a dedicated Pi worker on a new Linux host.
The **source custodian** runs `adopt inspect` on the original host.
The **destination operator** runs the other `buzz-server` commands.
The original host keeps its existing harness, files and supervisor for
rollback. You need no copy of that harness on the new host.

[Check the fit](#check-the-fit) · [Check the running source](#check-the-running-source) ·
[Compare before transfer](#compare-before-transfer) · [Prepare the transfer](#prepare-the-transfer) ·
[Preview and stage](#preview-and-stage) · [Try Pi](#try-pi) ·
[Resume](#after-an-interruption) · [End an unfinished stage](#abandon-before-pi-is-ready) ·
[Return to the original](#return-to-the-original)

> [!WARNING]
> **One active copy at all times.** You control which host can run.
> A signed reply identifies a key. It cannot tell you which copy used it.
> If you cannot confirm exclusion, **keep both workers offline**.

## Check the fit

| What happens | What to check |
| --- | --- |
| Keep | The original key, exact relay URL, owner public key, profile and sender policy. Messages and channel membership stay on the relay. |
| Leave on the original host | Old prompt, sessions, memory, tools, files, provider credentials and supervisor. No session conversion or file sync takes place. |
| Prepare afresh | A vacant account and local ID, Pi prompt, model, authorization and tool permissions. Pi starts with a new workspace and session history. |

Use [Pi recovery](recover.md) for an already managed Pi worker. Use
[the legacy move guide](move.md) for a qualifying Desktop Goose agent.
`create` still makes a new identity. `configure` keeps the installed harness.

This procedure covers **one standalone agent with direct Pi access**.
The source record accepts `claude-code`, `codex`, `goose` or `pi`.
[The disposable trial](testing.md#standalone-adoption) exercises Claude Code.
You can keep either **no grant** or **one existing full owner grant**.
Stop here for a profile-only or time-limited grant, any other delegation,
an external signer, an unrepresentable sender rule or a required gateway
such as Iron. Never strip a grant or relax a rule to make the check pass.
Resolve any uncertainty about effective settings or other copies first.

> [!WARNING]
> **Decide before transfer.** The agent key and a [full grant](enrollment.md#before-signing)
> together give permanent authority across event kinds. Other agents can
> treat signed messages as instructions from the owner. Trust the host,
> dedicated account, Pi tools and anyone with access to their backups
> before sending either file. Withdrawal stops Pi but cannot revoke the
> signature. Even a failed trial can leave usable copies.

1. Arrange a quiet window with the owner and a way to disable each host
   independently. Keep the original installation recoverable. Identify
   scheduled jobs, service restarts, other signers, cloned VMs and restores.
2. Have the administrator prepare an [unused unprivileged account](service-accounts.md#dedicated-account)
   with a private home and the [supported Pi tools](pi.md#host-prerequisites).
   Use the same CLI build, operator login and state directory throughout.
   Check `buzz-server adopt --help`. [Prepare and check Pi](pi.md#prepare-once-and-check-each-account)
   before transferring private files. To verify launcher permissions
   as the destination account with sudo, run
   `buzz-server doctor --account buzz-assistant --harness pi --check-access`.
   Keep the destination vacant. Skip `create` and ordinary `start`.
   Allow for explicit operator sudo and the pinned worker downloads during staging.
3. Confirm relay admission, synchronized clocks and an existing channel
   shared by the owner and agent. Record its lowercase UUID and both the owner’s and agent’s
   **public** keys independently. The relay must support signed `/query`
   readback from the destination operator, including during rollback.
   Check that the current signed agent profile already matches the source.

## Prepare the transfer

Use `assistant` as the new local ID in this example. Substitute your actual
public values, account, paths and channel. Freeze the source settings
through the handover. Retrieve them privately from the effective standalone
launch configuration, including overrides. Check them against your own
trusted record of the relay, profile, owner and eligible senders.

**Before moving a key**, have the custodian confirm the running worker's
subscription, eligible senders, session scope and automatic memory
separately. A systemd override can undo a setting in the base unit.
If the current start disagrees with the configuration or you can't tell
which launch you're looking at, pause the handover. Keep the evidence
private. The destination preview checks the supplied records and key.
It can't inspect the running source for you.

### Check the running source

**Source custodian** — sign in with your existing access on the original
host. Set `agent` to the full agent **public** key you verified independently.
Use the exact system service name. The example assumes a direct
`buzz-acp` 0.5.30 process on a Linux host with systemd and cgroup v2.

```sh
buzz-server adopt inspect assistant --unit assistant.service --expect-identity "$agent"
```

This command is read-only. It checks the system manager's current
invocation and main PID, the running bridge binary against the Linux
amd64 pin, and the matching startup summary in this boot's journal.
It uses the selected process's launch arguments and initial environment
to check filters and sender details missing from that summary.
It requests no sudo, agent files, network access or worker restart.
Use a private terminal. Never share a service dump or journal excerpt.

| Label | What it means |
| --- | --- |
| Observed | The bridge reported the value at this start. Check subscription, sender mode and count, session scope and automatic memory separately. |
| Inferred | The harness comes from the adapter name. An allowlist comes from the process launch, checked against the reported count. Confirm the exact senders privately. |
| Unknown | A fact is missing. Ask the original custodian to verify it privately against the current launch. Never assume a default. |
| Unsupported | Stop the handover. Examples include all-event or custom subscriptions, extra channel or event filters, relay observer controls, a policy of replying to nobody and a deployment restriction on allowed reply modes. |

**Unit declarations** are separate. For example,
`BUZZ_ACP_NO_MEMORY=true` can be undone by `UnsetEnvironment`. If the
current bridge reports automatic memory **on**, thread sessions can
still be enabled. Editing the unit or reloading systemd alone doesn't
change the settings the process used at startup. A subscription of
`mentions` can still have extra rules. For example, `--relay-observer`
also subscribes to encrypted observer controls. A dedicated Pi worker
cannot preserve that subscription.

If inspection is unavailable, have someone with existing access check
the exact current invocation's `buzz-acp starting` and owner lines
privately. Match the whole public key, relay, subscription, sender mode
and count, session scope and memory. Confirm the actual filters, sender
keys, relay observer setting and grant against that launch. Missing, stale, conflicting or
ambiguous evidence blocks preparation. Don't change access or restart a
worker just to obtain evidence.

To prepare private files, obtain the exact published profile in a
private `profile.json` with just `name`, `about` and `avatar`, as in the
[source record](#original-host-and-dedicated-account) below. Use regular
files you own with mode 0600, without links. After independently
confirming there is **no grant**, use

```sh
umask 077
buzz-server adopt inspect assistant --unit assistant.service --expect-identity "$agent" \
  --profile profile.json --no-grant --prepare assistant-source
```

For a full owner grant, replace `--no-grant` with `--grant FILE` pointing
to the original four-string tag in a private file. Observing grant
metadata alone proves no signature. Preparation checks the supplied
tag against the launch and verifies the signature locally. Destination
preview and signed readback still have to verify the transferred grant.
Keep both files in the new private directory secure.

- **`source.json`** is the custodian's record, including any original
  grant and sender list. Keep it with the custodian until the private
  transfer to the dedicated account.
- **`review.json`** is for the destination operator. It includes settings
  and comparison digests. It contains no signing key, raw grant, sender
  list or prompt. Send only this file over an authenticated, encrypted
  channel now. Confirm the review SHA-256 over a separate trusted channel.

If you already have a private `source.json`, replace the profile and
grant options with `--source FILE`. Omit `--prepare` to recheck without
writing. For example, immediately before transferring the key, use

```sh
buzz-server adopt inspect assistant --unit assistant.service --expect-identity "$agent" \
  --source assistant-source/source.json
```

Confirm the **same review SHA-256**. A new invocation requires a fresh
review. If preparation was interrupted, keep any partial copies private.
When both files exist, repeat the source check above and compare the
reported SHA-256 with `sha256sum assistant-source/review.json`. Stop if
they differ. If either file is missing, prepare again in a new directory.
Existing paths are never overwritten.

### Compare before transfer

**Destination operator** — prepare [your own approved Pi inputs](inputs.md)
independently. The guided path accepts local instructions or a pinned
Git revision plus private additions. You can also
[import an approved set](inputs.md#use-files-from-another-login).
Neither path creates an identity. Avoid using `create` or `setup` to test
these files.

```sh
umask 077
buzz-server inputs prepare assistant --for adopt
buzz-server inputs verify assistant-inputs
```

Keep the received `review.json` in a separate private directory with
mode 0600. Set `agent` to the independently confirmed public key.
Replace `REVIEW_SHA256` with the custodian's checksum and `SET_SHA256`
with the whole-set checksum from your independent approval.

```sh
buzz-server adopt compare assistant --source review.json --check REVIEW_SHA256 \
  --expect-identity "$agent" --inputs-check SET_SHA256 --config assistant-inputs/pi.json
```

On a mismatch, check the named settings together **before** transferring
any key. A match covers the relay, owner, profile, exact ordered sender
policy, supported subscription, session scope and automatic memory.
It compares a snapshot from the custodian. It cannot establish that the
worker is still running or that the key or grant is authentic. Confirm
the grant choice and check the current signed profile independently.

For scripts put `--json` before `adopt`. Inspection reports v1
`data.evidence`, `data.declarations` and `data.blocked` alongside the
settings. A nonempty `blocked` list rules out preparation. Comparison
returns `data.matched` on success. A difference exits nonzero with
`error.code` set to `adoption_mismatch` on stderr.

### Original host and dedicated account

Use an authenticated, encrypted channel between the original key custodian
and the **destination dedicated account**. Verify both endpoints and protect
any staging copies and backups at rest. Keep key and grant bytes out of commands,
environment variables, operator files, shell history, chat and logs.
Do not transfer a home directory, service file, environment dump or provider
login. Leave the original key in place for rollback.

Deliver exactly this tree under the dedicated account's home. The dedicated
UID must own both directories (0700) and both regular files (0600). Use
single-link files and no symlinks. Keep other transfers out of this directory.

```text
~/.buzz-server-adopt/
└── assistant/
    ├── identity.key
    └── source.json
```

- `identity.key` holds the original private key as 64 lowercase hex digits
  or a lowercase `nsec`, with at most one trailing LF. Use the original
  account's secure file export or backup system. Never paste it into a CLI.
- `source.json` is the key custodian's explicit record of the effective
  source settings. Destination preview compares it to independent operator
  inputs. It cannot inspect the original host. The file prepared above
  already has this format. Set `owner_auth` to `null` only after confirming
  **no grant**. Use the exact fields below and lowercase hex public keys.

For **full ownership**, replace only the null value with the original
four-string JSON array from the effective Buzz auth tag. In order, the
fields are `"auth"`, the owner’s lowercase hex public key, the empty
string and the original 128-character lowercase hex signature. Keep the
array in the private file. Do not wrap it in a string or list of tags,
edit the scope, obtain a new signature or transfer the owner’s private key.
The signed profile on the relay must already carry this same tag.

```json
{
  "version": 1,
  "bridge": "buzz-acp",
  "harness": "claude-code",
  "identity": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "relay_url": "wss://relay.example.org",
  "owner": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "profile": {"name": "Assistant", "about": "Research assistant", "avatar": ""},
  "sender_policy": {"mode": "owner-only", "allowlist": []},
  "owner_auth": null
}
```

### Destination operator

For a [prepared set](inputs.md), use `--config assistant-inputs/pi.json`
and `--inputs-check SET_SHA256` at both preview and stage below.
For manually supplied files, use `umask 077`. Prepare a private `pi.json` and a separate reviewed UTF-8
prompt of at most 64 KiB. Use your own approved settings independently
of the transfer. Both files must be yours, mode 0600, without links.
Use an absolute prompt path and a credential-free `wss://` relay URL.

```json
{
  "relay_url": "wss://relay.example.org",
  "owner": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "profile": {"name": "Assistant", "about": "Research assistant", "avatar": ""},
  "sender_policy": {"mode": "owner-only", "allowlist": []},
  "session_policy": "thread",
  "memory_enabled": false,
  "prompt_file": "/home/operator/private/pi-prompt.txt",
  "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"},
  "provider": {"kind": "pi-managed"}
}
```

This example matches a standalone review agent launched with
`--session-policy thread --no-memory`. Each channel thread gets its own
provider session. The agent can still use `buzz mem` explicitly.
Set [these options](quickstart.md#channel-sessions-and-core-memory) in
`pi.json` only. The private `review.json` records these values for
comparison. The `source.json` that travels with the key omits them.
Compare the preview with the original launch settings before staging.
Omit both options for channel sessions and automatic core memory injection.

Specify the [sender policy](quickstart.md#sender-policy) on **both** sides,
even for `owner-only`. That mode includes verified same-owner agents.
For `allowlist` use the exact same ordered list of public keys. Use
`anyone` with an empty list only if that was already the authorized policy.
Ensure the original bridge enforces equivalent rules. The
`selected` policy is unavailable during standalone adoption. Decide on
any intentional policy change separately after the verified handover.

## Preview and stage

Set `agent` to the independently verified public key (lowercase hex or
`npub`) and `channel` to the shared channel UUID. Preview runs locally.
It checks vacancy, compares every retained setting and derives the public
key under the dedicated UID. For full ownership it also verifies the
original signature against the expected agent key and the owner in your
independent Pi configuration. It reserves nothing and contacts no relay.

```sh
buzz-server adopt preview assistant --account buzz-assistant \
  --expect-identity "$agent" --channel "$channel" --config pi.json
```

Check the public key, account, source harness, owner, channel, sender
access and private files. A mismatch or occupied destination calls for
investigation. Never overwrite the target or generate a replacement key.
Check that the preview shows full ownership if expected. If it does,
**add `--trust-full-grant` to stage** only after reviewing the warning.
The printed command includes the flag when required. If the expected
grant is missing, stop and check both source files. For a grant-free
agent, with the preview code in `approval`, use

```sh
buzz-server adopt stage assistant --account buzz-assistant \
  --expect-identity "$agent" --channel "$channel" --config pi.json \
  --approve "$approval"
```

Stage rechecks the plan, including the host, binding and prompt bytes.
It installs the identity as the dedicated user without replacing an existing
key. Expect **Pi staged and stopped, autostart off**. Keep the transfer and
approved prompt intact through staging. The private operator receipt records
the plan, public values, prompt path and checksum, progress and reply IDs.
For full ownership it also records a fingerprint of the verified tag.
A different tag, even a new valid signature, cannot satisfy that approval.
No signing key, raw grant or prompt text goes in the receipt.

## Try Pi

For a shared host, [set and verify worker limits](limits.md) before
the first trial. Use `buzz-server limits set assistant --help` to see the
choices. Leave the service stopped and autostart off.

1. Run `buzz-server inference configure assistant` while stopped. Use
   `/login`, `/model` and `/quit` to [set up Pi privately](pi.md).
   Verify access, model selection, relay admission and permissions yourself.
   **Pi can execute commands unattended and read the dedicated account's
   files, including its key.** The trial can respond in all joined channels
   allowed by the existing policy. The selected channel scopes the proof.
2. Finish active turns. Stop the original, disable automatic restarts and
   independently prevent every other copy from running. For example,
   power off the original VM and block automated restarts and restores.
   Verify the process is gone and the exclusion will survive a reboot.
   Keep the original excluded for as long as Pi can run.
3. Only after both checks, confirm them and start the trial.

```sh
buzz-server adopt start assistant --source-excluded --access-ready
```

The CLI checks the staged definition and the latest signed profile before
the worker can publish its own profile. It requires an unambiguous agent
profile with `display_name`, `about`, `picture`, `is_agent: true` and either
no tags for a grant-free agent or exactly the original full grant. A string `nip05` is preserved. Missing, extra or conflicting data
blocks startup. The ready service has autostart off. A running trial can
restart on failure, which invalidates the previous challenge.

**On the configured owner's device**, check the identity and relay. Use
the printed [Buzz CLI](quickstart.md#first-reply) command once. It starts
a new thread in the selected channel. The `--mention` flag puts the agent
key in a signed tag. Adding an inline `@mention` or any other text changes
the request and fails verification. Wait for one reply containing only the code.

```sh
buzz-server adopt finish assistant
buzz-server status assistant
```

Finish reads the relay directly. It verifies the owner's fresh signed
request and exactly one signed reply under the original key in the expected
channel and thread. With full ownership, both the current signed profile
and the reply must carry the exact approved grant. A valid agent signature
alone fails. The answer must match the code exactly. An error,
duplicate, full result page or ambiguous thread fails the check. Separately,
the CLI checks that systemd still reports the same running Pi invocation
before enabling autostart. The signature identifies the key. Attributing
the reply to Pi depends on your exclusion of every other copy. Keep the
original excluded and watch for late replies.

**After `complete`**, have the dedicated account's key custodian secure or
retire `~/.buzz-server-adopt/assistant/identity.key` and the adjacent
`source.json` and any backups of that transfer under your retention policy. The CLI leaves this extra plaintext
copy in place. Pi and return verification use the managed key. Keep it
intact and preserve the original host's key for rollback.

## After an interruption

```sh
buzz-server adopt status assistant
buzz-server status assistant
buzz-server adopt resume assistant
```

`adopt status` reads the last local receipt without sudo or network access.
Use ordinary `status` to inspect the service once installed. `resume`
rechecks interrupted work. It can complete a pending install, enablement,
exclusion or retirement. It never repeats an uncertain start. After a
disconnect recheck the trial with `resume` before sending its challenge.
For scripts, put `--json` before `adopt` and inspect `data.step` and `data.next`.
Validate sudo in the operator terminal before using JSON or redirected output.

| Last step or problem | Safe next action |
| --- | --- |
| No receipt after preview | Check the inputs and preview again. |
| Reserving, importing or installing | Restore the approved inputs and run `buzz-server adopt resume assistant`. Keep the receipt and partial files intact. |
| Approved inputs lost before the service is ready | Keep the destination offline. [Abandon the unfinished stage](#abandon-before-pi-is-ready) without reconstructing the files. |
| Startup uncertain | Keep the original offline. Check live status and resume to observe the running trial. |
| Missing or changed owner attestation | Keep the other worker excluded. Stop Pi if running. Check the private source, current profile and effective Buzz auth tag. Never remove the grant or change its scope to pass. |
| No reply yet | Wait for relay delivery and retry `adopt finish` without resending the request. A failed check can leave Pi running. |
| Failed or restarted trial | Keep the source excluded. Run `buzz-server stop assistant`, verify stopped and disabled, inspect new work and fix access. Repeat `adopt start` with both confirmations for a fresh code, or exclude Pi below. |
| Exclusion uncertain or state inconsistent | Prevent both workers from running. Investigate the service, processes and private records before proceeding. Never clear a receipt to bypass a check. |

An `installing` receipt can straddle unit publication. Run

```sh
buzz-server --json status assistant
```

- While the manifest is `creating`, the command exits with an error.
  On **stderr**, `error.code` is `adoption_active` and there is no
  `data.phase`. Buzz Server hasn't recorded the installation as ready.
  A unit might already exist. Keep the reservation and check
  `buzz-server adopt status assistant`.
- Success with `data.phase` set to `ready` on **stdout** means Buzz Server
  recorded the installation. Use `buzz-server adopt exclude assistant` and
  [follow the return procedure](#return-to-the-original).
- For any other result or uncertain exclusion, keep both workers offline.
  Ordinary `delete` cannot release an unfinished adoption.

## Abandon before Pi is ready

Use this only to **end** staging while the receipt says `reserving`,
`importing` or `installing` and the installation is still unfinished.
To keep the attempt and continue later, leave its files in place and
use `adopt resume`. If either worker might have started, keep both
offline and investigate before proceeding.

On the destination, sign in as the same operator. Check the ID, account,
public key and attempt shown by the first command. Then run the second.

```sh
buzz-server adopt status assistant
buzz-server adopt abandon assistant
```

You can pin the attempt with `--attempt TOKEN` from `adopt status`.
Abandonment checks the host, binding, manifest, deployment, unit files,
autostart and system manager. It can remove this attempt's exact, unused
unit with operator sudo. It refuses an active or previously invoked
service, remaining processes, a mismatched unit or unclear ownership.
It never starts a worker, signs a message or contacts the relay.

**Staging abandoned** means the destination service is absent.
The ID, dedicated account and public key stay reserved by default.
No private data is removed. **Keep the account offline.** Have the
custodian secure or retire the transfer, managed key, partial imports,
grants and backups under your retention policy. A grant remains valid.
Independently rule out other supervisors, login sessions, restores and
signing copies before relying on the original worker.

**Only while reserving**, before any import could be attempted, the
custodian can first retire every transfer copy and independently
exclude the destination. If you have confirmed both, you can release
the unused reservation instead with

```sh
buzz-server adopt abandon assistant --transfer-retired
```

This also requires a read-only check as the dedicated account that the
transfer and managed folders are empty. It never removes a key. The
option cannot release a later or already retained attempt.

For automation use `--json` before `adopt`. A successful abandonment
returns v1 JSON on stdout with `data.step` set to `abandoned`,
`data.attempt`, `data.interrupted_step`, `data.reserved`,
`data.service_removed`, `data.data_retained` and `data.next`.
The command reports only this host's managed service. It cannot verify
external exclusion. A refusal exits nonzero with a v1 error on stderr.
Follow `error.message`. For `adoption_ready`, use the return procedure.
Otherwise keep both offline, inspect the service and run
`buzz-server adopt status assistant`. While the step is `abandoning`,
the receipt reserves the account, UID, home and identity even if the
manifest and binding have already been removed. Retry the same command
or use `adopt resume`.
After a disconnect, repeating `adopt abandon` rechecks the same
destination without replaying a start or discarding private files.

## Return to the original

Use this path from a staged worker, a failed trial or a completed handover
while the original is still recoverable. Keep the source stopped.
For as long as you need this path after `finish`, preserve the original
relay, owner, profile, original grant if present and local signing helper.
Changes to them can prevent verification after Pi has been excluded.

```sh
buzz-server adopt exclude assistant
```

Wait for **Destination service absent, managed restarts blocked**. The CLI
stops and disables Pi, checks the process group through systemd's cgroup,
removes the unit and checks its absence. A stop alone is insufficient.
Review any new files, messages and external effects before resuming work.

Independently prevent all destination workers and other copies from
running. Check other supervisors, login sessions and restores. Keep the
operator's relay access and the dedicated account's local signing helper
available for readback. For example, an administrator can block the
dedicated UID's network access and other launch paths while allowing the
operator's fixed local checks. **If uncertain, leave both offline.**

```sh
buzz-server adopt rollback assistant --destination-excluded
```

Wait for successful revalidation and a **new** challenge. Only then start
the original standalone worker with its original supervisor. Keep Pi
excluded. As the owner use the same channel and another new thread, with
the new exact request. Wait for one reply containing only the new code.

```sh
buzz-server adopt verify-return assistant
```

This rechecks destination exclusion and the signed profile and thread.
The same full grant must still verify on both the profile and the fresh
reply if one was adopted. Keep the managed definition and key intact
for these local checks. Withdrawal and deletion do not revoke the grant.
If readback fails, keep Pi excluded. Retry verification after delivery.
If a new challenge is needed, repeat `adopt rollback` with confirmed
exclusion and leave an already running original alone.

**Returned** retires the held service. Ordinary start and release stay
blocked. Reconcile the retained workspace, sessions and external effects
privately. Revoke unused access and secure or retire transfer copies,
partial staging directories and backups under your retention policy.
`buzz-server delete assistant` after retirement removes management while
preserving private data, the reserved ID and the account.
