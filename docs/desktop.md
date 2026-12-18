# Manage dedicated agents from Buzz Desktop

The optional [Remote agents plugin](../desktop) targets [Buzz Desktop
v1.0.19](https://github.com/block/buzz-app/tree/v1.0.19).
The [page and process APIs](https://github.com/block/buzz-app/blob/v1.0.19/docs/plugin-authoring-guide.md)
let the plugin run OpenSSH (`ssh` and `ssh-keygen`). The supported agent
hooks do not inject a run target into the built-in local creation form or
provide a general terminal for provider login. The plugin therefore uses its
own **Remote agents** page and leaves interactive sign-in to the operator.
It never starts a local copy. The CLI works independently of the plugin.

## Install the plugin

Use the [Buzz Server source](https://github.com/j2-ms/buzz-server) for the
revision you want to run. On GitHub, select the matching branch or tag, then
**Code → Download ZIP** and extract it. For a pull request, select its head
branch. If you already have that checkout, use it directly.

Review the `desktop/` folder containing `manifest.json` and `plugin.js` from
the same revision. In Buzz Desktop, open **Settings → Plugins → Manage
plugins → Add a plugin → Browse**. Select that folder and review the
permissions. Keep the folder in place. For an older installation, use
**Update** in plugin settings to approve the added `ssh-keygen` permission.
Reload alone cannot add it.

Use a trusted Desktop with OpenSSH on its executable path. The plugin runs
with the user's trust. The forced command limits what the SSH key can do.
It doesn't restrict other access the computer may already have.

## Set up a connection in Desktop

1. As the unprivileged operator on the server, run `command -v buzz-server`.
   Check the absolute path it prints against the **Buzz Server launcher**
   field below. If there's no output, [find the launcher](releases.md#find-the-launcher)
   before generating the key.
2. Choose **Remote agents → Set up SSH key**. Enter the hostname or IPv4
   address, port and operator login. Set the launcher path if the suggested
   one differs. Add each agent ID with its own existing dedicated Linux
   account. This grants full lifecycle control, including deletion and
   running the harness with that account’s access.
3. Choose **Generate key**. OpenSSH creates a separate Ed25519 key without a
   passphrase under this computer’s `~/.ssh`. Protect the desktop login and
   key files. Desktop saves the server, login, launcher, grants, key filename,
   public key and last test result locally. It never reads the private key.
4. Copy the login command into a terminal on this computer. Use your normal
   operator login and independently verify any new host fingerprint before
   accepting it. Stop on a mismatch.
5. Check the destination, launcher and agent accounts. Choose **Show full
   command** to review the script. In Bash on the server, run the setup
   command to append the restricted entry to `~/.ssh/authorized_keys`.
   Wait for **Key added**. If copying fails, select the displayed command
   and copy it manually before pasting. Alternatively, give the operator
   just the **Restricted entry** to add. Never install the bare `.pub` file.
6. Select **Test connection**. Desktop bypasses SSH configuration, uses only
   the dedicated key with strict host verification and checks the exact
   grants. If permissions differ, verify the entry with the operator.
   A successful test confirms your permissions. Choose **Refresh agents**
   to see which agents exist. To check whether an agent can reply, send
   it a mention and [verify its reply](quickstart.md#first-reply).

To continue later, choose **Saved connections → Resume setup**. After a
successful test, choose **Open** and test again to reconnect. The saved
result describes the previous test only.

Once the test passes, skip the alternative setup below and
[manage agents](#manage-the-same-agent-from-two-clients). Read the
[privilege and removal notes](#privileges-and-removal) before changing agents.

## Alternative using an SSH config entry

Choose this route if you manage your own restricted key and SSH configuration.
If you already have both, go directly to step 3.

Use one operator login for the host's [dedicated agents](service-accounts.md).
Prepare an existing account per agent and check it with `doctor --account`.
Use the standard CLI installation and state paths, or specify the matching
absolute paths in the forced command. Keep the operator's interactive key
separate. Do not give Desktop an unrestricted login.

1. Create a separate SSH key for each Desktop. On the host the operator
   authorizes its **public** key with one restricted entry in the operator's
   `authorized_keys`. Here the only permitted ID is `assistant` and its
   only permitted service account is `buzz-assistant`. Replace the absolute
   launcher path and public key. Repeat `--grant ID=ACCOUNT` inside the
   command for additional authorized pairs.

   ```text
   restrict,command="/home/operator/.local/bin/buzz-server --json desktop --grant assistant=buzz-assistant" ssh-ed25519 PUBLIC_KEY
   ```

   Use ordinary OpenSSH forced commands with no environment overrides,
   forwarding, PTY or user startup scripts for these keys. Protect the
   operator's login files and launcher. A grant permits **full lifecycle**
   including deletion, changing the principal, prompt and relay, and
   running the harness with the dedicated account's access. Only grant
   this to operators trusted with that agent and its provider access.
   Never share the account with another agent. Removing the line denies
   new sessions. Check outstanding operations separately.
2. On the Desktop machine, add a new connection to `%USERPROFILE%\.ssh\config`
   on Windows or `~/.ssh/config` on macOS and Linux. Do not overwrite an
   existing connection. The name after `Host` is the connection name you
   will enter in Desktop. Verify the
   host key fingerprint out of band with the administrator and install
   the verified host key in the client's known hosts file. Use a protected
   desktop key accessible to OpenSSH without prompting. Use an alias with
   no shell hooks, proxy commands, multiplexing or additional identities.

   ```sshconfig
   Host buzz-lab
       HostName lab.example.org
       User operator
       IdentityFile ~/.ssh/buzz-lab
       IdentitiesOnly yes
       StrictHostKeyChecking yes
   ```

3. [Install the plugin](#install-the-plugin) and choose **Remote agents**.
   Under **Use an existing SSH connection**, enter
   `buzz-lab` in **Buzz Server connection** and select **Test connection**.
   Check the allowed IDs and service accounts under **Access on buzz-lab**.
   These are permissions, not a list of existing agents. **Change server**
   clears the current view and returns to setup without revoking access.
   Open **Access details** under the server name for removal instructions.
   SSH must authenticate the pinned host and restricted key. Only
   the literal command `buzz-server-desktop-v1` is accepted. The CLI
   returns protocol 1, version and permitted bindings. A successful probe
   does not create a store, inspect units, run sudo or test any reply.
   A host-key error requires an independent fingerprint check. For access
   denial check the key and grants. For a missing or incompatible CLI
   verify the launcher path, plugin and CLI versions.

## Privileges and removal

**Privilege boundary.** The CLI runs unprivileged. The same existing
noninteractive sudo authorization must cover each fixed effect for any
mutation. Ordinary terminal-scoped sudo timestamps do not carry over to a
new SSH session. Where that authority is unavailable, use the operator's
interactive CLI for those steps. Never weaken local policy, forward a
password or add a sudo grant for Desktop. Provider setup always uses the
operator's own terminal. Testing the connection and listing agents work without sudo.

**Remove this computer’s access.** For a generated connection, **Local key
and removal** shows the key filename, also used as the public key comment.
**Forget connection** removes only the saved settings. On the server, match the dedicated public
key with the operator and remove only that line from the operator’s
`~/.ssh/authorized_keys`. Keep other clients’ keys and your own login intact.
Check that a new connection from this computer is denied. Existing sessions
can continue and agents stay running. Removing the local connection name or
closing Desktop does not revoke the server grant.

## Manage the same agent from two clients

- Choose **Refresh agents** to read the current host inventory. Open an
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
  Mobile needs no SSH connection.
- Use a second restricted key with the same grant. Test and refresh on the
  second Desktop. Compare the public identity and revision with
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

The current selection and agent inventory stay in memory. The plugin sends one bounded
JSON request on SSH stdin for each operation. Only the static marker appears
in the remote command. The CLI's v1 envelope and exit status carry the result.
Timeouts and disconnects can leave outcomes uncertain. Refresh and check the
CLI before retrying. Complete interrupted create or delete with the original
inputs from an operator terminal.

## Verification limits

`scripts/acceptance_ssh.py --disposable` uses throwaway SSH identities and a
loopback sshd to exercise host verification, key rejection, missing CLI and
the non-mutating probe. It also generates a Desktop key, exercises the setup
command in a temporary home, checks repeated installation and verifies access
before and after removal. `tests/test_account_cli.py` uses a synthetic system
manager and verifies CLI and Desktop lifecycle calls share state. Neither
proves a Mobile reply or native Desktop deployment.

The disposable [two-client test](../scripts/acceptance_owner.py) mounts the
plugin in the pinned Desktop test environment. A private test transport
passes each request to the CLI against a synthetic dedicated manager.
The fixture runs the pinned bridge with that identity and configuration.
It delivers the owner mention after the first page closes and passes the
signed events directly to the [Mobile widget test](../tests/mobile_readback.dart).
The second page stops the bridge, observes a CLI restart, edits the public
profile and exercises configuration, prompt and removal controls.
The service manager, provider, ACP child and relay are synthetic.
SSH and private systemd lifecycles run as separate checks.
