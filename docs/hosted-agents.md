# Self-hosting with stock Buzz Desktop

**Decision · 21 December 2026 · [Milestone 06](https://github.com/j2-ms/buzz-server/milestone/14)**

You can already close Desktop and get replies from a running Buzz Server
agent. Replacing `buzz-acp` while keeping that independence is the hard part.
**Keep existing identities where they are.** We found no released combination
we can recommend for this switch. Our first choice for a future trial is
Buzz's proposed **server pairing and `buzz-agent-host`**, if upstream ships
and maintains both ends.

[What to do today](#what-to-do-today) · [How hosting works](#who-runs-the-agent) ·
[Candidates](#what-we-checked) · [Pilot criteria](#when-to-try-it) ·
[Reproduce the tests](hosted-trial.md)

## What to do today

- **Already running an agent?** Check `buzz-server fleet assistant` with your
  agent ID. Keep the [pinned tools](qualification.md#can-we-get-buzz-acp-without-desktop)
  together and review [who can prompt it](quickstart.md#sender-policy).
  Upstream [removed the bridge](https://github.com/block/buzz/pull/10347)
  on 10 December. The old package still works in our tested setup. Don't
  count on future security fixes. If that risk is unacceptable,
  [hold the agent and verify the hold](fleet.md#block-restarts-for-one-agent).
  The hold covers only the service managed by this CLI.
- **Missing from the Agents page?** If a model call is acceptable,
  [mention the verified agent](quickstart.md#send-one-mention-and-check-the-thread)
  in a test channel it already belongs to.
  A profile can show an owner without an entry in Desktop's agent list.
  [Other operators report this too](https://github.com/block/buzz-app/issues/4617). Don't recreate the
  agent, copy its key to a provider or sign a broader grant to fix visibility.
- **Need a maintained replacement before going live?** Defer that rollout.
  Neither a plugin nor a newer Goose binary supplies the missing listener.
  Keep [retired remote management](desktop.md) disabled.

## Who runs the agent?

A hosted agent can live on your own hardware. The **hosted provider** holds
its key, stays connected to the relay, checks senders, runs tools and signs
replies while the laptop is off. The model provider handles inference.
We want to operate the host on Linux and get fixes from its publisher.
Buzz Server should never need to build a bridge, carry Desktop patches or
accept inbound management commands to do it.

| Step | [Stock v1.0.21](https://github.com/block/buzz-app/releases/tag/v1.0.21) with a hosted plugin | Proposed native pairing |
| --- | --- | --- |
| Add | [Register a remote type](https://github.com/block/buzz-app/blob/f5188de0b85e9fe0e57009a77a1c135d632b8738/src/features/agents/service.ts#L2127-L2181) under [Custom → Harness](https://github.com/block/buzz-app/blob/f5188de0b85e9fe0e57009a77a1c135d632b8738/src/bundled/agents/AgentCreateDialog.tsx#L691-L716). The provider creates the key and returns the public part. | [Desktop generates fresh keys after confirmation](https://github.com/block/buzz-app/blob/9f5e10a84b2510460c83b2e992ff5fb02661292a/src-tauri/src/pairing/identity.rs#L62-L117) and transfers them to your host. Goose, Codex and Claude Code are proposed. Pi isn't listed. |
| Start | Desktop [checks the key, saves pending setup and supplies owner proof](https://github.com/block/buzz-app/blob/f5188de0b85e9fe0e57009a77a1c135d632b8738/src/features/agents/service.ts#L4565-L4653). The provider publishes the profile and runs the agent. Retry unfinished setup with the same key. | [The host](https://github.com/block/buzz-app/pull/5451) stores one owner's agents and connects them to the relay. [Pairing](https://github.com/block/buzz-app/pull/5444) and running the service are separate steps. |
| Find | The owner signs a [kind 30177 listing](https://github.com/block/buzz-app/blob/f5188de0b85e9fe0e57009a77a1c135d632b8738/src/features/agents/service.ts#L729-L762). Desktop [matches the runtime to a registered plugin and type](https://github.com/block/buzz-app/blob/f5188de0b85e9fe0e57009a77a1c135d632b8738/src/features/agents/service.ts#L8049-L8073). The agent signs its own kind 0 profile. | The [listing uses a self-hosted tag and requires relay config support](https://github.com/block/buzz-app/blob/9f5e10a84b2510460c83b2e992ff5fb02661292a/src/features/agents/service.ts#L7586-L7637). Desktop treats it as [running elsewhere](https://github.com/block/buzz-app/blob/9f5e10a84b2510460c83b2e992ff5fb02661292a/src/features/agents/service.ts#L8514-L8534). |
| Remove | Desktop [tries to archive first](https://github.com/block/buzz-app/blob/f5188de0b85e9fe0e57009a77a1c135d632b8738/src/features/agents/service.ts#L7288-L7368). The [provider must stop execution and delete the key](https://github.com/block/buzz-app/blob/f5188de0b85e9fe0e57009a77a1c135d632b8738/src/features/agents/types.ts#L1525-L1529). Finishing removal in Buzz after a provider failure can hide a running agent. | [The server observes a relay archive](https://github.com/block/buzz-app/blob/9f5e10a84b2510460c83b2e992ff5fb02661292a/src/features/agents/service.ts#L7679-L7708). [Retirement replaces the key and local removal deletes the directory](https://github.com/block/buzz-app/blob/10b512f9e8c06d59f6dafa14fd132967160dbd63/src/headless/agent-store.ts#L200-L211). Neither operation proves a live process stopped. |

**Treat hosting as a grant of authority.** The plugin runs
[without a sandbox](https://github.com/block/buzz-app/blob/f5188de0b85e9fe0e57009a77a1c135d632b8738/docs/plugin-trust.md#L3-L39). In the released
flow, the owner keeps their private key but the provider receives a
[full, permanent owner attestation](https://github.com/block/buzz-app/blob/f5188de0b85e9fe0e57009a77a1c135d632b8738/src-tauri/src/identity.rs#L92-L104).
Someone with the agent key and proof could instruct other
[agents that trust the same owner](https://github.com/block/buzz-app/blob/f5188de0b85e9fe0e57009a77a1c135d632b8738/src/features/agents/owner-attestation.ts#L206-L236).
Unlisting cannot [revoke a copied grant](enrollment.md#before-signing).

Buzz Server [retains keys and private state on deletion](quickstart.md#operate-and-recover).
Mapping Desktop removal to `buzz-server delete` would break the provider's
promise. Deleting the key would break ours. Neither creation flow establishes
safe adoption of existing agents. Stock Desktop even rejects a returned key
it already knows.

## What we checked

**Start with upstream.** The [per-agent relay change](https://github.com/block/buzz-app/pull/5450)
merged. [Desktop pairing](https://github.com/block/buzz-app/pull/5444) and [the Linux host](https://github.com/block/buzz-app/pull/5451)
were still drafts. This is a separate path from the plugin interface and
from [the earlier draft to run a saved agent on its original computer](https://github.com/block/buzz-app/pull/967).
The [example image](https://github.com/block/buzz-app/blob/10b512f9e8c06d59f6dafa14fd132967160dbd63/deploy/buzz-agent-host/chart/README.md#L1-L31)
requires separately supplied tools. A Dockerfile alone leaves us responsible
for a build. We found no matching host in the [stock release](https://github.com/block/buzz-app/releases/tag/v1.0.21).

**Tested alternative.** The [Sagmans plugin](https://github.com/sagmans/buzz-plugin-tailscale-host/blob/b29720f880d4555d4bdf606cf564cc6eb6502ef8/plugin/plugin.js#L4815-L4876)
worked with the released Desktop service and a simulated host in our
[offline trial](hosted-trial.md).
Its separate [runner](https://github.com/sagmans/buzz-plugin-tailscale-host/blob/b29720f880d4555d4bdf606cf564cc6eb6502ef8/runner/README.md#L3-L18) uses Desktop internals.
We found no [published release](https://github.com/sagmans/buzz-plugin-tailscale-host/releases).
[Setup changes accounts and sudo rules](https://github.com/sagmans/buzz-plugin-tailscale-host/blob/b29720f880d4555d4bdf606cf564cc6eb6502ef8/runner/README.md#L138-L161).
[Harnesses share a login and same-owner agents can trigger one another](https://github.com/sagmans/buzz-plugin-tailscale-host/blob/b29720f880d4555d4bdf606cf564cc6eb6502ef8/runner/README.md#L488-L516).
Removal can [log surviving children](https://github.com/sagmans/buzz-plugin-tailscale-host/blob/b29720f880d4555d4bdf606cf564cc6eb6502ef8/runner/src/agents.ts#L425-L440)
and [erase key and session records](https://github.com/sagmans/buzz-plugin-tailscale-host/blob/b29720f880d4555d4bdf606cf564cc6eb6502ef8/runner/src/store.ts#L177-L184).
Keep it a reference for tests.

| Other option | Why it doesn't meet this need |
| --- | --- |
| [Builderlab](https://github.com/block/buzz-app/blob/f5188de0b85e9fe0e57009a77a1c135d632b8738/src/bundled/builderlab/README.md#L73-L99) | An example of provider-managed hosting. We need to run it ourselves. |
| [Beacon](https://github.com/10Legs/buzz-beacon-agent-plugin/blob/920293129edf0def343c00d01010d7feb9b49a1a/deploy/buzz-agent@.service.example#L9-L11) and [Hivepod](https://github.com/roks0n/hivepod/blob/8894b26bebc78cdd40500b9ff115e17176ee8c5c/README.md#L15-L23) | The always-on paths still use `buzz-acp`. Moving tool execution over SSH alone leaves Desktop responsible for listening. |
| [buzz-host v0.1.38](https://github.com/ytheesh96/buzz-host/releases/tag/v0.1.38) | Ships Linux assets, but its [forked registration](https://github.com/ytheesh96/buzz-app/blob/1d9b1068cb107bfdf395b9c0eb0cfdcb3fc264e9/src/bundled/self-hosted-agents/type.js#L1141-L1178) supplies `models` and `attention.get`. [Stock validation](https://github.com/block/buzz-app/blob/f5188de0b85e9fe0e57009a77a1c135d632b8738/src/features/agents/service.ts#L2158-L2181) forbids hosted `models` and requires `read` for attention. |
| [Missbot](https://github.com/hutchisr/missbot/blob/c5c04c870878e841f79d811a9b861ef548d5c6ae/README.md#L183-L278) | A specific bot with one configured identity. It stores a management token unencrypted in browser storage and clears private conversations on removal. |

## When to try it

Reopen qualification when a publisher ships compatible stock Desktop and
self-hosted Linux versions with verifiable artifacts, a security update
path and rollback instructions. Prefer native pairing. Reconsider an
independently maintained provider if it meets the same tests without a fork
or a runtime build here.

Start with **one disposable Goose agent and a new test owner**. Require
[the closed-Desktop trial](hosted-trial.md#before-a-pilot) to pass on an
isolated relay. Keep the current fleet untouched. Existing identities and
Pi each need separate qualification even if the new agent succeeds.
