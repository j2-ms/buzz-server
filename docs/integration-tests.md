# Test harnesses, Pi reboot and Iron

[Contributor guide](../CONTRIBUTING.md) · [All checks](testing.md) · [Worker qualification](testing.md#qualify-a-dedicated-worker-release)

These are contributor trials on disposable hosts. For a real agent use the
[operator guide](quickstart.md), [Pi setup](pi.md) or [Iron setup](iron.md).

Run one trial at a time with synthetic identities and messages, loopback
networking, CPU, memory and process limits, and a timeout. Match the
[verification workflow](../.github/workflows/verify.yml) for each trial's
packages and limits. Keep provider credentials and production relays out
of these environments.

[Harness checks](#harness-checks) · [Pi reboot](#check-signed-replies-across-a-real-reboot) · [Iron](#iron-proxy)

## Harness checks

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

## Check signed replies across a real reboot

See the [recorded trial and its limits](testing.md#dedicated-pi-reboot-trial).

Use an isolated disposable Ubuntu amd64 guest with loopback as its only
network interface and an existing unprivileged fixture account. Limit the
guest's CPU and memory and run only one trial at a time. Place this
checkout at `/opt/buzz` and the assembled `worker.pyz`, the verified pinned
`buzz` and `buzz-acp` binaries and an empty `buzz-acp.toml` at `/opt/tools`.
Keep these read-only to the worker. Prepare an empty private mode-0700
directory `/var/lib/buzz-trial` owned by the fixture user. Use the system
[Pi tools](pi.md#host-prerequisites) and `/usr/bin/openssl`.

Configure both services below to run as the unprivileged fixture user
and group, with `UMask=0077`, `NoNewPrivileges=yes` and `Type=notify`.
Give each service a finite timeout and enable both for the guest's
normal boot target.

1. Order the [loopback fixture](../scripts/acceptance_pi_reboot.py)
   before the worker. Run
   `/usr/bin/python3 -IB /opt/buzz/scripts/acceptance_pi_reboot.py --disposable prepare`
   in `ExecStartPre` and the same command ending in `exercise` in
   `ExecStart`. It prepares synthetic state once and signals readiness
   when the model and relay are listening.
2. Start the dedicated worker with
   `/usr/bin/python3 -I /opt/tools/worker.pyz /var/lib/buzz-trial/state trial local`.
   Use the regular worker's control-group stop behavior and private output.
3. Check the fixture's `PASS before reboot` and `before.json`. Reboot only
   the disposable guest. Check `PASS after reboot` and `after.json`.
   Both files contain the boot ID, public agent key, tool versions, worker
   digest and verified event IDs. A repeated boot ID, different key, changed
   tools or replayed events fails the second pass. Discard the guest and
   its private fixture data after the trial.

The fixture issues a single fixed Bash tool request to Pi through a
loopback Chat Completions server. It verifies the signed owner mention,
reads back one signed reply and checks the author, channel, parent and text.
This checks the packaged worker and external tools. The fixture preloads
synthetic state, so it doesn't cover operator sudo, real login, production
relay access, state recovery or a hosted model.

## Iron Proxy

See [test conditions and results](testing.md#dedicated-pi-reboot-trial).
The [Iron trial](../scripts/acceptance_iron.py) uses the staged Pi packages,
Node and Buzz tools from the [verification workflow](../.github/workflows/verify.yml),
the pinned Iron archive and a disposable CA. Run only in a loopback-only
namespace as an unprivileged user with time and resource limits. The trial
allows Iron to reach loopback **only inside this fixture**. The synthetic
relay uses plain HTTP and WebSocket on `127.0.0.1`. The HTTPS provider uses
`localhost` and receives the credential only through Iron. The trial checks a
denied destination, plain HTTP without credential substitution, a signed Pi
reply through an HTTPS model that requires the injected disposable value,
a refused startup check when Iron stops and absence of direct Pi fallback
on proxy failure. It cannot qualify production relay TLS, a real firewall,
a vault or a hosted provider.
