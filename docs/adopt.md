# Adopt a standalone Buzz agent on Pi

Keep the original **Buzz public key** when replacing one standalone
`buzz-acp` worker with a dedicated Pi worker on a new Linux host.
Run every `buzz-server` command below as the **destination operator**.
The original host keeps its existing harness, files and supervisor for
rollback. You need no copy of that harness on the new host.

[Check the fit](#check-the-fit) · [Prepare the transfer](#prepare-the-transfer) ·
[Preview and stage](#preview-and-stage) · [Try Pi](#try-pi) ·
[Resume](#after-an-interruption) · [Return to the original](#return-to-the-original)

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

The [destination operator](#destination-operator) can prepare the prompt
and settings independently now. The CLI has no preparation-only import
or preview for those files before key transfer. Avoid using `create` or
`setup` to test them. Those commands can create a new identity.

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
  source settings. The CLI compares it to independent operator inputs.
  It cannot inspect the old host, execute its launch script or discover
  omitted overrides. Set `owner_auth` to `null` only after confirming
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

Use `umask 077`. Prepare a private `pi.json` and a separate reviewed UTF-8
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
`pi.json` only. Compare the preview with the original launch settings
before staging. The source record does not supply these values. Omit both
for channel sessions and automatic core memory injection.

Specify the [sender policy](quickstart.md#sender-policy) on **both** sides,
even for `owner-only`. That mode includes verified same-owner agents.
For `allowlist` use the exact same ordered list of public keys. Use
`anyone` with an empty list only if that was already the authorized policy.
Ensure the original bridge enforces equivalent rules.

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
| Approved inputs lost before the service is ready | There is no cancellation command. The ID, dedicated account and public key stay reserved. Keep the destination offline and leave its private state intact. |
| Startup uncertain | Keep the original offline. Check live status and resume to observe the running trial. |
| Missing or changed owner attestation | Keep the other worker excluded. Stop Pi if running. Check the private source, current profile and effective Buzz auth tag. Never remove the grant or change its scope to pass. |
| No reply yet | Wait for relay delivery and retry `adopt finish` without resending the request. A failed check can leave Pi running. |
| Failed or restarted trial | Keep the source excluded. Run `buzz-server stop assistant`, verify stopped and disabled, inspect new work and fix access. Repeat `adopt start` with both confirmations for a fresh code, or exclude Pi below. |
| Exclusion uncertain or state inconsistent | Prevent both workers from running. Investigate the service, processes and private records before proceeding. Never clear a receipt to bypass a check. |

An `installing` receipt alone cannot tell you whether the service exists.
Check `buzz-server --json status assistant`. If `data.phase` is `ready`,
Buzz Server has recorded the installation and you can still
[exclude Pi](#return-to-the-original). If exclusion fails, keep both
workers offline. Ordinary `delete` cannot release an unfinished adoption.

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
