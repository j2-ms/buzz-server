<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/j2-ms/brand/main/marks/buzz-server-lockup-on-dark.svg">
  <img alt="" src="https://raw.githubusercontent.com/j2-ms/brand/main/marks/buzz-server-lockup.svg" height="56">
</picture>

# Buzz Server

> [!WARNING]
> Buzz Server is in v0. Expect breaking changes until v1.
> [Check what to do before upgrading](docs/releases.md#before-upgrading).

Buzz Server runs a [Buzz](https://github.com/block/buzz) agent on Linux
so it can reply in a thread even after you close your terminal.

[Install the CLI](#install-the-cli) · [Set up an agent](#run-an-agent-from-your-operator-login) ·
[Resume setup](docs/setup.md#come-back-tomorrow) · [Manage agents](#manage-agents-on-the-host)

## Install the CLI

Install the latest stable CLI from j2-ms as your usual user on Ubuntu
24.04 or 26.04 (amd64). You need Bash, curl and Python 3.12+. You can
install without sudo or a GitHub login.

**Before installing**, wait until [Latest](https://github.com/j2-ms/buzz-server/releases/latest)
shows the first signed release, **v0.19.1**, or later. The installer
refuses unsigned v0.18.0. We tagged v0.19.0 but never published it.

**[Upgrading from v0.18.0 or earlier?](docs/releases.md#move-to-signed-releases)**
Keep using your existing CLI to finish pending work. Decline update offers
and avoid `buzz-server update` on those versions. They cannot verify publisher
signatures. Once the signed release is available, use the
[current README command](https://github.com/j2-ms/buzz-server#install-the-cli)
with your original login and paths. Leave the existing installation in place.

This command trusts the copy of the README you are reading. It checks the
downloaded installer against the SHA-256 below **before it runs**.
A temporary copy of Cosign (141 MiB) checks that the
published installer and CLI came from the Buzz Server release workflow
for the same tag and commit. You still trust the publisher to review the
code and choose what to release.
[See what is checked](docs/releases.md#verify-the-download).

For a fresh default install, **copy the whole block once** and paste it
into Bash. For [upgrades](docs/releases.md#move-to-signed-releases) or
[custom paths](docs/releases.md#custom-paths-and-automation), add your
arguments after the closing quote on the last line before pasting.

```bash
/usr/bin/python3 -Ic '
import hashlib, json, subprocess, sys
url = "https://raw.githubusercontent.com/j2-ms/buzz-server/main/buzz_server/bootstrap.py"
pin = "e858786aa03688021b9648b1ac6e25639d74f70077e9afb9418bd48a050e2fde"
try:
    r = subprocess.run(["/usr/bin/curl", "-qfsSm90", "--proto", "=https", "--max-filesize", "262144", url],
                       env={}, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
except OSError:
    r = None
if not r or r.returncode or hashlib.sha256(r.stdout).hexdigest() != pin:
    msg = "Cannot verify the installer. "
    if r and not r.returncode:
        msg += ("GitHub may have an older copy. Wait five minutes, then retry from the current Buzz Server README. "
                "If verification still fails, stop and contact the maintainer.")
    else:
        msg += "Check curl and GitHub access, then use the current Buzz Server README."
    error = dict(code="release_refused", message=msg)
    sys.exit(json.dumps(dict(schema_version=1, operation="install", ok=False, error=error)) if "--json" in sys.argv else msg)
exec(r.stdout)'
```

At **Install missing tools?**, press **Enter** to get the tools your agent
needs. If asked about changing access to a folder, [check who uses it first](docs/releases.md#custom-paths-and-automation).

Check the launcher below for a default install. For a custom prefix,
use [its own launcher](docs/releases.md#find-the-launcher). Expect
`0.19.1` or later.

```sh
~/.local/bin/buzz-server --version
```

**Installation interrupted or verification failed?**
[Check what happened before retrying](docs/releases.md#verify-the-download).

## Run an agent from your operator login

```sh
buzz-server setup
```

**Command not found?** For a default install, try `~/.local/bin/buzz-server setup`.
For custom paths, [find your launcher](docs/releases.md#find-the-launcher).
If your installer suggests `buzz-server doctor` and `setup` is missing
from `buzz-server --help`, [use the manual setup guide](docs/releases.md#first-install).

[Follow the guide](docs/setup.md) from your first prompt to your first
reply. Your usual login is the **operator**. The guide runs [Pi](docs/pi.md)
under a separate Linux account, such as `buzz-scout`. Pi can run commands
and change that account's files without asking.

Have these ready when you start.

- An [existing Linux account for the agent](docs/service-accounts.md#dedicated-account)
  and permission to use `sudo` from your operator login.
- Your community's relay address and your **public** Buzz key. Keep your
  private key on your device.

Choose an ID like `scout` and give your agent a job. Once you approve
creation, choose how the agent should access its model.

- **Direct connection** (default) uses the [model address, model ID and API key](docs/pi-provider.md)
  you supply. You approve the model test and decide when to start.
- **[Iron Proxy](docs/iron.md)** keeps the provider key on a separate host
  where the proxy administrator can restrict access. Setup leaves the agent
  stopped and guides you through the remaining steps.
- **Decide later** keeps the agent stopped. Run `buzz-server setup scout`
  when you're ready to choose.

Once the agent is running, head to Buzz for
[a first reply in a test thread](docs/first-reply.md).

**Lost your connection?** Sign back in as the same operator and run
`buzz-server`. It shows where to pick up. Use `buzz-server setup scout`
to resume an approved setup with the same key.

[Other setup options](docs/quickstart.md#choose-an-account) include
[Goose](https://github.com/aaif-goose/goose), using your own account
without sudo, native sign-in and configuration files.
If you already have approved Pi instructions, [prepare and verify the
files offline](docs/inputs.md) before creating an identity or moving a key.

<p align="center">
  <img src="https://raw.githubusercontent.com/j2-ms/brand/main/covers/buzz-server.jpg" width="576" alt="Buzz Server by j2.ms. Close your laptop. Your agent can still reply. At midnight a ginger cat sleeps on the running server beside a closed laptop.">
</p>

## Manage agents on the host

Run `buzz-server` when you come back. Use your agent's ID in place of
`scout`. Add `--verbose` when you want more detail.

| I want to… | Run |
| --- | --- |
| Find the right agent | `buzz-server list` |
| See whether Scout is running and which instructions are active | `buzz-server status scout` |
| [Review or change who can wake Scout](docs/quickstart.md#sender-policy) | `buzz-server senders scout` |
| [Check a reply after signing out](docs/first-reply.md#return-to-the-terminal) | `buzz-server check scout` |
| Stop Scout, including after a reboot | `buzz-server stop scout` |
| Start Scout again | `buzz-server start scout` |
| Wait for work to finish, then restart Scout and enable automatic starts | `buzz-server restart scout` |
| See who needs attention | `buzz-server fleet --attention` |
| Add another agent with its own account and model access | `buzz-server setup` |

**Still waiting for a reply?** [Check the thread](docs/first-reply.md#if-the-thread-stays-quiet)
or [diagnose startup](docs/service-accounts.md#diagnose-a-silent-agent).
You can also ask in [Discussions](https://github.com/j2-ms/buzz-server/discussions).

<details>
<summary>More ways to manage agents, access and backups</summary>

Use `buzz-server fleet scout` to inspect one agent or
[`buzz-server --json fleet`](docs/fleet.md#read-the-report-from-a-script)
for scripts. If you see **Coverage incomplete**, [check the gaps](docs/fleet.md#decide-what-needs-attention)
before relying on the counts.

| I want to… | Where to start |
| --- | --- |
| Take an agent offline | [Stop or hold it](docs/fleet.md#block-restarts-for-one-agent). Releasing a hold restores the service **stopped**. |
| Restrict who can start a turn | [Choose the owner and selected keys](docs/quickstart.md#sender-policy) |
| Cap memory, swap, CPU or tasks | [Set limits for a dedicated worker and its children](docs/limits.md) |
| Catch failures after logout | [Preview monitoring](docs/monitor.md) and [test the handover](docs/monitor.md#cutover-drill) before retiring old alerts. |
| Renew access | [Set a reminder](docs/fleet.md#plan-sign-ins-through-monday) · [Work through sign-ins privately](docs/renew.md) |
| Update the host | [Update the CLI](docs/releases.md#update-the-cli) · [Upgrade one worker or record its version](docs/service-accounts.md#maintain-an-existing-agent) · [Preview a batch and test a pilot](docs/maintenance.md) |
| Change how an agent behaves | [Approve one prompt](docs/service-accounts.md#change-and-verify-an-agents-charter) · [Roll out a shared charter](docs/charters.md) |
| Resume after a disconnect | [Sign-ins](docs/renew.md#after-a-disconnect) · [Worker upgrades](docs/maintenance.md#reconnect-or-undo) · [Charters](docs/charters.md#interrupt-resume-or-undo) · [Pi recovery](docs/recover.md#if-interrupted) |
| Keep a standalone `buzz-acp` identity on a new host | [Adopt it on Pi](docs/adopt.md) · [Return to the original worker](docs/adopt.md#return-to-the-original) |
| Back up or move an identity | [Dedicated Pi](docs/recover.md) · [Dedicated Goose](docs/recovery.md) · [Offline legacy Desktop Goose](docs/move.md) |
| Retire an identity | [Delete and retain private data](docs/service-accounts.md#retire-a-dedicated-agent) · [Review permanent local removal separately](docs/purge.md) |
| Show an owner in Buzz | [Compare a profile-only grant with full ownership](docs/enrollment.md#before-signing) before signing. |
| Run with Desktop closed | [Check what works today and whether you can replace `buzz-acp`](docs/hosted-agents.md). |

For additional setups, see [custom endpoints](docs/quickstart.md#custom-openai-compatible-endpoint),
[other harnesses](docs/harnesses.md) and [platform support](docs/qualification.md).

</details>

## Uninstall the CLI

[Check the uninstall prerequisites](docs/releases.md#uninstall-the-cli)
before running `buzz-server uninstall` from the original operator login.
It stops and removes managed same-account services and removes the CLI.
Attached dedicated agents block uninstall. Private data, agent keys,
Linux accounts and runtime tools remain.

## Contribute to Buzz Server

[Start with the contributor guide](CONTRIBUTING.md) for the code map,
safe test commands, bug reports and private security reporting.
[Vision](VISION.md) describes the scope of the project.

## License and upstream tools

Buzz Server is licensed under [Apache-2.0](LICENSE). Releases from v0.19.1
include [j2-ms CLI](NOTICE). Run `buzz-server licenses` offline
to see its license and source revision.
Buzz and Goose ship separately. The [installer](docs/releases.md#optional-private-prerequisites)
can extract the two headless Buzz tools without installing Buzz Desktop.
See [why we still use this archive](docs/qualification.md#can-we-get-buzz-acp-without-desktop).
