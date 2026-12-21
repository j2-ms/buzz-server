# Link an owner to a Buzz agent

The public key you enter during creation selects who can prompt the agent.
To show **Managed by** in Buzz Desktop, the owner can also sign a grant
for the agent's public key. This is optional for both new and existing
agents. There is no automatic enrollment or change to existing grants.

## Before signing

Choose the scope you want. Both scopes publicly link the two keys across
relays. The agent remains the author.

| Scope | How to sign | What the signature covers |
| --- | --- | --- |
| **Full ownership** | Import an external identity proof from a compatible Buzz Desktop | All event kinds, permanently. Desktop can accept signed mentions as instructions from the owner. |
| **Profile-only** | Offline signer, using a CLI request | Kind-0 profiles, permanently or until a cutoff. The signature cannot directly authorize a chat message. |

**Only choose full ownership if you trust the host with this authority.**
Anyone who controls the agent key and has the grant could direct your
[Buzz coding agents](https://github.com/block/buzz-app/blob/v1.0.19/src/app/ExternalIdentityAuthorization.tsx#L158)
to run commands with your access. For example, a compromised remote host
could send a signed mention to a coding agent on your laptop.
[Desktop checks the signature on the mention](https://github.com/block/buzz-app/blob/v1.0.19/src/features/agents/owner-attestation.ts#L206-L239).
The grant itself gives no SSH login, provider credentials or owner secret.

**Changing scope cannot revoke a signature.** If you replace full ownership
with profile-only or clear the grant, anyone with the agent key can still
reuse a copy of the full grant indefinitely. This applies even if signing
succeeded and installation failed. If you suspect compromise, restrict
the agent's access with your relay operators and review which other agents
accept instructions from it.

**Both scopes can grant access to other relays.** The [NIP-AA login rules](https://github.com/block/buzz/blob/desktop-v0.5.30/docs/nips/NIP-AA.md#kind-conditions)
ignore `kind=0` at connection admission. With either grant, anyone controlling
the agent key may get relay-level read and write access as the agent where
you are an active member. Channel and role checks still use the agent's key.
Temporary grants have time bounds at admission. Existing sessions can
outlast the cutoff. Leave the agent unattested if this is unacceptable.

Other agents can also trust a signed profile as evidence of a same-owner
sender, including in DMs. The configured inbound [sender policy](quickstart.md#sender-policy)
stays unchanged. Starting with v0.9.0, the [thread reply tool](harnesses.md)
also accepts a peer whose signed profile carries a full grant from the
configured owner, even under the default owner-only policy. Under [NIP-IA](https://github.com/block/buzz/blob/desktop-v0.5.30/docs/nips/NIP-IA.md),
the owner may request archival using the latest attested profile even
after the cutoff. That changes discovery on the participating relay.

## Upgrade an existing agent

To switch either way, stop the agent and install a grant signed for the
new scope over the existing one. You can keep the same agent ID, key,
configuration and private state. No prior clear or deletion is necessary.
Earlier grants retain their signed conditions.

If you used Remote agents, [retire its access before updating](desktop.md).
A newly created agent is already stopped. For an existing agent, replace
`assistant` with its ID and work from your operator login.

1. [Update the CLI](releases.md#before-upgrading) if needed. Full ownership
   requires Buzz Server v0.9.0 or later.
2. Run `buzz-server stop assistant` and check `buzz-server status assistant`.
   Confirm the expected agent is stopped before continuing.
3. **Dedicated agents only.** Updating the CLI leaves the worker in place.
   [Upgrade the stopped worker](service-accounts.md#upgrade-one-worker)
   before choosing full ownership. Workers before v0.8.2 can fail to start
   with an expired grant.

Check both public keys before signing. Compare the owner with your Buzz
profile and the agent with the key you recorded independently at creation.
Never approve an unexpected key, host or scope.

## Install a Desktop proof from the CLI

This works for both account routes without a management plugin. The
[external identity form in Buzz Desktop v1.0.19](https://github.com/block/buzz-app/blob/v1.0.19/src/app/ExternalIdentityAuthorization.tsx)
is the verification target. [v1.0.21](https://github.com/block/buzz-app/blob/v1.0.21/src/app/ExternalIdentityAuthorization.tsx)
has the same form. Other builds can differ. The Buzz 0.5.30 command-line
tools on the host do not provide this signing UI. If the form is absent,
use a compatible owner device, choose profile-only or stay unenrolled.

1. On the owner's device sign in as the configured owner and open
   **Settings → Security → Authorize external identity**. Enter the verified
   64-character agent public key in hex. Choose **Authorize identity**,
   check the displayed identity and review the permanent authority before
   choosing **Authorize this key**.
2. Use **Copy ownership proof**. Save only the JSON array
   `["auth","OWNER_HEX","","SIGNATURE_HEX"]` in a private file. The empty
   conditions string means unrestricted authority. Transfer just that file
   securely to the operator as `full-grant.json` with mode 0600. Keep the
   owner's private key on the owner's device.
3. With the agent stopped, explicitly request full ownership on the host.

```sh
buzz-server owner enroll assistant --full --file full-grant.json
```

Continue to [Start and verify](#start-and-verify).

## Profile-only ownership

### Prepare the request

Run this on the host. For a dedicated agent, keep the usual operator
sudo authentication current before running a JSON command.

```sh
umask 077
buzz-server --json owner request assistant > request.json
```

The `owner request` command and offline signer produce profile-only
grants. Omit `--expires` for a permanent grant or add
`--expires UNIX_SECONDS` with a future exclusive cutoff. Copy the
request to the owner's device.

### Sign locally

An optional offline signer is in this repository for trusted Linux owner
devices with Python 3.12+ and OpenSSL. Use a trusted checkout or extracted
source archive on the owner's device, outside the agent host. For an
`nsec1…` key and permanent grants use v0.8.2 or later. Updating the
server CLI does not replace the signing script on your device. You can
reuse an unexpired request if both public keys and the scope still match.

From the source directory in a private local terminal, run

```sh
/usr/bin/python3 -IB scripts/sign_owner.py request.json grant.json
```

Use a fresh output filename. The signer refuses to overwrite an older grant.
Review both keys and the lifetime (no expiry or a UTC cutoff). The signer
recomputes the digest locally and asks for confirmation before reading
the owner's `nsec1…` key or 64-character hexadecimal secret without echo.
It checks the Bech32 checksum
for an nsec and verifies that the key matches the owner. Keep the secret off
the agent host and out of prompts to agents, shell arguments and logs.
Use another signer if the key must remain in a hardware or application
keystore. Transfer **only** the resulting signed tag file to the operator
through a trusted channel. Keep the file private (mode 0600).

For profile-only signers, the conditions are exactly `kind=0` or
`kind=0&created_at<T` where T is a canonical decimal Unix timestamp
up to 4294967295. Sign the SHA-256 digest of the UTF-8 string
`nostr:agent-auth:AGENT_HEX:CONDITIONS` with BIP-340. The output file is a
single JSON array `["auth","OWNER_HEX","CONDITIONS","SIGNATURE_HEX"]`
with lowercase hex values. Do not sign a digest supplied by the host
without reconstructing and checking its meaning.

### Install the signed profile grant

Run this from the operator login while the agent is stopped.

```sh
buzz-server owner enroll assistant --file grant.json
```

## Start and verify

For either scope, the CLI verifies the signature, agent, configured owner
and signed conditions before installation. For automation, `--file -`
accepts a pipe containing only the signed JSON array, up to 1024 bytes.
If installation is interrupted, check status and retry or explicitly
clear the grant while stopped.

Complete provider setup for [Pi](quickstart.md#configure-pi),
[Goose](quickstart.md#configure-goose) or your [selected harness](harnesses.md).
[Admit the key](quickstart.md#admit-the-key-and-start) as needed. Then run

```sh
buzz-server start assistant
buzz-server status assistant
```

Check the local scope and lifetime, then verify **Managed by** in Buzz.
For a current grant, `buzz-server --json status assistant` reports
`full` or `profile` in `data.configuration.owner_grant.scope`. Both scopes
can show the same badge. Older dedicated installations may report an
unknown cutoff because only the service account kept the signed tag.
Check the original request for the date or install a new signed grant.

On startup the worker verifies the grant and attaches it to the agent's
profile while valid. With full ownership it also supplies the proof to
`buzz-acp` and the reply tool's Buzz CLI through `BUZZ_AUTH_TAG`. Whether
a particular message carries it depends on the upstream tools. With
profile-only ownership the worker uses it only for the profile.

A permanent grant survives restarts and profile edits without renewal.
At or after a temporary cutoff, the worker starts and publishes without the
tag. There is no scheduled profile change at expiry. Invalid signatures or
mismatched keys still block startup. [NIP-OA](https://github.com/block/buzz/blob/desktop-v0.5.30/docs/nips/NIP-OA.md)
checks the event timestamp, which the agent controls. The reply tool also
checks that a peer's grant is still current. Older signed profiles may
still show the owner after expiry or local removal.

To opt out or change principals, stop the agent, run
`buzz-server owner clear assistant` and start again after any configuration
changes. A successful publication replaces the current profile. A worker
rollback to an incompatible version is refused while enrolled.

## Verification limits

For a disposable trial, check the agent in the channel member dialog
after normal channel admission. Compare **Managed by** with the expected
owner. Repeat for a previously unattested agent after enrollment, then
edit its profile, restart and repeat. Confirm the public key, private test
file and sender policy are unchanged. Inspect the newest signed kind-0
event on the same relay if the name is missing. The [Desktop verifier](https://github.com/block/buzz-app/blob/v1.0.19/src/features/agents/owner-attestation.ts)
checks the exact tag, key, event kind and timestamp. A local installer
acknowledgment alone cannot establish what the client displays.

The [disposable Desktop test](../scripts/acceptance_owner.py) sends
synthetic profiles through the loopback relay fixture and reads the signed
events into Buzz Desktop v1.0.19's channel member dialog under jsdom.
It covers initial enrollment, in-place enrollment, an unattested control
and each enrolled agent after a profile edit. It also checks a temporary
grant before and at its cutoff. A second test exports a synthetic native
signature through the upstream external identity form and imports the
displayed JSON through `owner enroll --full` for a dedicated fixture.
These synthetic checks cannot establish
access to your native Desktop signing key or your relay's actual policy.
