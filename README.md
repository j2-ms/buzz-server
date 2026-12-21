# Buzz Server

Run and manage [Buzz](https://github.com/block/buzz) agents on a Linux host
without Buzz Desktop. Bring a relay and a model supported by your harness.
New guided dedicated agents use [Pi](docs/pi.md). Same-account agents use
[Goose](https://github.com/aaif-goose/goose).

## Before you sign off

```sh
buzz-server fleet
buzz-server fleet --attention
buzz-server fleet assistant
```

See which services need attention now, which sign-ins are due through
Monday and which agents were stopped on purpose. An unreadable agent
gets its own row. [Fleet inspection](docs/fleet.md) stays local, with
no sudo, updates, login attempts or model calls. Use `buzz-server --json fleet`
for scripts. To put a sign-in on the list, use
`buzz-server inference remind assistant 2027-02-01` with your own UTC date.
The CLI uses your reminders and never reads login secrets.

To keep one agent offline, run `buzz-server hold assistant`. This verifies
the service is absent and its cgroup is empty. Keys and sign-ins
remain. `buzz-server release assistant` restores the service **stopped**.

## Work through sign-ins and worker upgrades

```sh
buzz-server maintain renew preview
buzz-server maintain preview
```

[Renew sign-ins](docs/renew.md) in a private terminal, one agent at a time.
For [worker upgrades](docs/maintenance.md), review the selected agents and
rollback files, try a running pilot and check a fresh reply before moving on.
Protected agents need separate Iron confirmation. Both previews leave services
alone. After a disconnect, find your place with `buzz-server maintain renew status`
or `buzz-server maintain status`.

## Change a rule for several agents

```sh
buzz-server charter example
buzz-server charter preview approved.json
buzz-server charter plan approved.json --pilot alice
```

[Shared charters](docs/charters.md) combine reviewed Git files with a role
and an optional private exception for each dedicated agent. See who would
restart, check one agent's signed answer and roll out the same pinned rule
one agent at a time. A merge alone has no effect. After a disconnect, use
`buzz-server charter status` to find your plan or roll back offline.

## Know when the checks go quiet

```sh
buzz-server monitor setup
buzz-server monitor preview
buzz-server monitor send
buzz-server monitor enable
buzz-server monitor status
```

Give each agent a public alias and paste private URLs at hidden prompts.
Setup shows a local preview. **Send** tries one check. **Enable** schedules
it every minute, including after logout with linger. Use a fresh Uptime
Kuma Push monitor for each host to catch missed checks. Optional HTTPS
webhooks follow individual incidents through recovery. Keep your existing
alerts running through the [cutover drill](docs/monitor.md#cutover-drill).

## Take a Pi agent to a new host

Check the new host first. On the source, capture the current settings,
review them privately, then preview what will travel before any downtime.

```sh
# Destination
buzz-server recover check assistant --account buzz-assistant

# Source
buzz-server recover capture assistant --output review
buzz-server recover preview assistant --config review/config.json
```

[Recover or move one dedicated Pi agent](docs/recover.md) with its original
Buzz key, configuration, supported sessions and workspace. You handle
encrypted transfer and host fencing. The CLI restores stopped and checks a
fresh signed thread before enabling autostart. If interrupted, run
`buzz-server recover status assistant` on the host where you left off.

**Before upgrading from v0.9.x or a source build with Remote agents,**
[revoke the plugin's SSH keys or revoke clients and disable the old service](docs/desktop.md).
Do this on every affected host before accepting an update. The new CLI
has no `desktop` commands or management listener.

## Run an agent from your operator login

Choose how to run the agent. In both cases, install and run the CLI from your
own unprivileged operator login.

- **Same account.** Uses your login and its `systemd --user` manager. You need a
  working user manager, with no second account or sudo. The agent shares your
  login's access to files and other resources.
- **Dedicated account (recommended for isolation).** Uses a system unit and a
  [pre-existing unprivileged account](docs/service-accounts.md) such as
  `buzz-assistant`. Privileged actions require explicit operator sudo.
  `doctor --account` runs without sudo.

For the installation below, use Ubuntu 24.04 or 26.04 (amd64), Bash,
`/usr/bin/python3` 3.12+ and curl.

```sh
(set -o pipefail; curl --proto '=https' -fsSL https://github.com/j2-ms/buzz-server/releases/latest/download/install-buzz-server.py | /usr/bin/python3 -I -)
```

If the installer offers missing runtime tools, press Enter to install them.
If it offers to remove group and other write bits from your `~/.local/bin`,
check the proposed change before accepting.
If your shell can't find `buzz-server`, see the [launcher and PATH instructions](docs/releases.md#find-the-launcher).
Have your [relay URL and Buzz public key](docs/quickstart.md) ready. Run the
pair for your chosen route, and continue after its preflight passes.

**Same account**

```sh
buzz-server doctor
buzz-server create assistant
```

**Dedicated account with host-installed Pi**

```sh
buzz-server doctor --account buzz-assistant --harness pi
buzz-server create assistant --account buzz-assistant
```

Install [Pi, pi-acp and Node](docs/pi.md) separately, or use
`buzz-server create assistant --account buzz-assistant --harness goose`
for bundled Goose after `buzz-server doctor --account buzz-assistant`.
Existing agents and explicit harness choices keep their runtime.

`create` asks for your Buzz public key, relay, and the agent's profile and prompt.
For [Iron Proxy](docs/iron.md), set up the protected route before first
start and skip direct sign-in. Otherwise configure the stopped agent.

```sh
buzz-server inference configure assistant
```

Follow the quickstart to
[admit the key if required](docs/quickstart.md#admit-the-key-and-start), start the
agent, then [add it to a channel and check a reply](docs/quickstart.md#first-reply).
For a custom OpenAI-compatible endpoint, see [provider setup](docs/quickstart.md#custom-openai-compatible-endpoint).

See the [account guide](docs/service-accounts.md) for isolation, retained data,
[worker upgrades and approved prompts](docs/service-accounts.md#maintain-an-existing-agent).
See the [release guide](docs/releases.md) for installer verification, automation
and recovery, and [Contributing](CONTRIBUTING.md) and [Vision](VISION.md) for
development and future scope.

## Manage agents on the host

Use your ordinary operator terminal for [charter changes, worker upgrades
and retirement](docs/service-accounts.md#change-and-verify-an-agents-charter).
Buzz Desktop and Mobile can still address agents through Buzz.

Optional [owner enrollment](docs/enrollment.md) is separate from host access.
You can import a full ownership proof from a compatible Buzz Desktop or sign
a profile-only grant offline. Review the authority each grants before signing.
See the [platform and runtime decisions](docs/qualification.md)
for current managed support.

## License and upstream tools

Buzz Server is licensed under [Apache-2.0](LICENSE). Buzz and Goose are separately released and are not bundled in Buzz Server's release assets.
