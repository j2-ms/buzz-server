# Reproduce the hosted-agent trial

For contributors evaluating a replacement. Operators can start with the
[self-hosting decision](hosted-agents.md). This experiment adds no runtime,
plugin or dependency to Buzz Server.

## Results on 21 December 2026

| Isolated check | Result | What we learned |
| --- | --- | --- |
| Five [Desktop v1.0.21](https://github.com/block/buzz-app/releases/tag/v1.0.21) test files | 1,127 passed, one skipped | Includes [pending setup and retry](https://github.com/block/buzz-app/blob/f5188de0b85e9fe0e57009a77a1c135d632b8738/src/features/agents/service.test.ts#L19681-L19839), the hosted picker, owner checks and removal. The skipped test concerns a scheduled command's child and MCP identity. |
| [Provider trial](../scripts/hosted-trial.test.ts) | One passed | Desktop accepted the real [Sagmans type](https://github.com/sagmans/buzz-plugin-tailscale-host/blob/b29720f880d4555d4bdf606cf564cc6eb6502ef8/plugin/plugin.js#L4880-L5003). After a failed activation, a fresh service reading saved state finished setup without a second provision. Rename kept the key. A failed removal warned that the agent could still be running. Retrying completed cleanup. |
| [Proposed host](https://github.com/block/buzz-app/tree/10b512f9e8c06d59f6dafa14fd132967160dbd63/src/headless) unit tests, separately | 72 passed with container init | Includes pairing payload checks, [batch recovery and locking](https://github.com/block/buzz-app/blob/10b512f9e8c06d59f6dafa14fd132967160dbd63/src/headless/agent-store.test.ts), archive handling and tool processes. Without init, 71 passed and [the child PID check](https://github.com/block/buzz-app/blob/10b512f9e8c06d59f6dafa14fd132967160dbd63/src/headless/node-host.test.ts) failed. The check alone doesn't distinguish a live child from an unreaped one. |

The provider trial calls the plugin's `apply` with Desktop's
[service fixture](https://github.com/block/buzz-app/blob/f5188de0b85e9fe0e57009a77a1c135d632b8738/src/features/agents/service-setup.ts). It simulates the
helper, storage, grant and relay, including the listing writes. Restart here
means constructing a second service in the same process. The first activation
and first delete deliberately return HTTP 503. Expect a warning on stderr.
The test asserts the exact sequence of requests that change state.

We did **not** run the packaged UI, install a plugin, pair a server, execute
the community runner or exchange a real message. The draft tests exercise a
different design. They say nothing about pairing with v1.0.21.

## Repeat offline

This trial runs outside Buzz Server CI. When updating a pin, review the
fixture against the new contract, verify the plugin digest, rerun all three
checks and update the results and decision together.

Use a disposable, unprivileged Linux environment with no host home directory,
keys, tokens, agent sockets or container control socket. Use a fresh test
directory. Only fetch sources and dependencies while online. Review them
before running any code. We used Ubuntu 24.04 amd64, Node 24.24.0,
pnpm 12.29.0 and Vitest 5.1.2. Limit each job to 1.5 CPUs, 2,400 MiB,
256 processes and 315 seconds, with a 225-second CPU limit per process.
Use an init process to reap children. Run one job at a time.

Stage these **clean, disposable** Git checkouts side by side. Use the full
commit IDs below, even if a branch moves. Verify the Desktop tag against
the release's [source record](https://github.com/block/buzz-app/releases/download/v1.0.21/SOURCE_COMMIT).

| Directory | Source and commit |
| --- | --- |
| `app` | [block/buzz-app v1.0.21](https://github.com/block/buzz-app/tree/f5188de0b85e9fe0e57009a77a1c135d632b8738) · `f5188de0b85e9fe0e57009a77a1c135d632b8738` |
| `provider` | [sagmans/buzz-plugin-tailscale-host](https://github.com/sagmans/buzz-plugin-tailscale-host/tree/b29720f880d4555d4bdf606cf564cc6eb6502ef8) · `b29720f880d4555d4bdf606cf564cc6eb6502ef8` |
| `host` | [block/buzz-app PR #5451](https://github.com/block/buzz-app/tree/10b512f9e8c06d59f6dafa14fd132967160dbd63) · `10b512f9e8c06d59f6dafa14fd132967160dbd63` |

Before installing dependencies, verify each checkout with `git rev-parse HEAD`
and check that `git status --porcelain` is empty. In `app` and `host` separately, run
`npx --yes --ignore-scripts pnpm@12.29.0 install --ignore-scripts --frozen-lockfile --network-concurrency=4`.
The provider needs no install. Copy only
[hosted-trial.test.ts](../scripts/hosted-trial.test.ts) from this repository
into the parent directory beside the three checkouts.

**Disable external networking now.** Use a private writable test home and
run the following with Bash from that parent directory. The two new files
go only into the disposable Desktop checkout. Discard the entire environment
afterwards.

```bash
(
set -eu -o pipefail
umask 077
test "$(id -u)" != 0
export BUZZ_TEST_WORKERS=1 RAYON_NUM_THREADS=2 GOMAXPROCS=2
export NODE_OPTIONS=--max-old-space-size=1500
test "$(git -C app rev-parse HEAD)" = f5188de0b85e9fe0e57009a77a1c135d632b8738
test "$(git -C provider rev-parse HEAD)" = b29720f880d4555d4bdf606cf564cc6eb6502ef8
test "$(git -C host rev-parse HEAD)" = 10b512f9e8c06d59f6dafa14fd132967160dbd63
for repo in app provider host; do
  changes=$(git -C "$repo" status --porcelain)
  test -z "$changes"
done
echo "96aa4aeae983636fd740741c1ead76027212d9a4eb9336302d1aa3b7040a20ab  provider/plugin/plugin.js" | sha256sum -c -
(
  cd app
  dir=src/features/agents
  timeout 180s node_modules/.bin/vitest run --maxWorkers=1 --no-file-parallelism \
    "$dir/service.test.ts" "$dir/owner-attestation.test.ts" "$dir/relay-removal.test.ts" \
    src/bundled/agents/AgentCreateDialog.test.tsx src/bundled/builderlab/adapter-type/index.test.ts
  cp ../provider/plugin/plugin.js "$dir/trial-provider.js"
  cp ../hosted-trial.test.ts "$dir/"
  timeout 60s node_modules/.bin/vitest run --maxWorkers=1 --no-file-parallelism "$dir/hosted-trial.test.ts"
  git diff --exit-code
)
(
  cd host
  timeout 170s node_modules/.bin/vitest run --maxWorkers=1 --no-file-parallelism src/headless
  git diff --exit-code
)
)
```

## Before a pilot

Use a released stock client, the publisher's verified Linux artifact and
an isolated relay you control. Use a throwaway owner, a fresh agent, a
fake model with a call counter and synthetic conversations. Deny all other
egress. Record versions and redacted outcomes. Keep pairing links, proofs,
prompts and keys out of logs.

1. **Check trust and access.** Verify the relay supports config and archive.
   Reject the wrong host, owner, expired link and replay. Interrupt pairing
   before and after transfer. If [the result is uncertain](https://github.com/block/buzz-app/blob/9f5e10a84b2510460c83b2e992ff5fb02661292a/src/bundled/agents/AddRemoteAgentsDialog.tsx#L241-L254),
   inspect both ends before retrying. Require one key, one listing and one
   running instance. Confirm edits retain that key.
2. **Quit Desktop completely.** From a second client, send an owner mention.
   Verify exactly one signed, correctly threaded reply from the expected key.
   Repeat after host reboot and relay reconnect. Check an unrelated sender,
   forged proof, same-owner agent, replay, DM and allowlisted sender against
   [our policy](quickstart.md#sender-policy). Denied events must cause zero
   tool or model calls. The [draft's mention checks](https://github.com/block/buzz-app/blob/10b512f9e8c06d59f6dafa14fd132967160dbd63/src/features/agents/owner-attestation.ts#L206-L236)
   alone don't establish parity.
3. **Contain execution.** Verify agents cannot read another agent's data,
   signing key or credentials. Test with synthetic canaries. The [draft
   environment and watch settings](https://github.com/block/buzz-app/blob/10b512f9e8c06d59f6dafa14fd132967160dbd63/deploy/buzz-agent-host/chart/README.md#L22-L43)
   can share secrets between tools, send content to an outside classifier
   or wake an agent when filtering fails. Keep external classifiers and
   watches off for this trial.
4. **Stop and roll back offline.** Stop mid-turn, check the service and all
   children, then reboot while held. With execution stopped, recover the
   previous verified release and test state. Check key, policy, private
   history and hold status before starting one instance. Repeat the signed
   reply and denial checks. Require a non-destructive retirement path for
   Buzz Server.
5. **Test deletion last with a separate disposable identity.** Disconnect
   the host from the relay during removal. Check the host directly even if
   the listing vanished. Reconnect and check again after restarting.
   [Archive watching can be unavailable](https://github.com/block/buzz-app/blob/10b512f9e8c06d59f6dafa14fd132967160dbd63/src/headless/archive-watch.ts#L3-L29)
   and [local removal can require a restart](https://github.com/block/buzz-app/blob/10b512f9e8c06d59f6dafa14fd132967160dbd63/src/headless/main.ts#L113-L121).
   Never rely on reusing a retired key.

If any step is uncertain, keep the trial offline and the current fleet as-is.
