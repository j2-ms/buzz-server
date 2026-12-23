# Buzz Server

Run a [Buzz](https://github.com/block/buzz) agent on a Linux host and talk
to it in a Buzz thread. Manage it from your terminal. The host needs access
to your relay and a model provider. It can run without a desktop session.

[Set up your first agent](#run-an-agent-from-your-operator-login) ·
[Manage existing agents](#manage-agents-on-the-host) ·
[Troubleshoot a missing reply](docs/quickstart.md#if-no-reply-appears) ·
[Contribute](CONTRIBUTING.md)

> [!IMPORTANT]
> **Upgrading an existing host?** If you used Remote agents,
> [revoke the old management access](docs/desktop.md) before updating or
> reinstalling. The current CLI cannot revoke those keys or stop the old
> listener. For v0.11.0, [check pending work and backups](docs/releases.md#moving-from-v0110-to-v0120)
> before accepting v0.12.0.

## Run an agent from your operator login

Use your ordinary Linux login for installation and management. The CLI
calls this the **operator**. Choose whose files and permissions the
agent's tools can use unattended.

| Run the agent as | What you need | First check after installation |
| --- | --- | --- |
| [A dedicated account](docs/service-accounts.md#dedicated-account) (recommended for isolation) | An existing unprivileged user such as `buzz-assistant`, operator sudo for service changes and [host-installed Pi tools](docs/pi.md#host-prerequisites) | `buzz-server doctor --account buzz-assistant --harness pi` |
| A dedicated account with [Goose](https://github.com/aaif-goose/goose) | The same account setup. The worker includes Goose. | `buzz-server doctor --account buzz-assistant` |
| [Your own account](docs/service-accounts.md#same-account-alternative) with Goose | A working `systemd --user` manager. No sudo needed. The agent shares your login's access. | `buzz-server doctor` |

### Install the latest stable CLI

Use Bash on Ubuntu 24.04 or 26.04 amd64 with curl and `/usr/bin/python3`
3.12+. This runs the [published installer](https://github.com/j2-ms/buzz-server/releases/latest)
as you. Only continue if you trust the release publisher.
[Review what gets downloaded](docs/releases.md#verify-the-download) first.

```bash
(
  set -eu
  umask 077
  stage=$(mktemp -d) || exit 1
  trap 'rm -f -- "$stage/install-buzz-server.py"; rmdir -- "$stage"' EXIT
  curl -q --proto '=https' --proto-redir '=https' -fsSL --max-time 90 \
    https://github.com/j2-ms/buzz-server/releases/latest/download/install-buzz-server.py \
    -o "$stage/install-buzz-server.py" &&
    /usr/bin/python3 -I "$stage/install-buzz-server.py"
)
```

Accept the missing runtime tools when prompted. Review any proposed
permission change to `~/.local/bin` before accepting it. Open a new login
shell if needed, then check [the launcher](docs/releases.md#find-the-launcher)
with `buzz-server --version`. The installer follows **Latest**. Commands
in this checkout can be newer than your installed CLI.

### Get your first reply

Run the **one check** in your row above. When it passes, have your relay
URL and Buzz **public** key ready. Keep your private key on your Buzz device.

1. [Create a stopped agent](docs/quickstart.md#create-and-configure) and choose its name and prompt.
2. Set up [Pi](docs/quickstart.md#configure-pi), [Goose](docs/quickstart.md#configure-goose) or [Iron Proxy](docs/iron.md). If Iron is required, skip direct sign-in.
3. [Admit the agent's key and start it](docs/quickstart.md#admit-the-key-and-start). [Mention it in a test channel](docs/quickstart.md#first-reply) and look for a new answer from that key in the same thread.

## Manage agents on the host

Start here before signing off. This check stays local and needs no sudo.

```sh
buzz-server fleet --attention
```

Check **Coverage incomplete** before relying on the counts. Use
`buzz-server fleet assistant` to inspect one agent or
[`buzz-server --json fleet`](docs/fleet.md#read-the-report-from-a-script)
for scripts. Replace `assistant` with your agent's ID.

| I want to… | Where to start |
| --- | --- |
| Understand an alert or a silent agent | [Read the fleet report](docs/fleet.md#decide-what-needs-attention) · [Diagnose startup](docs/service-accounts.md#diagnose-a-silent-agent) · [Trace a missing reply](docs/quickstart.md#if-no-reply-appears) |
| Take an agent offline | [Stop or hold it](docs/fleet.md#block-restarts-for-one-agent). Releasing a hold restores the service **stopped**. |
| Catch failures after logout | [Preview monitoring](docs/monitor.md) and [test the handover](docs/monitor.md#cutover-drill) before retiring old alerts. |
| Renew access | [Set a reminder](docs/fleet.md#plan-sign-ins-through-monday) · [Work through sign-ins privately](docs/renew.md) |
| Update the host | [Update the CLI](docs/releases.md#update-the-cli) · [Upgrade one worker or record its version](docs/service-accounts.md#maintain-an-existing-agent) · [Preview a batch and test a pilot](docs/maintenance.md) |
| Change how an agent behaves | [Approve one prompt](docs/service-accounts.md#change-and-verify-an-agents-charter) · [Roll out a shared charter](docs/charters.md) |
| Resume after a disconnect | [Sign-ins](docs/renew.md#after-a-disconnect) · [Worker upgrades](docs/maintenance.md#reconnect-or-undo) · [Charters](docs/charters.md#interrupt-resume-or-undo) · [Pi recovery](docs/recover.md#if-interrupted) |
| Keep a standalone `buzz-acp` identity on a new host | [Adopt it on Pi](docs/adopt.md) · [Return to the original worker](docs/adopt.md#return-to-the-original) |
| Back up or move an identity | [Dedicated Pi](docs/recover.md) · [Dedicated Goose](docs/recovery.md) · [Offline legacy Desktop Goose](docs/move.md) |
| Show an owner in Buzz | [Compare a profile-only grant with full ownership](docs/enrollment.md#before-signing) before signing. |
| Run with Desktop closed | [Check what works today and whether you can replace `buzz-acp`](docs/hosted-agents.md). |

For additional setups, see [custom endpoints](docs/quickstart.md#custom-openai-compatible-endpoint),
[other harnesses](docs/harnesses.md) and [platform support](docs/qualification.md).
Ask setup questions in [Discussions](https://github.com/j2-ms/buzz-server/discussions).

## Contribute to Buzz Server

[Start with the contributor guide](CONTRIBUTING.md) for the code map,
safe test commands, bug reports and private security reporting.
[Vision](VISION.md) describes the scope of the project.

## License and upstream tools

Buzz Server is licensed under [Apache-2.0](LICENSE). Buzz and Goose ship
separately. The [installer](docs/releases.md#optional-private-prerequisites)
can extract the two headless Buzz tools without installing Buzz Desktop.
See [why we still use this archive](docs/qualification.md#can-we-get-buzz-acp-without-desktop).
