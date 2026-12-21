# Before upgrading a host that used Remote agents

Buzz Server has retired the Desktop management plugin. Run the CLI in your
ordinary operator login on each host. You can still use administrative SSH,
Tailscale SSH and Buzz Desktop itself. No management port or new sudo policy
is required.

**Do this before replacing the CLI, accepting an update offer or removing
the plugin.** Keep an independent administrative session open. Record the
agent IDs, public keys and service states with `buzz-server --json list` and
`buzz-server --json status ID`. Keep your private backup. Run both checklists
if the host used both transports. If already upgraded, see [recovery](#already-upgraded).

Forgetting a connection on a client does **not** revoke access on a host.
Management access and [signed owner grants](enrollment.md) are independent.
Keep the grants, agent accounts, state directories and agent units intact.

## v0.9.x restricted SSH keys

1. For every client and host, use **Local key and removal** in the old plugin
   to identify the dedicated key filename and public key. For a manual setup,
   identify the dedicated public key from your SSH configuration. Confirm a
   separate administrative login works without that key.
2. Back up the operator's `~/.ssh/authorized_keys` privately. Match the full
   key type and public key bytes **and** the restricted forced command
   `restrict,command="…/buzz-server --json desktop --grant …"`. A comment,
   filename or account name alone is insufficient. Remove only matching plugin
   lines, preserving permissions, all other keys and administrative SSH settings.
   If the match is ambiguous or the key is shared, stop and consult the host
   administrator.
3. Check for existing plugin sessions and close them. Test that the old
   connection is denied and a fresh independent administrative login succeeds
   before closing your original session. Forget the connection locally.
   Retire only the dedicated client key pair and alias if no longer used.

## Source builds with the Tailscale service

Use the **old installed launcher** as the original operator with the original
state and unit directories. Close the plugin on every device and stop new
requests. List clients and repeat the revoke command for **each** approved
or pending client ID. These commands work even if Tailscale is offline.

1. Run `buzz-server desktop clients` and review the IDs privately.
2. Run `buzz-server desktop revoke CLIENT` once per listed ID, replacing
   `CLIENT` each time. Repeat the list command and confirm the list is empty.
3. Run `buzz-server desktop disable`. Check `buzz-server desktop clients` again
   and confirm no entries remain.

Revoke any requests that raced shutdown and
check again. Disable stops and removes only `buzz-remote-agents.service`
from the operator's user manager. Disable alone retains approvals.
Do not disable Tailscale, SSH, linger or any agent service.

## Already upgraded

For SSH follow the same server-side procedure, using the dedicated public
key file or a trusted backup if local settings are gone. A missing CLI command
does not revoke a key.

For a source build, an old process may still be listening or the user
manager may keep restarting it. Plain-text `doctor` and `status` warn if
the unit file remains in the configured unit directory. Inspect
`systemctl --user cat buzz-remote-agents.service` as the operator. Verify
the original launcher, directories and `desktop serve` command. If the
unit is unfamiliar or overridden, stop and ask the administrator to identify
it. For the verified old unit run

```sh
systemctl --user disable --now buzz-remote-agents.service
```

Use the retained, verified old archive at
`PREFIX/payloads/VERSION-DIGEST/app.pyz` with `/usr/bin/python3 -I` in
place of `buzz-server` for the clients, revoke and disable steps above.
Use its absolute path in the original prefix, check its digest against the
trusted build, and pass the original `--state-dir` and `--unit-dir` before
`desktop`. Do not reactivate the old CLI or start its listener.

If the archive is unavailable, first confirm the unit is stopped, disabled,
has no remaining processes and no operation is in progress. With the host
administrator, remove only the verified old unit file from the original
user unit directory and run `systemctl --user daemon-reload`. Retire only
`desktop-clients.json` from the original operator state directory (normally
`~/.local/share/buzz-server`). This credential file holds all approvals and
pending requests. Never print it or restore it from a backup. Leave agent
and installation files alone.

## Verify and finish

For a former listener, check these commands before upgrade, after upgrade
and after the next reboot with the operator's user manager running.

```sh
systemctl --user show buzz-remote-agents.service -p LoadState -p ActiveState -p MainPID
systemctl --user is-enabled buzz-remote-agents.service
ss -ltn 'sport = :47638'
```

Expect a missing unit, no active process, no enablement and no listener on
the old tailnet address. A missing unit may produce a nonzero exit. An
unreachable manager is inconclusive. Investigate unexpected results before
proceeding.

On each client forget local hosts, then remove **Buzz Server**
(`j2ms.buzz-server`) in **Settings → Plugins → Manage plugins**. After
[updating the CLI](releases.md), compare inventory, keys, owner scope and
service states with the earlier records. Verify a new administrative login
and a reply from the same agent. Use the [dedicated account guide](service-accounts.md#maintain-an-existing-agent)
for future changes.
