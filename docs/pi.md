# Run a dedicated agent with Pi

Pi is the default for new agents created interactively with `--account`.
Use a [separate, unprivileged Linux account](service-accounts.md) and
have the host administrator [prepare the tools](#host-prerequisites).
From your operator login, check the host and create the stopped agent.

```sh
buzz-server doctor --account buzz-assistant --harness pi
buzz-server create assistant --account buzz-assistant
```

**Pi can run shell commands and read or change files without asking.**
The service account's access to the network, files, credentials and Buzz
identity determines what those tools can reach. A separate working directory
doesn't restrict that access. [Review Pi's security guidance](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/security.md)
before starting an agent. Keep the initial owner-only sender policy.

For a [required Iron route](iron.md), follow the proxy setup instructions
while the agent is stopped. Keep provider access at the gateway. Enforce
network restrictions separately on the host.

For direct provider access, run `buzz-server inference configure assistant`.
Use [Pi's terminal commands](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/slash-commands.md)
to sign in with `/login`, select a model with `/model` and exit with `/quit`.
Setup disables sessions, tools and extensions for that invocation. The
[adapter](https://github.com/svkozak/pi-acp/tree/v0.0.36) launches Pi in RPC mode
for messaging. The worker allows Pi's native tools and extensions. The
[worker environment](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/environment-variables.md#pi-process-configuration)
sets `PI_OFFLINE=1` to skip automatic version and model catalog requests
at startup. Inference and tools can still use the network. The
[bridge can approve ACP requests](harnesses.md#create-and-operate) even
when a permission mode says `dont-ask`. Interactive login and an actual
model turn have different permissions.

[Admit the agent key if needed](quickstart.md#admit-the-key-and-start).
Then run the following and [verify a fresh reply](quickstart.md#first-reply).

```sh
buzz-server start assistant
buzz-server status assistant
```

A running worker alone can't prove provider access or a reply. After reading
the new reply in the correct thread, you can record that observation with
`buzz-server diagnostics confirm-reply assistant`. Stop the worker before
repeating provider setup. Keep the same harness when reconfiguring.

## Host prerequisites

To use Goose without installing Pi, choose
[`--harness goose`](quickstart.md#create-and-configure) when creating an agent.

The host administrator maintains the external tools. A worker upgrade
doesn't replace them. Verify the installation and all dependencies
independently. Use root-owned executables and directories with no group
or other write access. Avoid setuid and setgid. A launcher can be a
single symlink to the package's executable. Both logins need execute access.

| Host tool | Checked installation |
| --- | --- |
| [Pi 1.10.0](https://github.com/earendil-works/pi/tree/v1.10.0/packages/coding-agent) | `/usr/local/bin/pi` pointing to `@earendil-works/pi-coding-agent/dist/bundle/cli.js` |
| [pi-acp 0.0.36](https://github.com/svkozak/pi-acp/blob/v0.0.36/package.json) | `/usr/local/bin/pi-acp` pointing to `pi-acp/dist/index.js` |
| Node.js 22.19.0 or newer | `/usr/local/bin/node` takes precedence over `/usr/bin/node`. Iron has [additional requirements](iron.md). |

Pi preflight checks the two npm manifests against the actual launchers
and runs `node --version` with a clean environment. It checks the
operator's view without sudo. It doesn't start Pi, inspect private settings,
verify package provenance or establish runtime compatibility for every
Node version. Setup and worker launch recheck the executables and Node
version as the service account. Existing definitions keep their selected
harness. Displayed permissions describe the worker's grant. The exact list
of tools in a live Pi session remains unknown because native settings and
extensions can change it.

For [scripted creation](quickstart.md#configuration-file-method), set both fields in the private
configuration and omit `--harness`.

```json
{
  "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"},
  "provider": {"kind": "pi-managed"}
}
```

## Check signed replies across a real reboot

See the [recorded trial and its limits](testing.md#dedicated-pi-reboot-trial).

Use an isolated disposable Ubuntu amd64 guest with loopback as its only
network interface and an existing unprivileged fixture account. Limit the
guest's CPU and memory and run only one trial at a time. Place this
checkout at `/opt/buzz` and the assembled `worker.pyz`, the verified pinned
`buzz` and `buzz-acp` binaries and an empty `buzz-acp.toml` at `/opt/tools`.
Keep these read-only to the worker. Prepare an empty private mode-0700
directory `/var/lib/buzz-trial` owned by the fixture user. Use the system
tools above and `/usr/bin/openssl`.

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
