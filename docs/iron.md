# Route Pi HTTPS traffic through Iron Proxy

Use a [dedicated Pi agent](pi.md) and a **separately administered proxy
host**. Keep the agent stopped until the route is installed. Skip
`inference configure` and any direct provider sign-in.

| Who | Where to start |
| --- | --- |
| Proxy administrator | [Install Iron and set the policy](#1-install-on-the-proxy-host). Keep the real provider credential here. |
| Agent host administrator | [Restrict egress and install the public CA](#2-prepare-the-agent-host). |
| Buzz Server operator | [Prepare the stopped agent](#prepare-the-stopped-agent), then [connect and check](#3-connect-and-check). |
| Operator checking a running agent | [Verify the existing route](#verify-an-existing-route) without reconnecting or changing the worker. |
| Operator restoring a Pi backup | Use the [recovery procedure](recover.md#rehearse-on-the-destination) for the route and first start. Use only the [placeholder settings](#configure-the-placeholder) below. |

Pi sends a placeholder in the HTTPS request. Iron terminates TLS,
checks policy, substitutes the real credential and opens its own TLS
connection to the provider. The proxy operator can see the request and
response. Treat that host and its audit trail as sensitive.

This optional integration covers the Pi HTTPS route below. The operator
owns the network boundary, trust, traffic policy, provider credentials and
Iron availability. Buzz Server never needs vault access.

## 1. Install on the proxy host

From an unprivileged proxy administrator login on Linux amd64, obtain
[Iron Proxy v0.65.0](https://github.com/paradigmxyz/iron-proxy/releases/tag/v0.65.0)
and run the CLI **on that host**. With a trusted checkout you can also run
[`/usr/bin/python3 -IB entry.py`](../entry.py) in place of `buzz-server`.
Download into an empty private directory.

```sh
curl --proto '=https' -fLO https://github.com/paradigmxyz/iron-proxy/releases/download/v0.65.0/iron-proxy_0.65.0_linux_amd64.tar.gz
```

Verify upstream provenance before installing or running the binary.

```sh
buzz-server iron install --archive iron-proxy_0.65.0_linux_amd64.tar.gz &&
~/.iron-proxy/0.65.0/iron-proxy --version
```

Installation verifies the exact archive size and SHA-256 before extracting
the binary to a private, versioned directory. It refuses an occupied path.
No daemon starts, and CLI or worker upgrades leave this installation alone.

Follow [Iron's configuration guide](https://github.com/paradigmxyz/iron-proxy/blob/v0.65.0/README.md)
to generate a dedicated CA, keep the private key on the proxy host, and
supply the real credential through a proxy-side secret source. This example
permits one provider endpoint and the [HTTPS operations for a Buzz relay](https://github.com/block/buzz/blob/desktop-v0.5.30/crates/buzz-acp/src/relay.rs).
Use separate provider and relay hostnames. Replace the private IP and both
hostnames with your own. Keep the tunnel listener accessible only to the
assigned workload over an isolated, authenticated network. Separate listeners
or proxy instances can isolate workloads with different privileges.

```yaml
dns:
  enabled: false
metrics:
  listen: "127.0.0.1:9090"
proxy:
  http_listen: "127.0.0.1:8081"
  https_listen: "127.0.0.1:8443"
  tunnel_listen: "10.0.0.7:8080"
tls:
  mode: mitm
  ca_cert: /etc/iron-proxy/ca.crt
  ca_key: /etc/iron-proxy/ca.key
transforms:
  - name: allowlist
    config:
      rules:
        - host: api.example.org
          ports: [443]
          methods: [CONNECT]
        - host: api.example.org
          ports: [443]
          methods: [POST]
          paths: [/v1/chat/completions]
        - host: relay.example.org
          ports: [443]
          methods: [CONNECT]
        - host: relay.example.org
          ports: [443]
          methods: [GET]
          paths: [/, /info]
        - host: relay.example.org
          ports: [443]
          methods: [POST]
          paths: [/query, /events]
  - name: secrets
    config:
      secrets:
        - source: {type: env, var: PROVIDER_KEY}
          replace:
            proxy_value: pi-placeholder
            match_headers: [Authorization]
          rules:
            - host: api.example.org
              ports: [443]
              methods: [POST]
              paths: [/v1/chat/completions]
              require_tls: true
```

Iron 0.65.0 evaluates a [synthetic CONNECT](https://github.com/paradigmxyz/iron-proxy/blob/v0.65.0/internal/proxy/tunnel.go)
before the inner request. Give each permitted hostname a separate CONNECT
rule without a path. Keep `buzz-server-deny.invalid` unlisted and disable
warn-only mode. Adjust the relay paths if it uses a URL prefix. Never
apply a provider credential rule to the relay. The proxy can observe relay
queries, authorization headers and messages. Protect their confidentiality.

Keep `require_tls: true` on **every credential injection rule**. A plain
HTTP request can arrive even through the tunnel listener. A method, host
or port match alone cannot establish TLS. Avoid request body logging. Limit
Iron's own upstream egress, including private ranges and metadata services.
Have the proxy administrator start the unprivileged binary with
`--config /etc/iron-proxy/iron.yaml` using the host's service manager.

## 2. Prepare the agent host

If converting an existing agent, first [stop it and check its identity](#prepare-the-stopped-agent).
Have the host administrator enforce outbound restrictions
for the dedicated account and all its children. Allow the assigned Iron
tunnel and the specific Buzz relay for the direct WebSocket connection
and profile publication. The bridge and Buzz CLI also use relay HTTPS
through Iron for discovery, queries and posting. Restrict DNS to what the
relay needs.
Block direct provider access, alternate gateways, untrusted local forwarders
and other egress, including IPv6 and UDP. Test both an allowed connection
and denied direct connections from that account, including during an outage.
Keep controls active across reboot. The CLI records your confirmation with
`--egress-restricted`. It cannot verify firewall policy.

Distribute **only the public CA** over a trusted channel. Verify it against
the proxy administrator's fingerprint. Use a single world-readable, root-owned PEM
certificate under `/etc` such as `/etc/iron.crt`, with root-owned parent directories, no
symlinks and no group or other write access. Buzz Server pins the file digest
without modifying the system CA store.

Install the [Pi host tools](pi.md#host-prerequisites). Iron requires
[Node 22.21+ on the 22.x line or 24.5+](https://nodejs.org/learn/http/enterprise-network-configuration)
with [Pi's environment-aware HTTP dispatcher](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/src/core/http-dispatcher.ts).

### Prepare the stopped agent

From your unprivileged operator login, substitute your agent ID for
`assistant` and its dedicated account for `buzz-assistant` throughout.

- **New agent.** Run [`buzz-server setup`](setup.md#from-your-terminal-to-a-thread)
  and choose **2. Iron Proxy** after approving creation. This leaves the
  agent stopped and shows the next steps. If you already chose Iron in
  setup, use the same ID and account here. The route takes effect only
  after `buzz-server iron connect` succeeds. You can also use
  [individual creation commands](quickstart.md#create-and-configure).
- **Existing agent.** Check `buzz-server status assistant --verbose` for the expected
  account, key and Pi harness. Wait for work to finish, run
  `buzz-server stop assistant` and confirm shutdown before changing files
  or access. If you start the agent before `buzz-server iron connect`
  succeeds, it can still use a saved direct connection. Remove old
  provider credentials separately.

Check for an inactive service and an operator request of `stopped`.
Copy the absolute `target_data` path for that account and ID.

```sh
buzz-server status assistant &&
buzz-server account-plan --account buzz-assistant --id assistant
```

### Configure the placeholder

Have the host administrator prepare these files **as the dedicated UID**,
using existing access. Set `DATA` to the verified `target_data` path.
Replace the ID in the directory path too. Check the printed directory
before editing either file.

```sh
umask 077 &&
mkdir -p "${DATA:?}/state/agents/assistant/home/.pi/agent" &&
cd "$DATA/state/agents/assistant/home/.pi/agent" &&
pwd -P
```

Configure a [Pi custom provider](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/models.md)
in `models.json`. Merge the following examples with any existing settings.
Keep both files private. Use your provider hostname and the same model ID
in both files. The placeholder must match the proxy's `proxy_value`.

```json
{
  "providers": {
    "brokered": {
      "baseUrl": "https://api.example.org/v1",
      "api": "openai-completions",
      "apiKey": "pi-placeholder",
      "models": [{"id": "your-model-id"}]
    }
  }
}
```

Select this model in `settings.json` in the same directory.

```json
{"defaultProvider": "brokered", "defaultModel": "your-model-id"}
```

Never put a provider or vault credential in the agent, CLI state or command
line. The CLI refuses native inference setup while Iron is required.

## 3. Connect and check

Return to the **operator login on the agent host**. Verify egress tests
passed, the proxy is ready and the public CA matches. Check the key's
[relay admission](quickstart.md#admit-the-key-and-start) and use a publicly
trusted relay TLS certificate for direct `wss://`. **Do not start yet.**

Substitute the private HTTP CONNECT listener, bare provider hostname and
public CA path below. The worker upgrade stages the selected release
under root ownership. The entire sequence leaves the agent stopped.

```sh
buzz-server stop assistant &&
buzz-server worker upgrade assistant &&
buzz-server iron connect assistant --proxy http://10.0.0.7:8080 \
  --destination api.example.org --ca /etc/iron.crt --egress-restricted &&
buzz-server status assistant
```

**If any step fails, do not start.** A failed stop leaves shutdown
unconfirmed. A failed connection can leave the previous settings in
place. Keep egress blocked and [resolve the failure](#interruptions-and-changes).

### Start and verify traffic

Proceed only after the whole sequence succeeds and status shows the
expected account and key, **Iron required**, an inactive service and
`stopped`. Run `buzz-server start assistant`, then
`buzz-server iron verify assistant`. Look for **Iron required, worker
running**. A successful inspection alone does not mean the worker is ready.
If startup or verification fails, run `buzz-server stop assistant` to
disable retries and autostart. Confirm shutdown before troubleshooting.

On **every launch**, including systemd retries,
the worker checks the pinned CA, Pi and pi-acp package versions and Node,
requires a 403 for CONNECT to
`buzz-server-deny.invalid`, then verifies a TLS handshake for the configured
hostname on port 443 through Iron. These checks send no model request.
A failed check prevents launch. The worker supplies `HTTPS_PROXY`,
`HTTP_PROXY`, `NODE_USE_ENV_PROXY`, `NODE_EXTRA_CA_CERTS` and
[`SSL_CERT_FILE`](https://github.com/rustls/rustls-native-certs#platform-support)
to the child process tree without inheriting proxy bypass settings. The last
setting can replace the native CA bundle for tools that read it.

| Evidence in status and fleet | Meaning |
| --- | --- |
| Configured | The verified unit requires this route. A stopped worker can have it configured. |
| Running | The protected worker reached local readiness after its checks. Proxy availability can change later. |
| Verified | The operator matched a real request to a credential substitution in Iron's audit record for this worker invocation and configuration revision. |

### Verify an existing route

For an already running agent, inspect `buzz-server iron verify assistant`.
Confirm the expected route and running worker. Keep egress restrictions
in place. If the route or worker is wrong, stop and investigate before
sending a request.

[Request a fresh Buzz reply](quickstart.md#first-reply)
in an approved environment. Have the proxy administrator confirm the expected
workload, destination, method, path, credential substitution and response
for that request. Run the exact `iron verify assistant --confirm ...` command
printed for that invocation. A restart makes the previous observation
historical. Inspection itself reads no private traffic and calls no model.
Evidence of a brokered request cannot establish coverage for other traffic.

### Interruptions and changes

Keep network restrictions active throughout. There is no direct-mode
switch or rollback to an incompatible worker.

- **Interrupted connection.** If the CLI reports a pending change, use
  `buzz-server iron connect assistant --resume` to finish that selection.
  Otherwise fix the reported problem and retry the failed step. Check the
  stopped unit with `buzz-server status assistant` before starting.
- **Outage or rotation.** Stop the agent and restore Iron. To change the
  route or CA, verify the new settings and repeat `iron connect` while
  stopped. [Recheck traffic](#start-and-verify-traffic) after startup.
- **[Batch worker upgrades](maintenance.md#protected-agents).** Check the
  gateway version with its operator before accepting the separate Iron
  compatibility code. Confirm fresh traffic for the baseline, upgraded
  worker and any restored running worker, including after a failed pilot.
- **Retirement.** Stopping or deleting the worker leaves proxy access and
  private data in place. Revoke access separately on the proxy and network.

## Limits and SSH

Environment variables guide cooperating clients. A custom transport, a shell
tool, raw socket, DNS query, relay message or another account can fall outside
Iron's HTTPS controls. An allowed service may itself relay traffic. An agent
able to use the proxy can exercise its granted authority without learning
the upstream key. Limit credentials accordingly. The CLI does not monitor
future requests, enforce network policy, or renew proxy access.

SSH is independent. If SSH access is necessary, consider
[Tailscale SSH](https://tailscale.com/docs/features/tailscale-ssh)
with a distinct source node identity isolated from the operator and other
workloads. Have the tailnet administrator restrict both network access and
the SSH rule to the intended target and one pre-existing non-root login.
Keep that login unprivileged and avoid broad non-root wildcards. A shared
node identity can grant unrelated local processes the same network reach.
Buzz Server manages no tailnet rules, SSH authorizer or elevation.

## Disposable verification

Contributors can [run the loopback Iron trial](integration-tests.md#iron-proxy).
