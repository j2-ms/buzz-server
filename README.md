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
> listener. [Check pending work and backups](docs/releases.md#before-upgrading)
> before upgrading.

## Run an agent from your operator login

Use your usual Linux login, the **operator**, for the whole setup.
The recommended route runs [Pi](docs/pi.md) as a separate Linux user.
Pi can run commands and change that user's files without asking.

### Install the latest stable CLI

On Ubuntu 24.04 or 26.04 amd64, use Bash with curl and
`/usr/bin/python3` 3.12 or later. This downloads the
[published installer](https://github.com/j2-ms/buzz-server/releases/latest)
to a private temporary file and runs it as you after the download finishes.
Only continue if you trust the publisher.
[Review the download](docs/releases.md#verify-the-download).

```bash
installer=$(mktemp) &&
  curl -q -fsSL --proto '=https' --proto-redir '=https' --max-time 90 \
    https://github.com/j2-ms/buzz-server/releases/latest/download/install-buzz-server.py \
    -o "$installer" &&
  /usr/bin/python3 -I "$installer" &&
  rm -- "$installer"
```

Accept the private worker tools to reuse them across agents. If asked
about changing access to `~/.local/bin`, review the proposed change first.
[Can't find the command?](docs/releases.md#find-the-launcher)

### Get your first reply

```sh
buzz-server setup
```

**Check your release.** If `buzz-server --help` doesn't list `setup`, use
[the v0.14.0 instructions](https://github.com/j2-ms/buzz-server/blob/v0.14.0/docs/quickstart.md).
The published installer follows **Latest**. This checkout can be ahead of it.

Have an existing [dedicated Linux account](docs/service-accounts.md#dedicated-account)
for the agent, ordinary operator sudo, your community's relay address and
your **public** Buzz key. Use a separate API key for each agent at a
[compatible model endpoint](docs/pi-provider.md). Keep your Buzz private
key on your device. If your site requires [Iron Proxy](docs/iron.md),
follow that guide instead of connecting directly.

Setup checks the host, offers missing tools and lets you approve your
instructions. It leaves the agent stopped while you test the model and
arrange community admission. You decide when to start. Then switch to
Buzz for [a fresh reply in a test thread](docs/first-reply.md).

**Lost your SSH connection?** Sign back in as the same operator and run
`buzz-server`. It'll show where to pick up. If your ID is `scout`,
`buzz-server setup scout` goes straight there and keeps the same key.

Want a different route? The [setup guide](docs/quickstart.md) also covers
[Goose](https://github.com/aaif-goose/goose), using your own account
without sudo, native sign-in and configuration files.

## Manage agents on the host

Run `buzz-server` when you come back. For a quick check before signing off,
ask only for agents that need attention. Both checks stay local and need
no sudo.

```sh
buzz-server fleet --attention
```

Check **Coverage incomplete** before relying on the counts. Use
`buzz-server fleet assistant` to inspect one agent or
[`buzz-server --json fleet`](docs/fleet.md#read-the-report-from-a-script)
for scripts. Replace `assistant` with your agent's ID.

| I want to… | Where to start |
| --- | --- |
| Find the active instructions | `buzz-server status assistant` identifies the configured prompt or approved snapshot. Add `--verbose` for worker details. |
| Check a new reply after logout | `buzz-server check assistant` walks through a new test thread. |
| Add a second agent | `buzz-server setup` reuses verified tools. Choose a new ID, account and API key. |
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
