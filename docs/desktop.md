# Manage dedicated agents from Buzz Desktop

Open **Remote agents**, choose a host and manage its agents. Pair each
Desktop once per host. You can manage `assistant` on two machines without
sharing their identities, drafts or permissions. Closing Desktop leaves the
agents running. The standalone CLI works without Tailscale.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/remote-agents-dark.png">
  <img src="images/remote-agents.png" width="650" alt="Remote agents preview with studio verified, workhorse unreachable and orion awaiting approval">
</picture>

*Preview rendered from the plugin with synthetic data and theme colors.*

## Before upgrading from 0.9

**Breaking change in v0.10.0.** The plugin and CLI have retired restricted
SSH management. You can keep using ordinary SSH and Tailscale SSH to
administer the host. No SSH settings are changed automatically.

1. In the old plugin, open **Local key and removal**. Record the Desktop
   key filename and public key, or identify the dedicated key you supplied
   manually. Keep an independent operator login open.
2. On each host, match the full public key and forced command in the
   operator's `~/.ssh/authorized_keys`. Remove **only** the matching
   `restrict,command="…buzz-server --json desktop --grant …"` line.
   Check for outstanding sessions. Confirm the old plugin's connection
   test now fails and your normal login still works. Forgetting settings,
   disabling the plugin or installing a new CLI does not revoke an old key.
3. Forget that connection in the old plugin and retire only its dedicated
   key files and config entry if no longer used. Upgrade the [CLI](releases.md)
   and plugin together. Saved SSH settings and private keys are never imported.

## Set up two hosts

**Prepare each server.** Use the installed v0.10 release launcher under your
unprivileged operator login. The source-only installer has no stable release
binding. Have a working systemd user manager, including linger for unattended
operation after logout or reboot. Prepare one [dedicated Linux account](service-accounts.md)
per agent. Same-account agents remain CLI-only.

Join both hosts and the Desktop to your existing tailnet. The host needs
kernel networking on `tailscale0`, a Tailscale IPv4 address and
`/usr/bin/tailscale`. Check `tailscale status` on both ends. Limit tailnet
access to **TCP 47638** on each host to the intended management devices.
Check the host firewall too. No public port, port forwarding, Serve, Funnel,
admin token or changes to Tailscale SSH are needed. Use one operator listener
per host.

**On each host**, run the following as the operator. Substitute your own
dedicated account for `buzz-assistant`.

```sh
buzz-server doctor --account buzz-assistant
buzz-server desktop enable
buzz-server desktop status
```

Enable installs and starts only the operator's `buzz-remote-agents.service`.
Peers allowed by tailnet policy can request access. No Desktop has permission
until you approve it. Note the host name and Tailscale ID printed by status.

