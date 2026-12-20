# Host-installed harnesses for dedicated agents

Guided creation with `--account` defaults to [Pi](pi.md). The
[Pi reboot trial](testing.md#dedicated-pi-reboot-trial) verified a signed
threaded reply before and after reboot using the packaged worker and a
local model fixture. Choose `--harness goose` to use the worker's pinned
[Goose integration](testing.md#v050-dedicated-goose-trial). Same-account
agents use Goose. A CLI update leaves existing agents on their chosen harness.

Codex and Claude Code remain experimental. Verify a signed threaded reply,
authorization renewal and lifecycle behavior on your host before relying
on an integration.

## Prepare the host

Use one pre-existing [dedicated Linux account](service-accounts.md) per agent.
Have the administrator install and verify the upstream runtime and its ACP
adapter independently. Use the exact entry points below. They must be executable
by both the operator and the dedicated account. Use regular root-owned files
without setuid, setgid, group or other write permissions. An entry point can
also be a single symlink to such a file, as with a system npm installation.
Use real root-owned directories without group or other write access throughout.
Ensure all interpreter and package dependencies are trusted, including Node
on the fixed system path for JavaScript launchers.

Buzz Server checks entry points during creation and again at setup and launch.
Pi preflight also checks the npm package versions. The administrator is
responsible for installation and package authenticity. Keep versions and
checksums for the complete installation. Never run these tools as root.
The usual worker still includes its pinned Buzz tools and Goose. Worker upgrade
and rollback affect that payload. They leave the external runtime unchanged.

Use ACP v1 with these adapters. The [pinned bridge](https://github.com/block/buzz/blob/desktop-v0.5.30/crates/buzz-acp/src/acp.rs)
advertises version 2 with the older `clientInfo` field. The
[newer v2 protocol](https://github.com/agentclientprotocol/typescript-sdk/blob/v2.15.0/src/v2/schema/types.gen.ts)
requires `info` during initialization. Switching to a dual-version adapter
without forcing v1 can prevent startup. The bridge includes standing
instructions with a turn for legacy adapters. Do not assume a separate
system role or rely on prompt text to enforce access.

### Codex

- Provide [Codex](https://github.com/openai/codex) at `/usr/local/bin/codex` and
  [codex-acp](https://github.com/agentclientprotocol/codex-acp) at
  `/usr/local/bin/codex-acp`. Use the [2.2.2 adapter](https://registry.npmjs.org/@agentclientprotocol%2fcodex-acp/2.2.2)
  with `@openai/codex` 0.160.1. Adapter 2.16.1 selects incompatible ACP v2.
- Setup runs `codex login --device-auth`. Follow the
  [device login instructions](https://developers.openai.com/codex/auth)
  in a private terminal. This requires an account permitting device login.
  Setup and runtime share the agent's private `HOME/.codex` as `CODEX_HOME`.
  `CODEX_PATH` selects the same CLI for the adapter's app server.
- The [pinned Buzz bridge](https://github.com/block/buzz/blob/desktop-v0.5.30/crates/buzz-acp/src/config.rs)
  generates a Codex network access override for the workspace sandbox.
  Plan for outbound network access and limit it at the host if required.

### Pi

- [Check the host and review Pi's tool access](pi.md) with
  `buzz-server doctor --account buzz-assistant --harness pi` before creation.
- Provide [Pi](https://github.com/earendil-works/pi/tree/main/packages/coding-agent)
  at `/usr/local/bin/pi` and [pi-acp](https://github.com/svkozak/pi-acp) at
  `/usr/local/bin/pi-acp`. Use Pi 1.10.0 and pi-acp 0.0.36
  with Node 22.19 or later. For scripted creation set the JSON harness kind
  to `pi`, command to `/usr/local/bin/pi-acp` and provider kind to `pi-managed`.
- Setup opens Pi with sessions, tools and extensions disabled. Run `/login`
  to authorize a built-in provider, then exit Pi. The worker uses the same
  private `HOME/.pi/agent` directory. Its adapter launches Pi in RPC mode,
  with automatic version and model catalog checks disabled. Pi tools may
  run without approval. For [Iron](iron.md), use the proxy setup path.

### Claude Code

- Provide `/usr/local/bin/claude` and `/usr/local/bin/claude-agent-acp`.
  The [adapter release](https://github.com/agentclientprotocol/claude-agent-acp/releases/tag/v0.118.1)
  offers a Linux x64 archive with both executables. Use `--harness claude-code`
  or set the JSON harness kind to `claude-code`, command to
  `/usr/local/bin/claude-agent-acp` and provider kind to `claude-code-managed`.
- Setup uses [Claude Code Console login](https://code.claude.com/docs/en/cli-reference)
  via `claude auth login --console` for API billing. Only proceed with an
  authorized Console account. The worker selects this same executable with
  `CLAUDE_CODE_EXECUTABLE`. Both paths set `CLAUDE_CONFIG_DIR` to the private
  `HOME/.claude` and disable CLI auto-update.
  Buzz Server sets [`CLAUDE_AGENT_ACP_PROTOCOL=v1`](https://github.com/agentclientprotocol/claude-agent-acp/blob/v0.118.1/src/serve.ts)
  to negotiate the compatible protocol.
- Configure a narrowly scoped reply tool while stopped. The tested Claude
  adapter does not advertise `dont-ask`. Check the active native permission
  settings and verify thread readback.

## Authorize a thread reply tool

For Codex and Claude Code the worker provides a stdio MCP server named
`buzz_thread`. Its only tool, `reply`, accepts an existing Buzz message ID
(`parent`) and plain text (`content`). It fetches the message from the
configured relay, verifies the event ID, signature and sender, and takes the
channel from the signed event. It rechecks the running definition before
sending through the worker's Buzz CLI. Text goes over stdin. There is no
model-supplied command, relay, channel, key or file path.

Verify a signed reply from the original agent in Buzz after setup. A tool
completion message alone does not prove delivery.

The tool supports kind-9 messages with one channel tag. It accepts the
principal, configured allowed senders, or a verified same-owner agent with
a valid [ownership grant](enrollment.md). The profile may carry full
ownership or a permanent or unexpired profile-only grant. For allowlisted
senders and `anyone`, the tool queries signed kind-39000 channel metadata.
Direct messages and unresolved channels require the principal or a verified
same-owner agent.
The tool cannot prove an allowed message is the most
recent one. Its authorization covers **any matching parent** the agent can
read. The existing harness can have other tools and retains the service
account's file access. Only authorize unattended posting if you trust it.
A useful prompt instruction is “For a Buzz reply, call buzz_thread's reply
tool with the incoming event ID and your reply text.”

Before granting permission, stop the agent. From the operator login run
`buzz-server account-plan --account ACCOUNT --id ID` to find the data path
and unit. Set `DATA` to the absolute data path and `ID` to the agent ID.
Inspect the verified unit's `ExecStart` for the current absolute `worker.pyz`
path and use that as `WORKER`. Initially it is `$DATA/worker.pyz`. A worker
switch can change this location. Stop Codex and Claude Code before an
upgrade or rollback to prevent automatic restart with a stale tool path.
Update and verify the per-agent registration before restarting.
Use the dedicated account's existing private administration channel to
manage its native settings. Never run these tools as root. Keep existing
configuration entries intact.

### Codex authorization

The worker offers the server through the adapter's session configuration.
It leaves native permissions to the operator. For the tested unattended
setup, merge the following into the agent's private
`$DATA/state/agents/$ID/home/.codex/config.toml` after replacing each
placeholder with the actual value. Only the final line authorizes
unattended use of this specific tool. Omitting the grant cannot ensure
human review because the bridge may approve requests automatically.
If each turn requires a human decision, leave the service stopped.
Keep the Codex sandbox enabled.

```toml
[mcp_servers.buzz_thread]
command = "/usr/bin/python3"
args = ["-I", "/absolute/path/to/worker.pyz", "--reply-tool", "/absolute/data/path/state", "assistant"]

[mcp_servers.buzz_thread.tools.reply]
approval_mode = "approve"
```

### Claude Code authorization

Register the same worker in this agent's private user configuration.
Run the following as the dedicated account with the three variables set
as described above.

```sh
set -eu
export HOME="$DATA/state/agents/$ID/home"
export CLAUDE_CONFIG_DIR="$HOME/.claude"
cd "$DATA/state/agents/$ID/work"
/usr/local/bin/claude mcp add --scope user buzz_thread -- \
  /usr/bin/python3 -I "$WORKER" --reply-tool "$DATA/state" "$ID"
```

For unattended replies, add only `mcp__buzz_thread__reply` to the
`permissions.allow` list in `$CLAUDE_CONFIG_DIR/settings.json`.
The disposable gateway also sets `ENABLE_TOOL_SEARCH=false` for upfront
tool discovery. This setting is optional when the provider supports deferred
tools. Verify the registration after a worker switch. If its path changed,
remove the old user registration with `claude mcp remove --scope user buzz_thread`
and repeat the registration before restarting.

## Create and operate

With the prerequisites in place, run from the operator login.

```sh
buzz-server doctor --account buzz-assistant
buzz-server create assistant --account buzz-assistant --harness codex
buzz-server inference configure assistant
```

The host checks entry points during creation. Keep the same harness when
reconfiguring. Use the operator terminal for native login and renewal.

For automation, omit `--harness` and use [scripted creation](quickstart.md)
with `--account` and `--config`. Replace both entries as shown below.

```json
{
  "harness": {"kind": "codex", "command": "/usr/local/bin/codex-acp"},
  "provider": {"kind": "codex-managed"}
}
```

Keep the same harness for every `configure`. This keeps sessions, credentials
and the working directory with the runtime that created them. Use a fresh
account and identity to evaluate another harness. Stop before repeating
`inference configure` to renew access. Native setup requires a terminal and
ordinary operator sudo authorization. Do not record setup or pass credentials
in configuration. A clean exit alone does not establish provider readiness.

Follow [relay admission and first reply](quickstart.md#admit-the-key-and-start).
Check the reported harness with `buzz-server status assistant`. Retain the
default owner-only sender policy during testing. The bridge uses `dont-ask`.
**An ACP tool request can be approved automatically.** The pinned
[Buzz permission handler](https://github.com/block/buzz/blob/desktop-v0.5.30/crates/buzz-acp/src/acp.rs)
selects `allow_once` whenever offered. The bridge requests `dont-ask`
only from adapters that advertise it. This setting does not prevent
automatic approvals of ACP requests. Only start agents whose tools and
service account access you trust to run unattended.
For a reply the harness must be able to invoke the Buzz CLI without a permission
prompt. Use narrowly scoped native permissions where available. A harness
without a permission mechanism may execute tools directly. Treat the working
directory, agent identity, private settings and other resources accessible
to the service UID as accessible to those tools.

Stop and delete through the usual lifecycle. Deletion retains the private
agent home, including native credentials. Revoke provider access separately.

## Verification

The disposable Ubuntu runner verifies package integrity, native setup
interfaces and ACP initialization separately. It then starts each adapter
in a private network namespace with its own synthetic home, identity,
relay and loopback model. Each trial requires a signed owner mention, the
actual event ID in the model input, a completed turn and exactly one signed
reply under the expected key in the original channel and thread.

| Harness | Loopback fixture | Reply path |
| --- | --- | --- |
| [Codex](../scripts/acceptance_codex.py) | Responses | Codex discovers and invokes the worker's `buzz_thread` tool. The fixture authorizes this tool explicitly. |
| [Pi](../scripts/acceptance_pi.py) | Chat Completions | Pi runs one fixed Buzz command through its native Bash tool. |
| [Claude Code](../scripts/acceptance_claude.py) | Messages | The disposable user registers the worker and approves only its reply tool. The fixture loads tools upfront using [Claude Code's tool search setting](https://code.claude.com/docs/en/mcp). |

The Codex [shell trial](https://github.com/j2-ms/buzz-server/actions/runs/50123421743)
could not start Bubblewrap. The worker tool avoids requiring a shell for
replies. Keep the sandbox intact. The [workflow](../.github/workflows/verify.yml)
requires signed readback. Text-only test runs do not establish reply delivery.
These checks do not exercise hosted inference or real provider login.

`tests/test_harnesses.py` exercises the setup and worker invocation contracts
with synthetic tools. `tests/test_account_cli.py` checks the operator lifecycle.
Neither invokes a provider. For each pair of upstream tools, record exact
versions and follow the [dedicated worker qualification](testing.md#qualify-a-dedicated-worker-release)
with the corresponding native login and an approved isolated model fixture.
Verify identity, sender policy, prompt delivery and signed readback again
after restart, reboot and a worker switch. The Goose backup and restore
procedure has no qualification for alternate harness state.
