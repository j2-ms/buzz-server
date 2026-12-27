# Set up an agent with individual commands

**Here for your first reply?** Use [the guided setup](setup.md) for a
dedicated Pi agent with an OpenAI-compatible API key. It walks you
through the account, the model and your first message in Buzz.

Use this page for Goose, same-account setups, native sign-in, JSON
configuration or any step you want to run separately. If your site
requires [Iron Proxy](iron.md), follow that guide for model access.

[Choose an account](#choose-an-account) → [Create and configure](#create-and-configure) →
[Admit the key and start](#admit-the-key-and-start) → [Check a reply](#first-reply)

Already running? [Diagnose a missing reply](#if-no-reply-appears),
[renew access](#renew-provider-access) or [manage the service](#operate-and-recover).

The individual commands below use `assistant` and `buzz-assistant` as
examples. Substitute your actual ID and Linux account.

## Choose an account

- **Same account.** The worker and Goose run as your login UID under a
  `systemd --user` unit, with access to your login's files and other resources.
  This route needs a working user manager, with no second account or sudo.
- **Dedicated account (recommended for isolation).** A system unit runs the
  worker and its harness at the UID of a
  [pre-existing unprivileged account](service-accounts.md), such as
  `buzz-assistant`. Use explicit operator sudo when asked for privileged actions.
  Guided creation defaults to [Pi](pi.md). You can select the bundled Goose
  harness instead. Existing agents keep their original harness.

Have two things ready for guided setup.

1. **Relay URL.** Use `wss://` or, for literal loopback addresses only,
   `ws://`. The relay must admit a new key without mandatory owner
   attestation (NIP-OA). A managed relay may need an administrator to admit
   the generated key. Keep the existing relay policy in place.
2. **Your public key.** Copy it from your Buzz profile or run
   `buzz users get` on your Buzz device against that relay and copy
   `pubkey`. Use 64 lowercase hex characters or a valid `npub`.
   Buzz Server generates a separate key for the agent.

## Create and configure

Choose **one** route below. Run its `doctor` command first. If it reports a
problem, fix it and repeat the check before creating the agent. These local
checks need no sudo. Provider access and relay admission come later.

**Same account**

Run `buzz-server doctor` to check your user manager and local tools.

```sh
buzz-server create assistant
```

**Dedicated account with Pi**

Run `buzz-server doctor --account buzz-assistant --harness pi` to check
the account, system manager and host tools. [Prepare any missing tools
and check the agent's permissions](pi.md#prepare-once-and-check-each-account)
with your administrator. Pi can run commands and change files as the agent
without asking.

```sh
buzz-server create assistant --account buzz-assistant
```

**Dedicated account with Goose**

Use this route if you want the pinned Goose harness that comes with the
worker. It needs no Pi installation. Run
`buzz-server doctor --account buzz-assistant` to check the account and
system manager.

```sh
buzz-server create assistant --account buzz-assistant --harness goose
```

**What to expect.** The guided prompts ask for the name, optional profile
details, your public Buzz key, relay and private instructions. Input stays
hidden for the key, instructions and private file path. At the instructions
prompt, type one line or press Enter to choose a private file.
Guided creation selects tool and state paths for the chosen route.
Empty optional answers use the shown defaults.
Ctrl+C, Ctrl+D or declining confirmation discards the choices.
On the dedicated route, authorize fixed system tools through ordinary operator
sudo when requested. The dedicated agent receives neither the management CLI
nor a sudo grant. To supply an explicit Goose path for the same-account route
or automate creation, see the [configuration-file method](#configuration-file-method).

Creation leaves the agent **stopped**. Guided setup uses the
[`owner-only` sender policy](#sender-policy). To show **Managed by** in
Buzz, you can sign an optional ownership grant. Review the
[access implications](enrollment.md#before-signing) first. A profile-only
grant covers the public profile. Full ownership also gives the Buzz bridge
the grant and authorizes the agent to direct your Buzz coding agents.
Relay admission may still be required.

Keep setup private. Enter credentials only in the chosen provider's
sign-in flow. For a custom service see [OpenAI-compatible endpoints](#custom-openai-compatible-endpoint).

### Configure Pi

If you require [Iron Proxy](iron.md), skip native setup and follow the
proxy guide while the agent is stopped. Keep provider credentials on the
proxy host.

For an OpenAI-compatible endpoint, [use the guided connection](#custom-openai-compatible-endpoint).
For Pi's native sign-in, run the command below in a private operator
terminal while the agent is stopped.

```sh
buzz-server inference configure assistant
```

In Pi, type `/login`, choose a provider and finish sign-in. Use `/model`
to select a model. Exit with `/quit`, then [admit the key and start](#admit-the-key-and-start).
The login session disables tools and extensions. The worker can use Pi's
native tools. Review [what they can access](pi.md) before starting.

### Configure Goose

For same-account agents and dedicated agents using Goose, keep the agent
stopped and run this in your operator terminal.

```sh
buzz-server inference configure assistant
```

Goose uses a private per-agent HOME. The wizard runs at your login UID for a
same-account agent and at the bound target UID for a dedicated agent. Choose
Goose's mode explicitly. Auto executes enabled tools without per-call approval,
so use it only for an account and workspace whose permissions you authorize.
Modes that ask at runtime can block unattended responses. A cancelled wizard
may exit successfully. If you cancelled, rerun
`buzz-server inference configure assistant` and finish setup before starting.
Once ready, [admit the key and start](#admit-the-key-and-start).

### Custom OpenAI-compatible endpoint

For Pi, run `buzz-server setup assistant` to connect and continue through
admission, or `buzz-server inference connect assistant` for just the
[private connection and test](pi-provider.md). The agent must be stopped.
The CLI keeps existing custom settings intact and won't silently switch
providers. For a required proxy, use [Iron](iron.md).

For Goose, choose **Manual Configuration** → **Search all providers...**.
Search for `OpenAI` and select **OpenAI** (described as “OpenAI models, including
OpenAI compatible ones”). The **Custom Providers** menu is not available on a
fresh Goose profile.

Enter the endpoint's API key when prompted for `OPENAI_API_KEY`. Skip it only if
your endpoint does not require authentication. Answer **Yes** to advanced
settings. Set `OPENAI_BASE_URL` to the full API base URL (for example,
`https://models.example.com/v1`, without `/chat/completions`). Accept the
`OPENAI_HOST` default and leave `OPENAI_BASE_PATH` blank. The explicit base URL
takes precedence. Leave organization and project blank unless your provider
requires them. Choose **No** when asked to set `OPENAI_CUSTOM_HEADERS` unless
your provider needs them. Accept the `OPENAI_TIMEOUT` default, then select
your model and finish the wizard.

## Admit the key and start

**Guided setup.** In an open community, skip the membership request.
If approval is required or you're unsure, ask the community administrator
for regular membership. Run `buzz-server show scout` with your agent ID
in place of `scout`. Use the agent's public key under **Buzz identity**.
Share only the public details in this example.

> Please add Scout to [community name] as a regular member.
> Scout's public key is [agent's 64-character public key].

**Iron Proxy.** Keep the agent stopped. Once any required admission is
confirmed, return to [connect and check](iron.md#3-connect-and-check).

**Direct connection.** Setup prints the request before the start question.
Replace the community name. If you're waiting for approval, press Enter
to leave Scout stopped and resume later with `buzz-server setup scout`.

**Manual setup:** On the Linux host, find the agent's public key in `data.identity`.

```sh
buzz-server --json show assistant
```

You can also run `buzz-server show assistant` and look for `Buzz identity`.
Use the **agent's** 64-character hex key here. Replace the placeholder
before pasting this line into each shell that needs the key.

```sh
AGENT_PUBKEY='paste-the-agent-hex-public-key-here'
```

**Only for a membership-gated relay**, give the administrator this public
key and the community name before the first start. Ask them to admit it
as a regular member under the existing policy. Starting the agent does not
admit it.

**Relay administrator:** If admission is required on a compatible self-hosted
Buzz relay, run `buzz-admin` in the relay's administrative shell, not the
agent's shell. For Docker, open the community relay container's console.
Check that it serves the intended community and set `AGENT_PUBKEY` there
as shown above.

```sh
buzz-admin add-member --pubkey "$AGENT_PUBKEY" --role member
```

This command admits the key without joining default channels. Invite claims
and some other administrator add paths may auto-join channels. Signing
either ownership grant does not join channels or register a relay member.
Both can allow virtual membership on NIP-AA relays.

For a Pi recovery, use [the recovery trial](recover.md#start-once-and-prove-it).

**Direct connection in guided setup.** Once any required admission is
confirmed, approve start in [setup](setup.md#from-your-terminal-to-a-thread).
Skip the manual start commands below.

**Using Iron Proxy?** Keep the agent stopped until you
[connect and check the route](iron.md#3-connect-and-check).

**For a manually configured agent with direct access**, return to the Linux host.
Start the configured agent only after admission. This enables
autostart in its service manager and attempts to publish the public profile.

```sh
buzz-server start assistant
buzz-server status assistant
```

Profile publication, local runtime readiness and a reply are separate checks.
Relay admission and channel membership let the agent participate. Confirm a
reply in your thread before relying on it. If startup reports a failure, follow
its next step and reuse the same key when you retry.

**On your Buzz device**, verify the profile against the same relay before
adding the agent to a channel.

```sh
buzz users get --pubkey "$AGENT_PUBKEY"
```

Check that the returned `pubkey` matches the agent key you copied. The signed
profile contains `is_agent: true`, which compatible Buzz Desktop versions use
to list the identity under **Agents** in **Channel members** and recognize it
in the mention picker.

## First reply

For a running dedicated agent, start with `buzz-server check assistant`.
The [guided check](first-reply.md) walks you through a new message and
checks the reply. The steps below also work for a same-account agent.

For the CLI examples, [set `AGENT_PUBKEY`](#admit-the-key-and-start) on
your Buzz device. Run `buzz channels list` against the same community
and copy the `channel_id` UUID for your test channel. Replace the
placeholder below in that same shell.

```sh
CHANNEL_ID='paste-the-test-channel-uuid-here'
```

### Add the agent once

Community approval and channel access are separate. In Buzz Desktop
0.5.30, open the community and test channel. If the agent's key is already
in **Channel members**, skip this step. Otherwise go to **Channel members
→ Add people and agents** and search for the verified display name. The
agent can appear as a regular member. Match the public key from your
terminal before choosing **Add**.

If the agent is missing, check the community, your permission to add
members, relay admission and startup status. Repeat the profile lookup.
If several names match, you lack permission or Desktop cannot find the
verified profile, ask a channel owner or administrator to add the exact
public key. They can use the following command.

```sh
buzz channels add-member --channel "$CHANNEL_ID" --pubkey "$AGENT_PUBKEY" --role bot
```

Before sending a message, check that the channel contains the key in
`AGENT_PUBKEY`. Skip adding the agent again on future tests.

```sh
buzz channels members --channel "$CHANNEL_ID"
```

### Send one mention and check the thread

Use the Buzz identity you gave `create`. Mention the agent in the test
channel and ask it to reply in the same thread. This can make a model
request. You can do this in Buzz or send the following with the Buzz CLI.

```sh
buzz messages send --channel "$CHANNEL_ID" --mention "$AGENT_PUBKEY" \
  --content 'Please send "Hello from Buzz Server" as a reply in this thread.'
```

Open the original thread. In the CLI, replace `EVENT_ID` with the event
ID returned by `send`.

```sh
buzz messages thread --channel "$CHANNEL_ID" --event EVENT_ID
```

**Success means the agent key you added replied to your message in that
thread.** If you only see your message, refresh the thread or repeat the
thread query every 10–15 seconds for up to a minute. Allow longer for a
slow model. Once you have a reply, [check the fleet](fleet.md) or
[set a reminder to renew access](renew.md).

### If no reply appears

For a running dedicated agent, return to `buzz-server check assistant`.
The same code works for 15 minutes. Check before sending a second message.

Wait and check the original thread as described above before sending another
mention.

1. Check the receiving relay and channel. Ask the relay operator to confirm
   that the agent key is admitted, and verify channel membership for that
   exact key.
2. Confirm the sender is eligible under the [sender policy](#sender-policy)
   and the mention targets the exact agent key.
3. Check `buzz-server status assistant` and fix startup failures first. For a
   same-account agent, `buzz-server logs assistant` shows sanitized lifecycle
   events. Dedicated agents report [last-observed outcomes](service-accounts.md#diagnose-a-silent-agent).
4. If provider access expired or was revoked, follow [Renew provider access](#renew-provider-access).
5. If the original thread still has no reply, retry once with a synthetic
   message asking the agent to post in the original thread. Publishing a reply
   requires the Buzz messaging tool. If it still fails, report CLI and harness
   versions, lifecycle status and what each check established. Keep prompts,
   keys, provider settings and private logs private.

## Alternatives

### Configuration-file method

For dedicated Pi, [prepare the approved inputs](inputs.md) with
`buzz-server inputs prepare assistant`. It creates the files and checks
their contents before an account is bound. Use the manual steps below
for Goose or an existing configuration.

1. Run `install -d -m 700 "$HOME/.config/buzz-server"`. Set `umask 077`, then
   create `agent.json` and `prompt.txt` there with mode `0600`. Put the system
   prompt in `prompt.txt`. Keep private keys and credentials out of arguments,
   shell history and agent JSON.
2. Save the following as `agent.json`. Replace the relay URL, owner **public** key (64 lowercase hex characters), and absolute paths. The owner is the Buzz identity allowed to prompt this agent.

   ```json
   {
     "relay_url": "wss://relay.example.com",
     "owner": "REPLACE_WITH_OWNER_HEX_PUBKEY",
     "profile": {"name": "Server assistant", "about": "Managed on Linux", "avatar": ""},
     "prompt_file": "/home/operator/.config/buzz-server/prompt.txt",
     "harness": {"kind": "goose", "command": "/usr/local/bin/goose"},
     "provider": {"kind": "goose-managed"}
   }
   ```

   With `--config`, the file selects the harness. Omit `--harness`. This
   example selects Goose. For dedicated Pi, replace both
   [the harness and provider fields](pi.md#host-prerequisites).

   The dedicated Goose route replaces the harness path with its pinned staged Goose.
   Only the prompt path must exist under the operator login. The same-account
   route uses the supplied absolute Goose executable. On that route use
   `buzz-server doctor --config FILE` to check that executable.

3. Set `config="$HOME/.config/buzz-server/agent.json"` in your terminal, then
   run the command for your route.

   **Same account**

   ```sh
   buzz-server create assistant --config "$config"
   ```

   **Dedicated account**

   ```sh
   buzz-server create assistant --account buzz-assistant --config "$config"
   ```

4. [Configure Goose](#configure-goose) or [configure Pi](#configure-pi), then continue with
   [Admit the key and start](#admit-the-key-and-start) to get the public key.

### Channel sessions and core memory

Add either or both fields to the agent JSON for `create --config` or
`configure ID --config`. Upgrade an older dedicated worker with
`buzz-server worker upgrade ID` before changing these settings.

```json
{"session_policy": "thread", "memory_enabled": false}
```

- `session_policy` defaults to `"channel"`, one provider session per channel.
  Use `"thread"` to start a separate session for each root message and
  reuse it for follow-ups. DM scope stays the same.
- `memory_enabled` defaults to `true`. Set it to `false` to skip automatic
  Buzz core memory injection when a session starts. Saved memory remains
  available through explicit `buzz mem` commands.

Existing agents without these fields use the defaults. Omit a field during
reconfiguration to keep its current value. Set it explicitly to restore its
default. Check both values in `buzz-server --json status ID` under
`configuration`. If a dedicated configuration change is interrupted and the
settings are unconfirmed, `session_policy`, `memory_enabled` and `sender_policy`
all report `null`. Retry the original `configure` command before starting.
An interrupted `senders` edit leaves only `sender_policy` unconfirmed.
Sender access and the agent key are independent of these choices.

Before rolling back to a worker that only supports the defaults, explicitly
restore `"session_policy": "channel"` and `"memory_enabled": true` with
`configure ID --config`. If that could mix unrelated threads or expose
unwanted context, keep the agent stopped.

### Sender policy

Guided creation uses `owner-only`. **That includes verified agents you own.**
The configured owner is the Buzz account identified by the public key in
`owner`. This can be someone other than the Linux operator. An optional
[public ownership grant](enrollment.md) is a separate step.

**Change an existing agent.** Use the ID of the agent that **receives**
the messages. For example, to let one coordinator wake a worker, check
the coordinator's public key in Buzz or with `buzz-server show coordinator`.
Then open a private terminal on the worker's host.

```sh
buzz-server senders worker
```

1. Read the current policy. Choose `selected`. The guide replaces the list,
   so enter every key you want to keep. Paste one public `npub` or 64-character
   lowercase hex key at each hidden prompt. Press Enter on an empty line to
   finish. Leave out the owner. Never paste a private key.
2. Review who will qualify and how many keys were added or removed. A running
   worker will restart. Let active work finish before approving. A stopped
   worker stays stopped. Press Enter at confirmation to cancel without changes.
3. Check `buzz-server status worker`. You should see `selected` and one
   explicit key. To remove the coordinator, repeat the command, choose
   `selected` and press Enter at the first key prompt. Confirm **zero** extra
   keys. Only the configured owner can now wake this worker.

This also works before the first start. A dedicated agent uses operator
sudo after approval. If the CLI has no independent record of the configured
owner, it asks for that public key before accepting a new selection.
The agent keeps its identity, profile, owner, grant, relay, instructions
(including the fallback), harness, provider, sessions and memory settings.
Other agents keep their own policies.

| Mode | Eligible senders in joined channels |
| --- | --- |
| `owner-only` | The configured owner and agents with a verified attestation to that same owner. |
| `selected` | The configured owner and only the listed keys. Use 0–128 distinct public keys as 64 lowercase hexadecimal characters. Leave out the owner's key. |
| `allowlist` | The configured owner, their verified agents and specifically listed human or agent keys. Include 1–128 distinct public keys as 64 lowercase hexadecimal characters. |
| `anyone` | Any eligible sender. Select this explicitly with an empty `allowlist`. |

**After an interruption**, run `buzz-server status worker`. If the stop
is unconfirmed, use `buzz-server stop worker` first. If a guided edit is
pending, rerun `buzz-server senders worker` to finish the exact selection
you approved. It stays stopped on retry. If the agent was set to run before
the interruption, the guide shows how to put it back online. Check the
result before using `buzz-server start worker`. If the new policy is already
saved, check the service state before requesting another start.

**For a new agent or automation**, use the [configuration file](#configuration-file-method).
This field limits direct requests to just the owner. To add a coordinator,
put its public hex key in the array.

```json
{"sender_policy": {"mode": "selected", "allowlist": []}}
```

For new Pi agents, [prepare private inputs](inputs.md) with
`--senders selected`. Add `--allowlist FILE` to include specific peers.
Omitting the field during full reconfiguration keeps the previous policy.
Status shows the mode and key count without listing keys. See
`data.configuration.sender_policy.mode` and
`data.configuration.sender_policy.allowlist_count` in `buzz-server --json status worker`.
An interrupted full `configure` still requires the original file. Retry that
command while stopped, even if you only changed the instructions.

Add both agents to a shared channel and have the coordinator mention the worker.
Buzz ACP checks the signed event's author before queueing a turn, including for
thread replies and DMs. Names and shared ownership alone cannot pass `selected`.
Relay admission, membership and mention requirements still apply. The
[DM rule](https://github.com/block/buzz/blob/desktop-v0.5.30/crates/buzz-acp/src/lib.rs#L569-L590)
also requires the configured owner or a verified same-owner agent. A listed external
key can therefore direct the worker in a joined channel but cannot do so
by DM. No sender policy changes [ownership grants](enrollment.md), hides
channel history or limits tools the harness can use. Protect the service
account and its private files. Anyone controlling the signing key can use
another client.

**Workflows.** Buzz ACP checks delegated workflow authority separately.
`selected` also requires the event's actual signing key. A relay-signed
workflow normally cannot wake this worker, even if you own the workflow.
Keep relay signing keys out of the list. Listing one would also authorize
eligible direct requests signed by that relay. Running a workflow never adds
its caller to the worker's list.

**Compatibility.** This mode requires the pinned Buzz Desktop v0.5.30
`buzz-acp` binary, sealed Linux memory files and access to the worker's
open files through `/proc` from a process running as the same user.
Each launch verifies the binary and binds the exact author filters to its
[subscription rules](https://github.com/block/buzz/blob/desktop-v0.5.30/crates/buzz-acp/src/filter.rs#L343-L450).
The worker holds the files open. The bridge, harness and tools do not
inherit those file descriptors. An incompatible bridge or denied access
blocks activation. Keep host access controls in place and check the
installation with the host administrator. Check a same-account install with
`buzz-server doctor --config "$config"`. For an older dedicated worker,
run `buzz-server worker upgrade worker` before configuring this mode.
See [worker upgrades and rollback](service-accounts.md#upgrade-one-worker) for checks that
keep the policy in force across a switch.

## Operate and recover

- Start with [`buzz-server fleet`](fleet.md) to see which agents need attention.
  `list` shows managed agents and requires every entry to be readable.
  `logs` is available for same-account lifecycle events only. For automation
  put `--json` **before** the subcommand. Successes go to stdout and errors to stderr.
- After editing the JSON or prompt, run `buzz-server configure assistant --config "$config"`.
  Use the original harness. This replaces the configuration, preserves the
  agent key and restarts an agent set to run. Omit the sender policy to keep
  the selected policy. An intentionally stopped agent stays stopped. This
  command does not run provider setup.
- `start` enables the unit in its manager. Same-account services use
  `systemd --user` and depend on the operator's user manager. Dedicated services
  use the system manager. For logout and reboot verification see
  [issue #4](https://github.com/j2-ms/buzz-server/issues/4).
  A new dedicated service waits for profile publication and a locally running
  worker. The CLI observes startup for up to ten seconds. Systemd can keep
  trying in the background. It allows four starts in five minutes, including restarts
  after runtime crashes, and stops sooner on a classified refusal. Use
  `buzz-server status assistant` to see the latest stage,
  `buzz-server stop assistant` to cancel, or `buzz-server start assistant`
  after correcting a failure.
- Wait for active work to finish before using `buzz-server restart assistant`.
  This interrupts work in progress. It checks the stop before starting
  and enables automatic starts, even for a previously stopped agent.
  Use `buzz-server stop assistant` to leave automatic starts off. If a
  restart is interrupted, inspect `buzz-server status assistant` first.
- `buzz-server delete assistant` verifies stop and removes the managed unit and
  agent definition. For a same-account agent, it retains the key, prompt,
  Goose credentials and work in the operator's agent state directory (by
  default under `${XDG_DATA_HOME:-$HOME/.local/share}/buzz-server/agents`).
  For a dedicated agent, it retains the private state and staged worker/tools
  under the bound account's home, plus the operator binding and removal proof.
  The retained data reserves the ID on both routes. Linux accounts and past
  Buzz messages are retained.
- To [remove a retired signing key from this host](purge.md), start with
  `buzz-server purge preview assistant`. Verify the complete public key,
  especially if a replacement has the same display name. Removal is
  irreversible and requires a separate confirmation.
- Updating or reinstalling the operator CLI leaves staged dedicated workers
  and tools in place. Use `buzz-server maintain preview` to check eligibility
  for a [pilot-first worker upgrade](maintenance.md) without changing services.
  Keep the operator state and bindings. Do not edit units by hand. CLI
  uninstall requires verified deletion of each dedicated agent. Retry
  incomplete create or delete operations first. Same-account `start` refreshes
  its user unit after a CLI reinstall.

### If a unit override blocks management

Loaded unit overrides can block `stop`, `status`, `show` and even `list`.
Shared overrides in `service.d/` or `buzz-server-.service.d/` on the
manager's search path can affect every managed agent. For a dedicated
agent, use `buzz-server --json account-plan --account buzz-assistant --id assistant`
with the original account, agent ID and state directory. Inspect
`systemctl --system cat UNIT` using the plan's exact `unit` even if status
is blocked. For same-account units use
`systemctl --user cat buzz-server-assistant.service` for `assistant`.
Ask the administrator responsible for the override to remove the conflict
and reload that manager. Retry `stop` before deleting anything. If a
stop failed, assume the agent could still be running.

### Renew provider access

For an [Iron-protected agent](iron.md#verify-an-existing-route), renew access at the proxy and
verify a new brokered request. Native login is blocked.

For the OpenAI-compatible connection made with `setup`, wait for the
agent to finish its work. Stop it with `buzz-server stop assistant`, then
run [`buzz-server inference connect assistant`](pi-provider.md). Type
`back` at the test prompt to replace the saved connection. After the
model answers, restart only if it was running before. Check a fresh
reply with `buzz-server check assistant`.

For several native sign-ins, use the [private renewal queue](renew.md).
For a single direct sign-in, check that the agent has finished its work.
Note whether it was running, then stop it from your operator login.

```sh
buzz-server stop assistant
buzz-server status assistant
```

Continue only after systemd reports the service stopped. Open setup for
the same agent in a private terminal.

```sh
buzz-server inference configure assistant
```

- In Pi, use [`/login`](#configure-pi) to authorize the provider again.
- In Goose, choose **Configure Providers**, select the existing or replacement
  provider and complete its normal credential entry or sign-in.

Enter authorization only in the harness's private terminal. Keep credentials
from your own login out of the agent's setup. If you cancel or encounter an
error, keep the agent stopped and retry. A clean exit alone gives no evidence
that the provider accepts the new authorization.

Leave a deliberately stopped agent stopped. When you are ready to restore
service, run `buzz-server start assistant` and
[read back a new reply](#first-reply) from the original Buzz public key. The
existing identity, profile, channel memberships and working files carry over.

## Goose setup and private state

Same-account agents use Goose. When creating a new dedicated agent
interactively, choose `--harness goose` for Goose. The default is
[Pi](pi.md). See the [other host-installed harnesses](harnesses.md).
Scripted Goose configuration requires
`harness: {"kind": "goose", "command": "/absolute/path/to/goose"}` and
`provider: {"kind": "goose-managed"}`. Goose owns provider selection, model and
credentials. Do not add `model` or `env_file` to agent JSON or create a provider
environment file. A new agent can be created before Goose is configured.

If you tried an older, unreleased build, `status` shows its old provider mode
as `obsolete`. That mode cannot launch. You can still stop or remove the
agent, or replace its configuration without creating a new identity. Run
`buzz-server stop assistant`, then `buzz-server configure assistant --config /absolute/path/to/current.json`,
where `current.json` uses the schema above. This leaves the agent stopped so
you can set up Goose before starting it. Old credential files are not read,
imported, or removed.

To change Goose settings, follow [Renew provider access](#renew-provider-access).
Setup requires a stopped service and an empty service cgroup. Use your
operator login and a private terminal with no redirects, recording or
`--json`. The wizard opens the same private home and working directory
as the agent. It receives no Buzz identity key or provider overrides from
your shell. The running bridge receives the Buzz key.

**Credentials remain on disk after deletion.** With `GOOSE_DISABLE_KEYRING=1`
for setup and runtime, Goose 1.60.2 uses its native mode-0600 secret file.
Settings live under `agents/<id>/home` and working files under
`agents/<id>/work`. These directories are private to the Linux account.
Goose and its tools retain that account's permissions.

Status reports provider `goose-managed` and model `null` because Goose
owns both choices. Buzz Server leaves Goose settings private and keeps
wizard output out of lifecycle logs. Setup can exit successfully after
cancellation or leave partial changes behind. Check provider access and
[a fresh reply](#first-reply) separately.

Other management commands and updates may wait while the wizard runs
and cleans up. **Do not forcibly kill the managing CLI.** Use Goose's normal
cancellation controls and wait for the CLI to return. After a forced kill
or host failure, resolve any remaining wizard process before managing the
agent again. Older dedicated units without a readiness signal keep their
original retry policy and report local readiness as unobserved.
See [Goose setup checks](testing.md#goose-focused-offline-checks)
and [first-reply test coverage](testing.md#what-the-tests-prove) for the
limits of offline verification.