**Install the plugin.** Use the [matching source revision](https://github.com/j2-ms/buzz-server)
or extract its **Code → Download ZIP** archive. In Buzz Desktop open
**Settings → Plugins → Manage plugins → Add a plugin → Browse**. Select
the [desktop folder](../desktop) containing both files and keep it in place.
Use **Update** for a previous install and approve the changed process
permission. Reload alone cannot change permissions. The Desktop needs
`tailscale` on its executable path. Use a trusted login and trusted plugins.

**Pair from Desktop.**

1. Open **Remote agents → Add host**. On first use the form is already open.
   Pick a host marked with `tag:buzz-server` or enter its short name, full
   MagicDNS name or Tailscale IPv4 address and choose **Find host**. Only
   visible peers qualify. Check the displayed identity. Discovery reads
   local status without connecting to every peer. Tags are optional hints.
   [Tagging changes a device's identity](https://tailscale.com/docs/features/tags)
   and can affect its access. Prefer the name field if your policy doesn't
   already use server tags.
2. Choose **Request access**. Copy the displayed `buzz-server desktop approve CODE`
   command into a trusted operator terminal on that host within five minutes.
   Match the host, requesting Tailscale device, Desktop ID and single-use code.
   Stop if any detail differs. Never approve an unsolicited request.
3. Select existing agents by number. For a new one enter a pair such as
   `assistant=buzz-assistant`. Separate multiple choices with spaces.
   Review the final list before confirming. A grant permits **full lifecycle
   access**, including deletion, changing the principal, relay and prompt,
   and running the harness with the account's access. Only approve trusted
   operators. For unattended use after verifying the request, specify the
   pairs explicitly with repeated `--grant ID=ACCOUNT` and `--yes`.
4. Only after the terminal confirms **Approved**, choose **Check approval**.
   A successful probe establishes access. Desktop separately loads authorized
   inventory. Zero agents can mean the operator granted an unused ID.
   For cancellation choose **Cancel request**. An unreachable host may keep
   the request until expiry. If approval raced cancellation, check status
   and revoke that client. After expiry request a fresh code.
5. Repeat for the other host. For a second Desktop repeat pairing independently,
   even under the same tailnet user. On reopening, verified connections
   reconnect automatically. **Finish pairing** resumes an incomplete setup.

## Switch hosts and recover

Choose a card to switch hosts. The last successful inventory time and count
belong to that host. Switching closes its editor. A delayed result cannot
apply to the other host. **Refresh** rechecks access and inventory. Stale
counts are labeled and editing is unavailable until the host responds.
**Access details** shows the verified permissions and the revocation command.

| What you see | Next step |
| --- | --- |
| Cannot start Tailscale or disconnected | Check the CLI path and plugin permission. Connect the Desktop to Tailscale and reopen the page. |
| No matching host | Check `tailscale status` for peer visibility, spelling and policy. Use a full name for duplicates. |
| Policy denied or unreachable | Check TCP 47638, the host's `buzz-server desktop status` and `systemctl --user status buzz-remote-agents.service`. A timeout alone cannot distinguish a dropped packet from policy blocking. Keep using the healthy host. |
| Host changed or unverified | Stop. Compare status with the operator. A rename with the same stable node ID can refresh. For a different node or a lost approval, revoke the old client where possible, forget locally and pair again. |
| Host busy | Another operation may be running. Wait briefly and retry. If pairing stays busy, check pending requests and unused approvals with `buzz-server desktop clients`. |
| Access denied | Check the Desktop ID and grants. Revoke and pair again for a different device, changed account binding or new permissions. |
| Update or restart required | Match the plugin and CLI versions. Run `buzz-server desktop restart` after a CLI update. |
| Privilege or lifecycle failure | Use the local CLI to inspect the result. Finish the operation in the operator terminal, then refresh. |

The service retries after a failure and rebinds when Tailscale returns.
To recover manually use `buzz-server desktop restart`. Management outages
leave separate agent services alone. If a change loses its reply, check
`buzz-server list` and `buzz-server status ID` before retrying. Complete an
interrupted create or delete locally with the original inputs. A stale
revision requires a fresh review. Never assume a timeout rolled back a change.

**Privileges.** Pairing, probing and listing need no sudo. The existing
dedicated-account boundary still applies to changes and target reads.
A user service cannot use an interactive terminal's sudo timestamp. When
the fixed tools lack existing noninteractive authorization, perform the
action from your normal operator terminal. Never forward a password or
weaken sudo policy for the plugin. Provider sign-in stays in that terminal.

## Revoke or remove access

- Run `buzz-server desktop clients` and match the Desktop ID. Run
  `buzz-server desktop revoke CLIENT` on that host. Revocation works offline,
  waits for operations already inside the lifecycle lock and denies the next
  request. Other clients, agent identities, private state and logins remain.
- **Forget host** removes this computer's local credential and settings
  only. Revoke on the host too, especially before replacing or sharing a device.
- `buzz-server desktop disable` stops and removes only the managed user unit.
  Do this before uninstalling. It retains approvals for re-enabling. For a clean
  removal revoke every client as well. No Tailscale configuration is created.

## Manage the same agent from two clients

- Choose **Refresh** on the host card to read the current host inventory. Open an
  agent’s row for its controls and **Agent details** for the public key.
  The service state does not prove the agent can reply. After refresh,
  **Access details** lists the
  permissions from the connection test. Test again if the operator changed them.
- If you have an unused grant, open **Create an agent** below the list.
  Choose the ID and account, enter the profile and prompt and supply
  the principal's public key and relay. Creation leaves it stopped.
  [Owner signing](enrollment.md) is optional. On a supported host,
  **Full ownership** is the default choice. Desktop signs only after you
  review both keys and confirm. This grants permanent authority to direct
  your Buzz coding agents, including on other machines. For a signed
  profile with an optional cutoff, choose **Profile-only** and use the
  [offline signer](enrollment.md#profile-only-ownership).
- To switch scope, stop the existing agent and return to **Owner signing**.
  Install the replacement and start the same agent to publish its profile.
  Refresh to check the local scope and lifetime. Upgrade older dedicated
  workers under **Provider and worker** before using full ownership.
  **Clear owner grant** removes the local grant while stopped. Neither
  switching nor clearing can revoke a previously signed grant.
- In a trusted interactive operator terminal run
  `buzz-server inference configure assistant` and complete provider setup.
  Follow [relay admission and first reply](quickstart.md#first-reply).
  Start from Desktop. Close the first Desktop and mention the agent in a
  joined channel on Mobile. Confirm a new threaded reply by this public key.
  Mobile needs no management connection.
- Pair a second Desktop with the same grant. Refresh on the second Desktop. Compare the public identity and revision with
  `buzz-server show assistant`. Use **Edit profile** to read and change
  the display name, description or avatar without supplying a prompt.
  Compare with `buzz-server profile show assistant` at the operator terminal.
  The CLI equivalent is `buzz-server profile set assistant --file PROFILE.json`.
  Use an operator-private JSON file containing only `name`, `about` and
  `avatar`. If a profile edit is interrupted, retry with the same values in
  the operator terminal or use **Configure** to replace the whole configuration.
  Check the result and start the worker explicitly if needed.
  These operations use dedicated-account authorization. The public fields
  represent the configured profile. The worker publishes it on startup.
  **Configure** replaces the complete profile,
  principal, relay and configured prompt. The form starts empty because
  private prompts are never sent back. Keep the previous policy or explicitly
  select another. An approved operator prompt snapshot still takes precedence.
  A running worker restarts. Verify the profile in Buzz and send a fresh
  mention. Concurrent edits from stale revisions are refused.
- Under **Provider and worker**, upgrade the worker before managing
  **Prompt revisions**. Approve a new snapshot to override the configured
  prompt. Restore the previous snapshot or choose **Use configured prompt**
  to stop overriding it. Neither source is sent back to Desktop. An edit
  from another client invalidates the selection. Refresh and review the
  current state before trying again. Keep a trusted copy of the prompt
  outside Desktop, especially for recovery after a lost connection.
- Stop and confirm the inactive service from the CLI. Verify no new replies.
  Restart from the CLI, refresh from Desktop and check a new reply. To
  retire the fixture choose **Remove assistant**, verify the ID and server,
  then choose **Confirm**. The system unit
  must be stopped and removed. The ID, account and private state remain
  reserved. Confirm absence in `buzz-server list` and no further replies.

## How the connection works

Buzz's [plugin API](https://github.com/block/buzz-app/blob/v1.0.21/docs/plugin-authoring-guide.md)
requires fixed origins for HTTPS and credential slots. The plugin declares
only the [process API](https://github.com/block/buzz-app/blob/v1.0.21/src/features/host/service.ts)
for `tailscale`. It reads `status --json`, resolves the chosen stable node ID
before every connection and uses [tailscale nc](https://tailscale.com/docs/reference/tailscale-cli#nc)
with the validated tailnet IPv4 and fixed port. The dynamic host never
becomes a shell command. The plugin keeps stdin open until the reply arrives.
A host must be visible in local status even for manual lookup.

The operator service binds both the IPv4 address and the Linux device. It
checks the actual socket source using `tailscale whois --json IP:PORT`,
including its assigned address and stable node ID. Localhost, a routed
subnet, a username, a tag and client-supplied identity headers cannot
authorize access. Tagged devices use the same per-installation approval.
Tailscale supplies transport encryption and device authentication. The
trusted operator terminal verifies the first pairing. Each installation
generates a separate random 256-bit key for each host and sends it once
over this connection. The code selects a pending record and cannot authenticate
management requests. Each new connection uses a fresh challenge and HMAC-SHA256
proofs for host, request and reply. Grants are checked again under the same
lock as the operation. Only the bounded v1 Desktop operations are accepted.

The private operator state file `desktop-clients.json` contains keys. Protect
it like a credential and exclude it from agent moves. The WebView uses
IndexedDB for non-extractable Web Crypto keys and host pins. This prevents
ordinary key export through Web Crypto. It cannot protect against a compromised
login, other code in the same app or copied profiles. Use separate OS logins
and profiles on shared machines. A lost profile needs new approval.
Inventory and private drafts are never saved by the plugin.

## Verification limits

[Automated checks](testing.md#desktop-management-and-owner-enrollment)
exercise the UI, protocol, lifecycle and loopback services with synthetic
identities. They do not establish installed Windows Desktop or actual
Tailscale compatibility. The [two-client test](../scripts/acceptance_owner.py)
uses the pinned Desktop test environment and synthetic authority. It checks
the signed reply after closing the first page and sends the events directly
to the Mobile widget test. No production provider or relay is involved.

### Installed Windows acceptance checklist

Use two disposable Ubuntu hosts and two separate Windows Desktop profiles.
Keep administrative Tailscale SSH enabled throughout. Record OS, Desktop,
Tailscale and CLI versions, revision and redacted results separately from CI.

1. On both hosts enable the service with pre-existing fixture accounts.
   Install the **same unmodified plugin** in both profiles. Discover one
   tagged host and find the other manually. Test cancellation and expiry,
   then pair, probe, list and compare each grant and empty inventory with the CLI.
   Restart Desktop and repeat without entering names or recreating credentials.
2. Before attempting writes, confirm an unpaired peer and a local service
   account cannot list. Revoke one Desktop and verify only that client loses
   access. Pair again. Verify a rename and refusal of a same-name replacement.
3. Use an `assistant` with a different public identity on each host.
   Check an authorized edit and a denied change. Delay a request and switch
   hosts mid-edit and during a removal confirmation. Check both CLIs for
   unintended changes. Test operator-terminal recovery without changing sudo.
4. Close Desktop, interrupt management networking and restart the test host.
   Verify service recovery, identity and retained private state. Verify local
   CLI use during the outage. Revoke, disable, check the management port is
   closed and check the administrative login still works.
