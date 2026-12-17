# Alternate harnesses for dedicated agents

Goose remains the default and the [qualified combination](testing.md#v050-dedicated-goose-trial).
The other integrations below are experimental. Each needs separate evidence of
a signed threaded reply, authorization renewal and lifecycle behavior on the
selected host. Use a disposable account and synthetic data for evaluation.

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
It does not install or pin these external tools, authenticate the packages, or
run them as root. Keep versions and checksums for the complete installation.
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

- Provide [Pi](https://github.com/earendil-works/pi/tree/main/packages/coding-agent)
  at `/usr/local/bin/pi` and [pi-acp](https://github.com/svkozak/pi-acp) at
  `/usr/local/bin/pi-acp`. Candidate versions are Pi 1.10.0 and pi-acp 0.0.36
  with Node 22.19 or later. Use `--harness pi`, or set the JSON harness kind
  to `pi`, command to `/usr/local/bin/pi-acp` and provider kind to `pi-managed`.
- Setup opens Pi with sessions, tools and extensions disabled. Run `/login`
  to authorize a built-in provider, then exit Pi. The worker uses the same
  private `HOME/.pi/agent` directory. Its adapter launches Pi in RPC mode,
  with the version check disabled. Pi tools may run without approval.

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
- With the unit stopped, ensure the native permissions allow only the
  intended Buzz operations. Claude Code may deny shell tools under
  `dont-ask`. Check readback before relying on replies.

## Create and operate

With the prerequisites in place, run from the operator login.

```sh
buzz-server doctor --account buzz-assistant
buzz-server create assistant --account buzz-assistant --harness codex
buzz-server inference configure assistant
```

In Desktop, run Connection Test and open Create for a granted account.
Select the harness before creating the agent. The choices reflect CLI support.
The host checks entry points during creation. Older hosts offer only Goose.
Configure retains the original harness even when an older client submits
the edit. Use the operator terminal for native login and renewal.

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

The disposable runner tests each adapter's initialization and native setup
interface with no provider credentials. In a private network namespace,
`scripts/acceptance_codex.py` also sends a signed mention through Buzz,
codex-acp and Codex to a loopback Responses fixture. It requires a completed
text turn. Text alone does not post a reply.

In the [separate signed Codex trial](https://github.com/j2-ms/buzz-server/actions/runs/50119943128)
the tool reported a permission failure. The adapter returned `end_turn`
without posting the requested message. To repeat that stricter test on an
isolated runner, add `--signed-reply` to the same invocation. It requires
a verified reply from the expected key in the original thread. Keep sandbox
protections in place. Until that check succeeds on the intended host, treat
Codex reply delivery as unverified.

`tests/test_harnesses.py` exercises the setup and worker invocation contracts
with synthetic tools. `tests/test_account_cli.py` checks the operator lifecycle.
Neither invokes a provider. For each pair of upstream tools, record exact
versions and follow the [dedicated worker qualification](testing.md#qualify-a-dedicated-worker-release)
with the corresponding native login and an approved isolated model fixture.
Verify identity, sender policy, prompt delivery and signed readback again
after restart, reboot and a worker switch. The Goose backup and restore
procedure has no qualification for alternate harness state.
