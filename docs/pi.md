# Run a dedicated agent with Pi

From your usual Linux login, run `buzz-server setup`. The guide checks the
[dedicated account](service-accounts.md#dedicated-account), offers to install
missing tools and helps you connect an
[OpenAI-compatible model](pi-provider.md). If you began setting up an agent
called `scout`, pick up with `buzz-server setup scout`. Use your agent's
own ID in place of `scout`.

**Pi can run shell commands and read or change files without asking.**
Choose a separate account with access only to the files and network
services this agent needs. Keep the initial owner-only sender policy.
A separate working directory alone won't restrict access. Review
[Pi's security guidance](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/security.md)
before starting an agent.

If your site requires [Iron Proxy](iron.md), keep provider credentials
at the gateway. Skip direct setup and follow the proxy guide while the
agent is stopped. Enforce network restrictions separately on the host.

## Host prerequisites

You can leave this step to `setup`. To prepare a host ahead of time,
run the following once as the operator.

```sh
buzz-server prepare
```

The command checks Node.js, Pi and pi-acp together. Node runs Pi.
The pi-acp adapter connects Pi to Buzz. All agents can share these
programs. Each agent still needs its own Linux account, model access
and private settings.

- **Found everything?** Continue with `buzz-server setup`. There is no
  second installation, download or sudo prompt for an already verified set.
- **Something missing?** On Ubuntu 24.04 or 26.04 amd64 the CLI offers to
  add only missing launchers. It shows the download size, sources and
  destination before you decide. Continue only if the administrator approves
  these sources. Press Enter to decline without changing the host.
- **Need help from an administrator?** Share the reported checks and
  [the installation details](#for-the-host-administrator). Resume with
  `buzz-server setup` or `buzz-server setup scout` when they're ready.
  No need to enter a provider key before this is resolved.

For exact paths, use `buzz-server --verbose prepare`. For a read-only
inventory, use `buzz-server --json prepare` and check `data.ready`,
`data.missing` and `data.blocked`. JSON and redirected runs never install
anything. To check one particular account and the system manager without
making changes, run `buzz-server doctor --account buzz-scout --harness pi`.

### For the host administrator

Provide [an existing dedicated account and operator sudo](service-accounts.md#dedicated-account).
Decide whether to trust these sources and keep the host tools up to date.
Buzz Server doesn't add package sources, change sudo policy or create
accounts. A CLI or worker upgrade leaves the host tools in place.
If the operator can't make these host changes with existing permissions,
provide the tools independently. Avoid granting access to general-purpose
system commands through new sudo rules.

| Tool | Supported installation |
| --- | --- |
| [Node.js](https://nodejs.org/dist/v24.24.0/SHASUMS256.txt) | The guide offers Node 24.24.0 from `nodejs.org`. An existing Node 22.19.0 or newer can be reused. `/usr/local/bin/node` takes precedence over `/usr/bin/node`. Iron has [additional requirements](iron.md). |
| [Pi 1.10.0](https://github.com/earendil-works/pi/tree/v1.10.0/packages/coding-agent) | `/usr/local/bin/pi` pointing to `@earendil-works/pi-coding-agent/dist/bundle/cli.js` |
| [pi-acp 0.0.36](https://github.com/svkozak/pi-acp/blob/v0.0.36/package.json) | `/usr/local/bin/pi-acp` pointing to `pi-acp/dist/index.js` |

**Using the guide.** Allow direct HTTPS to `nodejs.org` for Node and
`registry.npmjs.org` for the shared Pi package tree. The CLI checks the
[release pins](../buzz_server/pi_tools.py) as the operator. It verifies
the Node archive by size and SHA-256 and each npm archive by size and
SHA-512. It selects just the Node binary and license, and rebuilds the
Pi packages with fixed file modes. It runs no npm installer or package
scripts. A fresh install downloads about 60 MB. Allow 512 MiB of free
memory for temporary files and 400 MiB of space in `/usr/local`.

After consent, ordinary operator sudo runs fixed system tools. GNU tar
receives a sealed, separately checksummed archive in a new root-owned
staging directory. The CLI verifies all files, directories, ownership,
permissions and contents before publishing a versioned tree under
`/usr/local/lib/buzz-server-{node,pi}-…`. Before adding any launcher it
checks execute access, probes a new Node binary as the operator and checks
both npm manifests for a new or reused Pi bundle. Missing commands in
`/usr/local/bin` become single links to the verified files. Existing
commands stay in place and keep their precedence. Other users on the
host also see the new commands. No agent or service is started.

**Recovering from an interruption.** Rerun `buzz-server prepare`.
The CLI verifies completed trees and can finish missing links without
downloading those trees again. A hard shutdown can leave an unpublished
`.buzz-server-node-…` or `.buzz-server-pi-…` staging directory under
`/usr/local/lib`. Ask the administrator to check for an active installation
before cleaning up an abandoned staging directory. If a command conflicts,
a digest differs or a path is unsafe, resolve it before retrying. Keep any
programs other users depend on.

If this CLI can't verify tools installed by a different Buzz Server
release, ask the administrator to review the older links and package
sources. Matching version numbers alone can't verify the dependency files.
Keep the existing tools until an administrator has planned their replacement.
If a mount blocks execution, ask for an installation on an approved
executable filesystem.

**Providing your own installation.** Verify the complete package tree and
sources independently. Use the paths and versions above, root-owned files
and real root-owned directories without group or other write access. Avoid
setuid and setgid. Both logins need execute access. A launcher may be a
single symlink to the package's executable. Buzz Server checks the two
entry points and npm manifests, then runs `node --version` with a clean
environment. These checks cannot establish provenance or compatibility
for every Node release. Setup and worker launch recheck the executables
and Node version as the dedicated account.

## Other ways to configure Pi

For a provider that uses Pi's own sign-in, run
`buzz-server inference configure scout` while stopped. In Pi, use
[`/login`](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/slash-commands.md),
choose a model with `/model` and exit with `/quit`. Interactive sign-in
disables sessions, tools and extensions. The worker allows native tools
and extensions. Its [environment](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/environment-variables.md#pi-process-configuration)
sets `PI_OFFLINE=1` to skip automatic version and catalog requests at
startup. Model requests and tools can still use the network. The
[bridge can approve ACP requests](harnesses.md#create-and-operate).

[Admit the public key and start](quickstart.md#admit-the-key-and-start),
then run [`buzz-server check scout`](first-reply.md) for a fresh reply.
A running service alone can't prove provider access or a reply. Stop
the worker before changing provider settings and keep the same harness
when reconfiguring.

For [scripted creation](quickstart.md#configuration-file-method), set both
fields in the private configuration and omit `--harness`.

```json
{
  "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"},
  "provider": {"kind": "pi-managed"}
}
```

To use a worker with bundled Goose instead, choose
[`--harness goose`](quickstart.md#create-and-configure) when creating an agent.

## Check signed replies across a real reboot

Contributors can [run the disposable Pi trial](integration-tests.md#check-signed-replies-across-a-real-reboot).

<details>
<summary>Reproduce the Pi package pins for review</summary>

In a fresh private directory on disposable Ubuntu amd64, use Node 24.24.0
and its npm 11.21.3 as an ordinary user. Start with a `package.json`
containing only the following data.

```json
{
  "private": true,
  "dependencies": {"@earendil-works/pi-coding-agent": "1.10.0", "pi-acp": "0.0.36"}
}
```

Generate a candidate lock without running any install scripts.

```sh
npm install --package-lock-only --ignore-scripts --no-audit --no-fund \
  --os=linux --cpu=x64 --libc=glibc --registry=https://registry.npmjs.org/
```

Review all transitive changes. A fresh resolution can select newer
versions. From the checkout, run
`python3 -IB scripts/pin_pi_tools.py --lock /path/to/package-lock.json`.
Compare its output with the generated section in
[pi_tools.py](../buzz_server/pi_tools.py). Review the Node download against
the upstream checksums and both primary npm packages against the
[adapter trial pins](../scripts/acceptance_harnesses.py). The
[Pi tools trial](../scripts/acceptance_pi_tools.py) exercises the exact
release pins, then runs the verified tools and the signed reply check as
an unprivileged user on isolated loopback. It simulates host ownership and
doesn't test real sudo authorization.

</details>
