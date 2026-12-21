# Route Pi HTTPS traffic through Iron Proxy

Use a [dedicated Pi agent](pi.md) and a **separately administered proxy
host**. Pi sends a placeholder in the HTTPS request. Iron terminates TLS,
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

```sh
curl -fLO https://github.com/paradigmxyz/iron-proxy/releases/download/v0.65.0/iron-proxy_0.65.0_linux_amd64.tar.gz
buzz-server iron install --archive iron-proxy_0.65.0_linux_amd64.tar.gz
~/.iron-proxy/0.65.0/iron-proxy --version
```

Installation verifies the exact archive size and SHA-256 before extracting
the binary to a private, versioned directory. It refuses an occupied path.
Verify upstream provenance separately. No daemon starts, and CLI or worker
upgrades leave this installation alone.

For [batch worker upgrades](maintenance.md#protected-agents), check the
gateway version with its operator before accepting the separate Iron
compatibility code. Confirm fresh traffic for the baseline, the upgraded
worker and any restored running worker. Keep egress restrictions in place
throughout, including on a failed pilot.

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

Before first start, have the host administrator enforce outbound restrictions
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
the proxy administrator's fingerprint. Use a single readable, root-owned PEM
certificate such as `/etc/iron.crt`, with root-owned parent directories, no
symlinks and no group or other write access. Buzz Server pins the file digest
without modifying the system CA store.

Use [Node 22.21+ on the 22.x line or 24.5+](https://nodejs.org/learn/http/enterprise-network-configuration)
with [Pi's environment-aware HTTP dispatcher](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/src/core/http-dispatcher.ts).
Create or stop the dedicated Pi agent. Use
`buzz-server account-plan --account buzz-assistant --id assistant` to locate
its data directory. In the dedicated login, set `DATA` to that absolute
path and prepare the private directory for this agent.

```sh
umask 077
mkdir -p "${DATA:?}/state/agents/assistant/home/.pi/agent"
cd "$DATA/state/agents/assistant/home/.pi/agent"
```

Configure a [Pi custom provider](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/models.md)
in `models.json`. Merge the following examples with any existing settings.
Keep both files private, replace the model ID and use a **placeholder** only.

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

Use a fresh agent or review and remove earlier provider access separately.
Never put a provider or vault credential in the agent, CLI state or command
line. The CLI refuses native inference setup while Iron is required.

## 3. Connect and check

From the operator login on the agent host, run the following commands.
The worker upgrade stages the selected release under root ownership.

```sh
buzz-server stop assistant
buzz-server worker upgrade assistant
buzz-server iron connect assistant --proxy http://10.0.0.7:8080 \
  --destination api.example.org --ca /etc/iron.crt --egress-restricted
buzz-server start assistant
buzz-server iron verify assistant
```

The `http://` address identifies the private HTTP CONNECT listener. The
provider URL uses HTTPS. On **every launch**, including systemd retries,
the worker checks the pinned CA, Pi and pi-acp package versions and Node,
requires a 403 for CONNECT to
`buzz-server-deny.invalid`, then verifies a TLS handshake for the configured
hostname on port 443 through Iron. These checks send no model request.
A failed check prevents launch. The worker supplies `HTTPS_PROXY`,
`HTTP_PROXY`, `NODE_USE_ENV_PROXY`, `NODE_EXTRA_CA_CERTS` and
[`SSL_CERT_FILE`](https://github.com/rustls/rustls-native-certs#platform-support)
to the child process tree without inheriting proxy bypass settings. The last
setting can replace the native CA bundle for tools that read it. Use a relay
with a publicly trusted TLS certificate for the direct `wss://` connection.

| Evidence in status and fleet | Meaning |
| --- | --- |
| Configured | The verified unit requires this route. A stopped worker can have it configured. |
| Running | The protected worker reached local readiness after its checks. Proxy availability can change later. |
| Verified | The operator matched a real request to a credential substitution in Iron's audit record for this worker invocation and configuration revision. |

For verification, explicitly [request a fresh Buzz reply](quickstart.md#first-reply)
in an approved environment. Have the proxy administrator confirm the expected
workload, destination, method, path, credential substitution and response
for that request. Run the exact `iron verify assistant --confirm ...` command
printed for that invocation. A restart makes the previous observation
historical. Inspection itself reads no private traffic and calls no model.
Evidence of a brokered request cannot establish coverage for other traffic.

To rotate the CA or change the route, stop the agent and repeat `iron connect`.
If interrupted, use `buzz-server iron connect assistant --resume` to finish
the selected unit change. The agent stays stopped. There is no direct-mode
switch or rollback to an incompatible worker. During outages, keep network
restrictions active, restore Iron, and recheck before resuming. Stopping or
deleting the worker leaves proxy access and private data in place. Revoke
access separately on the proxy and network.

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

The [Iron trial](../scripts/acceptance_iron.py) uses the staged Pi packages,
Node and Buzz tools from the [verification workflow](../.github/workflows/verify.yml),
the pinned Iron archive and a disposable CA. Run only in a loopback-only
namespace as an unprivileged user with time and resource limits. The trial
allows Iron to reach loopback **only inside this fixture**. The synthetic
relay uses plain HTTP and WebSocket on `127.0.0.1`. The HTTPS provider uses
`localhost` and receives the credential only through Iron. The trial checks a
denied destination, plain HTTP without credential substitution, a signed Pi
reply through an HTTPS model that requires the injected disposable value,
a refused startup check when Iron stops and absence of direct Pi fallback
on proxy failure. It cannot qualify production relay TLS, a real firewall,
a vault or a hosted provider.
