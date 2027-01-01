# Verification for contributors

Start with the [bounded unit suite](../CONTRIBUTING.md#develop-and-verify).
Run one job at a time on an isolated, resource-limited Linux host. Use
synthetic data. Record which dependencies and services were real and
[what the results establish](#what-the-tests-prove). To check a running
agent, use the [operator guide](quickstart.md#if-no-reply-appears).

| Change | Additional checks |
| --- | --- |
| Guided Pi setup and first reply | [Repeatable checks](first-run-trial.md#repeatable-engineering-checks) · [Optional newcomer trial](first-run-trial.md) |
| Install or update | [Bootstrap](#first-install-bootstrap-checks) · [Update consent](#installed-cli-and-update-consent-offline) · [Disposable lifecycle](#disposable-lifecycle-test) · [Release acceptance](#release-candidate-acceptance) |
| Accounts and workers | [Dedicated accounts](#dedicated-account-offline-checks) · [Deployments](#worker-and-prompt-deployment) · [Worker qualification](#qualify-a-dedicated-worker-release) |
| Provider or relay | [Goose](#goose-focused-offline-checks) · [Harnesses, Pi reboot and Iron](integration-tests.md) · [Signed replies](#owner-enrollment-and-signed-replies) |
| Hosted agents | [Reproduce the Desktop and provider trial](hosted-trial.md) · [Check pilot readiness](hosted-trial.md#before-a-pilot) |
| Fleet operations | [Inspection and holds](#fleet-inspection-and-control) · [Monitoring](#outbound-monitoring) · [Protected upgrades](#protected-worker-maintenance) · [Charters](#shared-charters) |
| Moving or retiring agents | [Standalone adoption](#standalone-adoption) · [Pi recovery](#dedicated-pi-recovery) · [Offline move](#offline-move-checks) · [Operator trials](#retirement-and-operator-trials) |
| Release preparation | [Maintainer checklist](releasing.md) |

## Private preparation and sender selection

Use [the private input tests](../tests/test_inputs.py) with an empty
operator state directory. Check both a committed Git revision and local
instructions. The transferred set must still verify with the source
clone unavailable. A mismatch must stop before account reservation,
target access or key transfer. The tests exercise real files and Git
with synthetic account and service responses.

Run [the sender trial](../scripts/acceptance_senders.py) with the verified
Buzz pair on a disposable host under an unprivileged UID. Give the job
only loopback, one CPU, 1 GiB and at most 128 tasks, with
`NoNewPrivileges=yes` as in Verify.

```sh
timeout 180s /usr/bin/python3 -IB scripts/acceptance_senders.py --disposable --tools "$tools"
```

The [installed terminal journey](../tests/test_setup_pty.py) exercises hidden
public-key prompts on a stopped Pi setup. The [setup tests](../tests/test_setup.py)
exercise restart, cancellation, incompatible workers and lost acknowledgements
with a synthetic dedicated account and system manager. [Target file tests](../tests/test_account_target.py)
check the grant, other settings, identity and fallback on disk.

The signed trial drives `senders` with a simulated user manager and terminal,
then reloads the on-disk definition for each bridge launch.
The pinned bridge receives signed mentions and thread replies from the
owner, two agents with verified grants from that owner, and an unrelated
key. It must admit both same-owner agents under the original policy.
Select one, then none, restarting between checks. Confirm that listing
an unrelated key for a channel preserves the separate upstream DM rule.
Repeat with the coordinator last in a full list of 128 selected keys so
the signed request must reach the final subscription rule.
Each denial requires a pre-queue decision and an unchanged number of ACP
`session/prompt` calls. An allowed request must reach the synthetic
adapter with its fresh marker. The relay and adapter are local fixtures.
For selected senders the trial also checks open files in the bridge
before and after the turns and in the adapter at initialization. Neither
may retain a descriptor for the pinned executable or sealed rules.
For selected workers the same check covers an unlisted peer's edits,
reminders and workflow approval requests. A loopback relay signs an
owner-attributed workflow message and a separate ordinary message.
Verify that workflow attribution alone does not admit the relay's
signing key or grant it permission to message a worker directly.
This trial does not exercise a hosted model or a production workflow.

## Fleet inspection and control

The [fleet tests](../tests/test_fleet.py) use synthetic mixed inventories,
private reminders, controlled clocks and manager responses. Check that one
damaged record doesn't hide its neighbors, that an old failure stays
historical, and that an inspection neither creates files nor offers an
update. [Operator tests](../tests/test_account_cli.py) cover interrupted
holds and releases, original worker types, blocked starts and retention.
The [disposable lifecycle](../scripts/acceptance.py) tries to start a held
agent through both the CLI and systemd. Release must leave the same agent
stopped. Both source and installed release modes passed on a disposable
Ubuntu 24.04.5 amd64 guest with the real user manager and pinned Buzz pair.

## Outbound monitoring

The [cutover tests](../tests/test_monitor_cutover.py) start an independent
[HTTPS receiver](../tests/fixture_monitor.py) on loopback with a disposable
OpenSSL certificate. A legacy checker continues sending on its own token
while the CLI reports a synthetic worker's failure, material change and
recovery. Stopping the new checks must expire only the destination at the
receiver. The receiver uses a shortened 1.5-second timeout. No production
URL, Kuma installation or external notification account is involved.
Use a Linux environment with a machine ID, as required for host-bound
settings. In a disposable container mount a unique synthetic 32-hex-digit
value read-only at `/etc/machine-id` if the image leaves it empty.

The [lifecycle test](../scripts/acceptance.py) uses a real private systemd
user manager in both install modes. The release fixture uses a prefix with
an apostrophe and a space. Check that both the worker and monitor launch
from that installation and that an upgrade preserves the running worker.
Check one timer-launched HTTPS push,
verified removal, then independent detection of the missed check while
the old checker keeps sending. This tests `--session` and a short receiver
window. It doesn't establish real linger across logout or boot, a second
60-second activation, or delivery through a site's notification system.
Use the [operator drill](monitor.md#cutover-drill) for that environment.

## Protected worker maintenance

Run the [interrupted upgrade trial](../scripts/acceptance_maintenance.py)
on a disposable Ubuntu amd64 runner with only loopback. Use the verified
Buzz binaries, staged Pi packages, Node and disposable Iron archive, CA
and key from the [Iron trial](integration-tests.md#iron-proxy). As in
[Verify](../.github/workflows/verify.yml), run serially as a non-root user
with at most two CPUs, 2 GiB and 256 tasks.

```sh
timeout 240s /usr/bin/python3 -IB scripts/acceptance_maintenance.py \
  --disposable --stage "$stage" --tools "$tools" --node "$node" \
  --ca /etc/iron-trial.pem --key "$key" --archive "$archive"
```

Expect a fresh signed Pi reply under the same key at baseline, after
upgrade and after rollback. The HTTPS model accepts only Iron's substituted
credential. The test loses the start acknowledgement after the new worker
is ready. Resume must keep that process, reject the previous invocation's
traffic confirmation and use the same proxy rules. Rollback uses retained
files with the cache and downloads unavailable. Closing the gateway must
block both archives at launch. A proxy 503 must cause no direct connection
to the model.

The trial runs two local worker archives from this source with distinct
version numbers. It substitutes a synthetic manager, account, file ownership,
Pi installation paths and an inert Goose member. It exercises the CLI
from preview and separate Iron approval through pilot, interrupted status,
resume, verification, apply and rollback. The plan must stay paused before
idle confirmation and refuse verification until fresh proxy evidence
is confirmed. Qualify actual release pairs, external runtimes, firewall
isolation and gateway policy separately before production use.

## Standalone adoption

Run the [CLI tests](../tests/test_adoption.py), [private transfer tests](../tests/test_adoption_data.py)
and [signed readback tests](../tests/test_adoption_reply.py) in the bounded
suite. Check the [operator procedure](adopt.md) with a disposable key.
Interrupt reservation, import, unit installation, start, enable and
exclusion. Resume must reconcile the same attempt. A changed policy,
profile, key, invocation or thread must never qualify the worker.

Use the same verified Buzz binaries, private npm stage and Node as the
[adapter trials](integration-tests.md). Run the [round trip](../scripts/acceptance_adopt.py)
as a non-root user in a fresh loopback-only network namespace on disposable
Ubuntu amd64. Follow [Verify](../.github/workflows/verify.yml) for the
systemd limits of 2 GiB, 256 tasks, 150% CPU and 240 seconds.

```sh
timeout 240s /usr/bin/python3 -IB scripts/acceptance_adopt.py \
  --disposable --stage "$stage" --tools "$tools" --node "$node"
```

Expect one owner-attested standalone Claude Code reply. Check refusal
of a wrong key or owner, profile-only scope, damaged signature, missing
trust confirmation and occupied destination. Interrupt import and startup.
Neither silence nor a correctly signed reply without the grant may enable
autostart. Verify the same original grant on the signed profile and one
fresh Pi reply, then withdraw Pi and repeat verification on Claude Code.
Check that Pi work and an unrelated agent remain intact. The offline
suite also covers grant-free adoption.

This uses the actual CLI, Buzz bridge and adapters with a local relay and
scripted model endpoints. It substitutes the account, system manager,
installation paths, sign-in, transfer and independent host exclusion.
Qualify these separately with disposable accounts on the intended host
pair. The fixture cannot establish real host isolation or provider access.

## Dedicated Pi recovery

The [recovery tests](../tests/test_recovery.py) drive the CLI through
two synthetic system managers, account bindings, configuration and
separate private receipts. They deliberately interrupt unit removal,
destination publication, configuration, trial start and enablement.
Check that recovery refuses ordinary starts and worker changes, that
an uncertain start is only observed and that a lost acknowledgement
doesn't publish a second unit. The Iron case checks the actual unit
arguments on both hosts, different proxy selections, the original
prompt snapshot, mandatory audit confirmation and rollback after
verified exclusion. Exercise retirement after a successful move and
rollback. The held host must reject mismatched completion receipts and
all later starts and releases, including on a lost acknowledgement.
Deletion must keep private files. These tests simulate the system
authority and target reports.

For the [Pi session and signed reply trial](../scripts/acceptance_recovery.py),
use the same pinned package stage and verified Buzz pair as the adapter
checks. In a disposable loopback-only environment with no more than two
CPUs, 2 GiB and 256 tasks, run as an unprivileged test user.

```sh
timeout 180s /usr/bin/python3 -IB scripts/acceptance_recovery.py \
  --disposable --stage "$stage" --tools "$tools" --node "$node"
```

For the protected trial add `--archive "$archive" --ca /etc/iron-trial.pem
--key "$key"` using the [disposable Iron setup](integration-tests.md#iron-proxy).
The [verification workflow](../.github/workflows/verify.yml) runs this
variant with a new gateway and disposable credential for each phase.

Both trials passed on 2026-12-20 on isolated Ubuntu 24.04 amd64 using
Buzz 0.5.30, Pi 1.10.0, pi-acp 0.0.36 and Node 24.24.0. Iron was 0.65.0.
Pi wrote a saved session and a separate workspace token. A damaged transfer
was refused. Losing the acknowledgement after target publication and
retrying left the key file in place. Pi's native `--continue` supplied
the original history to the local Chat Completions fixture and a shell
tool read the workspace token. The session ID was unchanged. A real
Pi ACP turn produced a signed reply checked by file and relay query.
After the destination process group exited and its home was set aside,
the original source signed a different fresh reply. Protected turns
required TLS credential substitution by the current gateway.

The fixture uses separate private directories under one non-root UID,
a substituted NSS home, local relay and model fixtures and staged npm
tools. It simulates host exclusion, transfer and fresh sign-in. It does
not establish physical fencing, off-host transport security, production
relay admission, external provider behavior or real firewall policy.
Before a production move, rehearse [the procedure](recover.md) with a
disposable agent and existing accounts on the intended host pair.

## Dedicated Pi reboot trial

On 2026-12-20 a disposable Ubuntu 24.04.5 amd64 QEMU/KVM guest with two
vCPUs, 2 GiB of memory and only loopback ran the
[two-boot procedure](integration-tests.md#check-signed-replies-across-a-real-reboot).
It used the Ubuntu Noble root image with SHA-256
`b317dffcf477e61113d24c9f0b3f9fe8aa7e3afb2f299b7807e755f20e6bf58b`.
The fixture and dedicated systemd worker ran as an existing non-root
UID. The guest used pinned Buzz 0.5.30, Pi 1.10.0, pi-acp 0.0.36 and
Node 24.24.0. Startup checked both installed npm entry points, manifests
and Node. The worker archive SHA-256 was
`309cb26e07c5987a8dfb46d02a6a39d6015689d0c8628945b6288c823a00ffb6`.

| Boot ID | Public agent key prefix | Signed reply ID prefix |
| --- | --- | --- |
| `37f9946d-3ea3-4b6e-b4dc-f02921a00bd5` | `8c7a42045900` | `ffc0ad8b4ae0` |
| `c92d00a6-96c2-4fe0-8bdc-72717041b38b` | `8c7a42045900` | `1a7260c67dcb` |

On each boot the [local Chat Completions fixture](../scripts/acceptance_pi_reboot.py)
requested one fixed Bash tool call. The check verified the signed owner
mention and a fresh signed reply with the expected author, channel, parent
and text. It compared the complete key across boots. The guest used
prepared synthetic state, a separate fixture service and a dedicated boot
target. It reported unrelated multipath socket and module unmount warnings.
This trial covers neither account administration nor a hosted provider.

The separate [Iron integration trial](integration-tests.md#iron-proxy) passed
on isolated Ubuntu 24.04 amd64 with the same Pi versions and Iron 0.65.0.
It checked an unlisted CONNECT refusal, no substitution over plain HTTP,
two HTTPS requests with a disposable proxy-side credential, a signed reply,
startup refusal with a closed gateway and no direct model connection when
the gateway returned HTTP 503. Test a real host's egress controls separately.

## Retirement and operator trials

Choose the relevant cases using the [release checklist](releasing.md#choose-additional-trials).
Use disposable Ubuntu hosts with synthetic data, a loopback
relay and deterministic harness. Record CLI revision, OS, boot IDs and
redacted results separately for each case. Use existing fixture accounts
and ordinary operator sudo. Do not add privilege grants.

1. Install the candidate on a fresh host. Check version, help, dedicated
   preflight and creation. Confirm neither the SSH forced command nor
   `desktop serve` is accepted and no management unit or listener exists.
2. On a v0.9.x fixture with independent administrative SSH and a restricted
   plugin key, follow the [migration guide](desktop.md) before installing
   the candidate. Prove that only the plugin key loses access.
3. On an isolated source-build fixture with the old service enabled, revoke
   approved and pending clients and disable the service with the old CLI.
   Test the [already upgraded recovery](desktop.md#already-upgraded) on a
   separate copy. Confirm no approvals, active service or listening socket
   remain. Never bring two copies of an agent online together.
4. For each upgrade compare agent inventory, identity, signed grant,
   active prompt, a private sentinel file and independent login before and
   after. Reboot each disposable host, confirm the boot ID changed and
   repeat the service, port, SSH and state checks. Verify the enabled agent
   replies on loopback and an intentionally stopped agent stays inactive.

For an **optional uncoached operator trial**, give an operator a dedicated test
agent and the [published instructions](service-accounts.md#change-and-verify-an-agents-charter).
Ask them to change its charter, identify the active prompt, verify the
running result, upgrade its worker and remove it. Include a missing or
expired sudo authorization and check whether the recovery message helps.
Record failures, requests for help and any interventions separately from
automated results. Never record private prompts or credentials.

The automated release lifecycle test checks a fresh install, upgrade,
private user-manager restart, absence of the management unit, an unrelated
SSH file and retained private state. This does not exercise either legacy
transport, an OS reboot or the human trial.

## Owner enrollment and signed replies

The [owner display trial](enrollment.md#verification-limits) uses the pinned
upstream Desktop test environment. The native signer is synthetic. It checks
explicit consent, exports the displayed proof and uses the CLI to switch
profile-only to full and back on a single dedicated identity. A loopback
worker with the imported full grant produces signed events for the Mobile
test. No real owner key store, provider or production relay is involved.

For source and release systemd acceptance, `scripts/acceptance.py --tools DIR`
can copy the pinned Buzz pair into a temporary private tool directory after
checking both member digests. See the [verification workflow](../.github/workflows/verify.yml)
for the bounded commands with a delegated cgroup on disposable runners.

### Session scope and core memory

Run `scripts/acceptance_sessions.py --disposable --tools DIR` with the
verified Buzz pair under the same network isolation and limits as in
[Verify](../.github/workflows/verify.yml). Each combination gets a fresh
agent and loopback relay. The trial seeds a random core entry using
`buzz mem set`, sends two roots and a follow-up to the first, then checks
the synthetic ACP session IDs and whether the marker reached the prompt.
An explicit `buzz mem get` must still work. The adapter records only
session IDs and presence flags. This checks bridge routing and prompt
delivery without a hosted model.

### Signed reply and Mobile readback

Run `scripts/acceptance_reply.py --disposable --tools DIR --events FILE`
as an unprivileged user on an isolated Ubuntu runner with the pinned Buzz
pair in DIR. This exercises the real CLI and bridge, a temporary loopback
relay and a deterministic ACP child. It checks the signed agent profile,
denial before the harness, successful owner mention and signed reply with
the expected channel and parent. The new private FILE carries six signed
synthetic events for the next step. No model or shared relay is used.

On the same disposable runner, run
`timeout 900s bash scripts/acceptance_mobile.sh --disposable FILE`.
Provisioning fetches the pinned Flutter SDK, Buzz Mobile source and locked
dependencies. The widget trial rechecks the events with Mobile's verifier
and loads the reply through the app's in-memory test relay. It covers
thread rendering and attribution. It does not test device networking,
push notifications, a physical phone or provider behavior.

## Dedicated-account offline checks

`test_account_cli.py` drives the operator CLI through guided/scripted creation,
installed-CLI lifecycle, reconfiguration, interactive setup routing and deletion.
NSS, system tools and the system manager are synthetic. Checks include collection
outside mutation locks, remap/collision rejection at commit, reuse of owned private
tools, secret-free argv, typed target acknowledgments, retry after interrupted
publication, and uninstall refusal under both exclusive locks. A dedicated doctor
check needs no operator user manager. Same-account tests remain separate.
The suite checks rollback refusal when the previous worker cannot enforce the
selected sender policy, start refusal after interrupted policy configuration,
and rejection of a different expected public key on restore retry.

`test_pi_tools.py` covers missing, incompatible, inaccessible and unsafe
tools, command precedence, partial installs and worker impact before
consent. `test_pi_doctor.py` checks the optional `--check-access` route
with simulated sudo, systemd and account lookups. The permission probe
also runs under the real unprivileged test UID against disposable files.
It must never run those files. On a supported disposable host, follow
[the administrator steps](pi.md#prepare-once-and-check-each-account)
with compatible Node and no Pi, then with an incompatible package and
an inaccessible launcher. Repeat the check with a second existing
account on a prepared host. Verify no second install, changes to shared
files, credential entry or provider requests.

`test_accounts.py` checks binding corruption/remapping and fixed UID/argv/env.
It also rejects operator unit-source paths replaceable through untrusted ancestors.
`test_account_supervisor.py` checks effective-unit mismatches, staged publication,
typed retry journals, cgroup refusal and interrupted removal. The synthetic manager
models omitted empty hook and environment-file lists from `systemctl show --all`
on systemd 255; missing required fields and nonempty hooks still fail closed. It
also models a missing fragment that still has live or unknown process state;
retry must verify stopped state and empty cgroup before its reload or deletion.
These fixtures do not establish real systemd serialization or sudo behavior.
`test_account_target.py` executes file operations and synthetic tool scripts only
inside private scratch directories at the unprivileged test UID, with synthetic
NSS. It verifies permissions, identity/private-state retention, interrupted staging
and refusal to truncate an unrelated hardlink. `test_worker_payload.py` assembles
the worker from an actual local release zipapp, checks the exact module allowlist,
and executes its real stopped-worker entry without operator source access.

These tests do not run sudo, change real accounts/services, fetch dependencies or
contact providers/relays. A real disposable dedicated-account lifecycle and a
signed Buzz reply require separate verification. Persistent unit configuration
is not evidence of unattended reboot behavior.

## Retired key removal

The [purge tests](../tests/test_purge.py) use disposable private directories,
synthetic keys and fake managers. The dedicated cases run the exact helper
payload under the unprivileged test UID in a fixture home. No system unit,
sudo invocation or existing agent is needed. The suite verifies that
ordinary deletion preserves data, a same-named replacement still starts,
and a running service, competing claim, wrong key, stale review, unsafe
link or changed parent blocks removal. It also checks interruption, lost
acknowledgements, optional work and session selection, and repeat requests.
It models a changed hostname and device numbers between attempts. A
fresh preview must permit the same remaining files but reject a different
machine, a replacement or a change of mount during the operation.
See [the operator guide](purge.md) for the boundary of the local check.

## Dedicated worker limits

The [offline tests](../tests/test_limits.py) use synthetic cgroup v2 files,
systemd, accounts, workers and recovery receipts. They cover interrupted
unit replacement, an unavailable controller, active and inherited limits,
resource exits, adoption, worker upgrade and rollback, and Pi recovery.
They also check that failed live verification disarms a newly launched
worker, reports uncertain cleanup and leaves an existing worker alone.
The [restart tests](../tests/test_restart.py) distinguish systemd's stop
proof from a missing acknowledgement by the service account.

On a disposable systemd host with cgroup v2 and existing operator sudo,
as an unprivileged runner, run

```sh
timeout 45s /usr/bin/python3 -IB scripts/acceptance_limits.py --disposable
```

This [fixture](../scripts/acceptance_limits.py) runs only idle synthetic
payloads under the runner's UID. Transient services have private networking,
at most 96 MiB of memory, no swap, at most 25% CPU and 16 tasks each, and
a 30-second runtime cap. It checks both forms of the loaded worker and
preflight commands through real systemd, live kernel ceilings, process and
child membership, restart, a new payload under the same service name and
an unchanged sibling. One test substitutes a missing
control filename inside the fixture. It never disables a host controller,
exhausts a resource or modifies a real agent. Use the offline suite for the
operator's actual deployment and recovery transitions.

## Worker and prompt deployment

The synthetic dedicated CLI tests cover an upgrade without replacing identity,
configuration or private state, keeping a stopped service disabled, reporting
the selected and running versions, rolling back after failed startup, and
retrying after the unit file was replaced but before the manager loaded it.
They also check that an interrupted activation accepts only the staged prompt
bytes, that an interrupted upgrade requires the original worker and pins, and
that reconfiguration leaves the approved prompt selected.
`test_accounts.py` uses scratch files and synthetic root ownership to check the
fixed staging commands, comparison before publication, unit content checks,
and refusal of unsafe modes, ownership and links. The packaged worker test
feeds a synthetic credential to the actual worker archive and checks that the
adapter is given that file directly. A missing or substituted credential causes
startup refusal. Operator dependency tests check whole-directory publication and
preservation of the previous directory after failed staging.

The hosted Ubuntu test runner additionally exercises real systemd credential
delivery with a transient unit running only as the unprivileged test UID.
It checks that the packaged reader can read the synthetic credential and that
the service UID cannot make it writable. To run just that check on a disposable
systemd host with existing operator sudo authorization:

```sh
BUZZ_SERVER_TEST_SYSTEM_CREDENTIALS=1 PYTHONPATH=tests timeout 30s \
  /usr/bin/python3 -B -m unittest \
  test_worker_payload.WorkerPayloadTests.test_packaged_reader_accepts_real_systemd_credential -v
```

The [reboot results](https://github.com/j2-ms/buzz-server/issues/4#issuecomment-7202259824)
cover the released v0.3.0 system and user units on Ubuntu 24.04 and 26.04 amd64.
The new deployment switch and managed prompt selection are covered by the
focused checks above. Full deployment and reboot acceptance for those changes
requires a disposable VM with the service account and sudo already configured.

## Shared charters

Run the charter tests with the bounded offline suite. Use synthetic Git
commits and private local rules. Check approval drift, interrupted switches,
the pilot gate and offline rollback. [Signed proof tests](../tests/test_charter_proof.py)
reject stale, echoed, mismatched and incorrectly signed answers. A target's
success flag alone cannot supply evidence.

For the [loopback trial](../scripts/acceptance_charter.py), use a disposable
Ubuntu runner with only loopback, `/usr/bin/git` and the verified pinned Buzz
pair in `DIR`. Run as an unprivileged user with 1 GiB, 256 tasks and no more
than two CPUs, as in [Verify](../.github/workflows/verify.yml).

```sh
timeout 180s /usr/bin/python3 -IB scripts/acceptance_charter.py --disposable --tools DIR
```

Expect three new signed replies per agent, checked both by file and by
query through the packaged worker. The deterministic ACP fixture derives
its answer from the instructions delivered by the bridge. It must reflect
the initial shared rule, one shared Git change and the restored rule. Only
the editor gets a local exception. Both agents keep their original keys.
The trial uses synthetic dedicated accounts, managers and credential files.
It exercises the deployment adapter directly. The CLI tests cover rollout
coordination. No real model, external relay or live account administration
is involved.

## Disposable lifecycle test

Use an isolated Linux environment with Python 3.12+, OpenSSL, `dbus-daemon`, and systemd with cgroup v2. Install trusted `buzz` and `buzz-acp` binaries in `/usr/bin` or `/usr/local/bin` and run as an unprivileged user:

```sh
timeout 600s /usr/bin/python3 -B scripts/acceptance.py --disposable
```

The test installs the CLI in a temporary prefix and starts a private systemd user manager and D-Bus socket. It uses a loopback relay fixture and deterministic ACP adapter. `doctor --config` checks the explicit fixture path rather than requiring Goose on the system path. The test checks lifecycle, recovery after failed starts, reloads and manager restarts, identity retention, and fail-closed handling of unit overrides. It does not use credentials or external services. The script stops its processes and prints the retained evidence directory.

For the dedicated route, use an isolated disposable systemd host with an
existing dedicated account, an unprivileged operator and already verified pinned
tools. Authorize ordinary operator sudo in the same terminal, then run:

```sh
sudo --validate &&
timeout 180s /usr/bin/python3 -B scripts/acceptance_dedicated.py --disposable \
  --account buzz-fixture --tools /path/to/verified/tools/bin
```

The test uses the real system manager and packaged Buzz tools against a loopback
membership fixture. It checks a classified refusal, publication of the same key
after admission, a limited sequence of ambiguous failures, automatic recovery,
and operator stop. It deletes the test unit and ends the loopback server.
Desktop discovery, a reply, and a real relay's access policy require separate
tests.

## Release candidate acceptance

On a push to `main`, [Verify](../.github/workflows/verify.yml) compares
the branch tip before and after the full push. If `buzz_server/__init__.py`
changed, even before a final docs commit, it runs the
[approval check](../scripts/acceptance_review.py) on the new tip with
a read-only Actions token. An unavailable base stops the job.
For the v0.19.1 PR it also repeats the check on the v0.19.0 merge
where publication stopped.
It uses the release workflow's own review and tree checks. Look for
“Verified independent approval on the final PR commit and the matching
merged tree” in the job log before tagging. The PR replay only checks
the earlier merge. The new release still needs its own approval.
Neither check signs, publishes or creates a tag.

The [offline upgrade trial](../scripts/acceptance_upgrade.py) needs a full Git
checkout and the [staged candidate files](releasing.md#build-and-compare-offline).
Set `stage` in the current shell to the absolute directory printed by the
build. On the same disposable Linux host, run as the same unprivileged user

```bash
(ulimit -v 524288; ulimit -t 60; timeout 90s /usr/bin/python3 -IB \
  scripts/acceptance_upgrade.py --disposable --candidate "$stage")
```

The trial rebuilds v0.18.0 from its pinned commit and checks the published
CLI and installer digests. Both installers try the staged candidate in
clean homes. In two more homes, start with a stopped synthetic agent and
update offers turned off. Check the old updater for compatibility, including
a rejected download and retry. For the [recommended upgrade](releases.md#move-to-signed-releases),
run the candidate installer over v0.18.0 and check both publisher proofs
before CLI execution. Compare the launcher, preference, identity, grant,
settings and private files. Try setup help, typo recovery and licenses
with the upgraded launcher.

Only the subsequent patch release is synthetic. The installed updater must
reject changed bytes even when the supplied GitHub digest matches, then
accept the intact patch. All downloads, metadata and signature checks in
this trial use local fixtures. No service is started.

The offline unit suite builds synthetic named releases and exercises checksums,
version selection, failure preservation, locking, interactive consent, daily metadata
throttling and managed configuration. All release transport is synthetic; no GitHub requests are made.
Run the isolated systemd acceptance test serially with resource limits:

```sh
timeout 600s /usr/bin/python3 -B scripts/acceptance.py --disposable --releases
```

This mode builds local v1.0.0/v1.1.0 artifacts, checks a stable-path upgrade while
a worker runs, and checks stop/uninstall and identity-preserving reinstall.
The source-installer acceptance mode remains available without `--releases`.
These modes do not prove a fresh OS install, a public download or a live
provider reply. See the [release checklist](releasing.md#collect-evidence-for-review)
for required checks and when to run additional trials.

## Qualify a dedicated worker release

The managed amd64 combinations are Ubuntu 24.04 LTS or 26.04 LTS with the
Goose harness. The current runtime pins are Buzz desktop release 0.5.30
(`buzz` and `buzz-acp`) and Goose 1.60.2. Choose and name the OS combination
in every result. Track alternate harnesses through [issue #15](https://github.com/j2-ms/buzz-server/issues/15)
and qualify each before claiming support or a renewal path for it.

1. On a disposable VM, record the OS release, architecture, Python and systemd
   versions, git commit, CLI version and the built release's SHA-256. Give the
   pre-existing fixture accounts private homes and use explicit operator sudo.
2. Fetch the platform assets named in [the pin table in code](../buzz_server/dependencies.py).
   Compare `sha256sum` and bytes to the pinned archive metadata and compare
   the extracted binaries with `member_sha256`. Confirm the Buzz package
   version with `dpkg-deb -f ARCHIVE Version` and check `buzz --help` and
   `buzz-acp --help` from those exact extracted binaries. Verify `goose
   --version` and its `acp` and `configure` help. The pinned Buzz binaries
   do not implement a standalone `--version` flag. Record the upstream release
   tag and resolved commit for each asset. Verify a published GitHub build
   attestation with `gh attestation verify FILE --repo OWNER/REPO` where one
   exists. Report archive-integrity results and upstream provenance separately.
3. Use a network-isolated relay and a deterministic loopback model fixture.
   Record their versions or digests and fixture configuration. Create the
   dedicated agent, configure Goose, admit the identity when required and
   follow [First reply](quickstart.md#first-reply). Confirm the source and reply
   signatures, event authors, channel and reply linkage from readback. Check
   that known-silent or failed cases and a confirmed reply are distinguishable
   in status. Do not use replies from a failed-auth notice as successful model
   replies.
4. Start one agent and explicitly start and stop a second agent. Record the
   VM boot ID from `/proc/sys/kernel/random/boot_id` and both unit enablement
   states. Reboot the VM, confirm the boot ID changed, then check that the
   enabled agent became ready with its original key and can reply again. Verify
   the intentionally stopped unit stayed inactive and disabled. Record whether
   the relay/model fixture needed to be restarted after boot.
5. From an older installed CLI and deployed worker, use the ordinary CLI update
   or install a candidate into that prefix with the same state binding. Record
   the active worker before and after CLI activation. Run `buzz-server worker
   upgrade ID`, confirm the selected archive and running version, and check a
   new reply under the same key. Run `buzz-server worker rollback ID` with
   dependency downloads disabled and confirm the prior worker and a new reply.
   Check that a stopped agent stays disabled through the worker switch.
6. Exercise [provider renewal](quickstart.md#renew-provider-access) with invalid
   synthetic authorization and replacement access to the fixture. Check
   cancellation/failure separately. Exercise the [clean-host restore](recovery.md)
   on a second prepared VM. Time the restore, include the incomplete-backup
   control, and confirm the old system unit cannot send as the restored key.

For sender policy qualification, use a disposable channel with signed events
from the principal, a peer with a verified same-owner attestation on its
profile, an unrelated sender to be allowlisted, and an unlisted sender. Check
principal and sibling replies in `owner-only`, denied unrelated and unlisted
senders, and admission of only the chosen additional sender in `allowlist`.
Repeat after restart, then opt into `anyone` and check a reply in the joined
channel and continued denial of a DM from an unrelated sender. Check that each
denied sender can publish the message and that the agent is active, so a routing
or simple transport failure does not count as an author-gate result.

Report an observed reply and any limitations for the named combination. A
loopback fixture qualifies the integration under those conditions. Hosted
provider access and production relay acceptance require their own trials.

### Run the loopback model fixture

In the isolated environment, prepare a private directory and put one synthetic
API key in its `provider-token` file. From an unprivileged fixture login run
`timeout 15m python3 -B tests/fixture_openai.py --disposable --directory DIR`.
Configure the stopped Goose agent for the OpenAI-compatible base URL
`http://127.0.0.1:8765/v1`, model `fixture-model`, and the synthetic key. Use
Goose's developer shell tool with automatic approval in this disposable
account. The fixture returns a shell call containing only a fixed `buzz
messages send` invocation for the channel and parent event supplied by the
test operator. Keep every endpoint on isolated loopback, including the relay.

Send a mention using the procedure in [First reply](quickstart.md#first-reply).
As soon as the send returns, write the channel UUID and returned event ID into
`DIR/arm` on a single line separated by one space. After readback, remove
`DIR/arm` so it cannot affect another turn. The `GET /fixture` counters report
model requests, rejected authorization and issued shell calls. Compare those
counters before and after each denied sender to verify that the event did not
reach the harness. For renewal, change `provider-token` to a second synthetic
key so the old key receives HTTP 401. Enter the new value using the Goose
wizard on the stopped agent and verify a new signed reply. Save test verdicts
and artifact identifiers while keeping the private fixture files off the PR.

### v0.5.0 dedicated Goose trial

On 2026-11-28, two disposable QEMU guests ran Ubuntu 24.04.5 amd64,
kernel `6.8.0-151-generic`, Python 3.12.3 and systemd `255.4-1ubuntu8.19`.
The Ubuntu cloud image SHA-256 was
`d80fe50055e780901549d0dfab203551d79e31cb0fa9ac2b4d45efa1e8a51052`.
The relay used the membership-gated Buzz 0.3.0 image at
`sha256:e326a0d99bd0bb1e875673483b12acf1e6c578d4e61b488531c238140d9b13b3`,
source revision `75d38b6c2d5f357348288ded8c15aba15f765ea5`. The relay and
OpenAI-compatible model were isolated and reachable on guest loopback.

| Artifact | SHA-256 or upstream verification |
| --- | --- |
| v0.5.0 CLI built from `45ba2f0ba27ef3e28d76cdde1f8b9267bae17b2d` | `08c6ae279552a1b5916e2e95a8a7b86bcc36a3c071b19d836a35984461270dab` |
| v0.5.0 worker | `2f66ab05cc687aee8b5594c426cf58c27395e77412121c620eeb1c08dad17c95` |
| Locally built v0.5.1 CLI for the upgrade trial | `64d193fa957430a5625f9b30628eda10a47af101b05774b57cf0da8d40e009d4` |
| Locally built v0.5.1 worker for the upgrade trial | `cb4ffb62651e73b5c13c4f65fc41694f5a7a7f72474bc9befd057b23e6269219` |
| Buzz and Buzz ACP 0.5.30, upstream commit `dece76e7e28875b0fd24875fcb802150ef1abec0` | The amd64 archive matched its published digest. Both extracted binaries matched the repository pins. A build attestation for the `.deb` was unavailable to this trial. |
| Goose 1.60.2, upstream commit `fb55b5a6d7f5b5df96c8f817f1cde6a81880d9f1` | `goose --version` reported 1.60.2. The archive and binary matched the repository pins. The GitHub CLI verified the upstream build attestation. |

- **First reply and sender policy.** Readback verified the BIP-340 signatures,
  expected authors, channel and parent event. `owner-only` admitted the
  principal and a verified same-owner peer. `allowlist` admitted the selected
  unrelated peer after reconfiguration and restart. The unlisted peer stayed
  denied. `anyone` admitted that peer in the channel and denied its DM.
- **Diagnostics and renewal.** A synthetic credential revocation caused HTTP
  401 while systemd reported the worker active. Status showed a harness
  failure. Cancelling native setup left the unit stopped. Completing the
  native wizard with replacement authorization and explicitly starting the
  agent produced a signed reply from the same identity. A separate operator
  confirmation recorded the observed reply in status.
- **Worker switch and reboot.** Activating the v0.5.1 CLI left the v0.5.0
  worker selected. Explicit upgrade and rollback produced signed replies with
  the operator tool cache withheld and upstream downloads unreachable. A
  second, stopped agent stayed inactive through its worker upgrade. The
  kernel boot ID changed from `a9211a03…` to `b5b91676…`. After the tunnel
  reconnected, the enabled agent recovered through systemd and replied from
  the same key. The model fixture was restarted before readback. The other
  unit stayed inactive and disabled.
- **Clean-host restore.** The old unit was removed, its cgroup was empty and
  the source VM was powered off before the destination agent was enabled.
  An archive missing the declared working file failed before agent or unit
  creation. The destination account had a different UID. The restored key
  and working file matched their private manifest, and the Goose secret file
  was absent before native reauthorization. From the prepared backup through
  signed readback under the original key, recovery took 41 seconds. A
  follow-up checked the configured prompt bytes and reapplied the source
  sender policy. The previously qualified peer then received a signed reply.

These results apply to the tested Ubuntu 24.04 Goose combination. Ubuntu
26.04 lifecycle evidence from the earlier v0.3 trial is linked above.

## Installed CLI and update consent (offline)

`tests/test_update_pty.py` installs two synthetic zipapps with a local release
fixture and runs the launcher in a real terminal. It checks offline help and
version shortcuts, offer eligibility and consent, dispatch once with the exact
original arguments, and explicit updates during the daily offer throttle.
A blocked metadata response verifies that progress arrives before the response.
The tests also cover failed downloads, already-current output, and JSON and
non-TTY behavior. They do not invoke systemd or contact GitHub.
`tests/test_release.py` covers activation races, lock-free requests, installed
artifact verification, old probe no-op handling, preferences and interruption.
Run serially with the [bounded suite](../CONTRIBUTING.md#develop-and-verify). These tests
use local fixtures. Verify public downloads and live behavior separately.

## First-install bootstrap checks

`tests/test_bootstrap.py` runs the README install command with a local curl
fixture. It checks a real consent prompt and rejects HTTP errors,
timeouts and a partial transfer containing valid Python. It also uses
synthetic metadata, injected synthetic transport and an explicitly
built local zipapp. It checks stable metadata parity with the updater, size/hash/
version rejection before execution, bounded output, sanitized environments and
errors, actual offline prefix installation, custom directory binding and safe retry.
`tests/test_release.py` also checks missing-tool reporting and exact Goose-path
guidance without executing prerequisite binaries. These tests do not acquire
upstream dependencies or prove their compatibility. `tests/test_dependencies.py` covers fixed-system reuse, consent suppression,
private permissions and symlinks, pinned size/digest verification, bounded exact
tar payload selection, fixed TLS/proxy/redirect boundaries, staged failure,
partial-publication retry and managed child paths with synthetic files. Bootstrap
tests check dependency flag and terminal forwarding after verification. A
slow local release fixture exercises a piped bootstrap with a controlling TTY,
including consent and refusal for a mode-0775 bin directory, and verifies the
launcher. Entering `yes` followed by Ctrl+D must never approve a permission
change, a tools download or an update. Separate no-terminal and JSON runs preserve the unsafe mode and
return the actionable failure. The unit
suite does not download upstream assets or execute vendor tools.

`tests/test_public_transport.py` checks bootstrap/updater transport parity, fixed
initial URL construction, exact supplied browser URL matching, redirect destinations
and chain limits, verified TLS and disabled proxies, byte bounds, HTTP failures,
exclusive private files, and a process deadline that kills blocked transport.
The two-build offline install/update and terminal handoff checks execute only local
artifacts. These tests do not establish public availability or use real GitHub
transport, systemd, vendor binaries or a live model.

### Release signatures

[Publisher tests](../tests/test_publisher.py) exercise first installation and
updates with [a synthetic verifier](../tests/fixture_release.py). It checks
the arguments and evidence bindings without exercising cryptography. Cover
missing signatures, changed bytes with matching GitHub digests, moved tags,
wrong identities and commits, timeouts and partial downloads. Verify failure
before CLI execution or activation, the previous launcher, unchanged state,
the v1 streams and cleanup. [Workflow tests](../tests/test_release_workflow.py)
simulate GitHub metadata, review decisions and release commands offline.
They cannot sign or publish a release.

On a disposable Ubuntu amd64 runner with public GitHub and Sigstore access,
[check compatibility](../scripts/acceptance_publisher.py) as a non-root
user. Run this separately from the offline suite. Cosign needs more virtual
address space than the Python unit suite allows.

```sh
timeout 300s /usr/bin/python3 -IB scripts/acceptance_publisher.py --disposable
```

This verifies a public Stacksmith installer as data, never runs it and
requires rejection under the Buzz Server identity, a different revision,
another tag and changed bytes. The [offline publisher tests](../tests/test_publisher.py)
also check that the new installer refuses the original unsigned v0.18.0
release metadata before downloading or running its CLI.
Only the [approved release workflow](releasing.md#before-and-after-publication)
exercises actual Buzz Server signing and signed public installation. Report
an unaided operator trial separately from all scripted checks.

## What the tests prove

The [v0.3.0 first-use evidence](https://github.com/j2-ms/buzz-server/pull/18)
records a network-isolated trial with Buzz relay 0.3.0, Buzz Desktop 0.5.30 and
Goose 1.60.2 using a deterministic OpenAI-compatible fixture. The trial
admitted the dedicated agent's key on a membership-gated relay, confirmed its
profile, and added that same key to a channel through Desktop. The owner
mention and agent reply were read back in the original thread. Independent
verification checked signatures, authors, channel and reply linkage.

The same-account disposable lifecycle tests use a private systemd user manager,
loopback relay fixture and deterministic ACP adapter. Those tests verify
same-account lifecycle and recovery, including a manager restart. They provide
separate evidence from the membership-gated first-reply trial.

An earlier signed-reply test on disposable Ubuntu 24.04 amd64 ran the worker
directly against an isolated Buzz relay. A text-only control did not post. One
upstream model request selected Goose's shell tool, the only tool offered, and
the post-tool completion was local. Owner readback verified the agent author,
channel, original thread and signature. For a deployment, provider readiness
and a signed reply with the intended provider and relay policy require separate
verification. Mandatory owner attestation (NIP-OA) is unsupported. Verification
across logout and host reboot is tracked in
[issue #4](https://github.com/j2-ms/buzz-server/issues/4).

## Goose focused offline checks

Run shared-host checks serially with resource and time limits. For example:

```sh
(ulimit -v 524288; ulimit -t 60; timeout 60s python3 -B -m unittest discover -s tests -p test_managed.py -v)
```

Synthetic tests cover rejection of obsolete credential-file configurations with
static errors, unconfigured creation, status, identity-preserving reconfiguration,
regular restart behavior without invoking setup, runtime environment/model
exclusion, wizard argv/cwd/umask, terminal and JSON refusals, stopped-worker proof,
nonzero exits and Ctrl+C cleanup. A separate Python process probes the state
lock during interrupted child cleanup. Runtime and profile-helper checks retain
coverage that caller credentials and overrides are excluded. No test needs real
Goose settings, keys, provider requests or relays.

The disposable lifecycle script uses managed configuration throughout, verifies
unchanged identity after reconfiguration and checks an ACP initialization marker.
Run it with a private systemd user manager in an isolated environment. It bypasses
the real wizard with a deterministic ACP fixture and cannot establish Goose
credential storage behavior or a real provider response.

The Goose 1.60.2 native secret-file behavior with GOOSE_DISABLE_KEYRING=1 is an
upstream verification premise for this setup path, not a live verification by these
tests. A wizard zero exit means only setup exited. Provider selection (including
DeepSeek), credential validity, the installed Goose/buzz-acp integration and a
signed Buzz reply require separate explicitly approved live tests. Do not infer
readiness from status or inspect/output private Goose settings to prove it.

## Offline move checks

`tests/test_move.py` uses synthetic Desktop 0.5.30 registry data, a disposable
key, private files, synthetic NSS, mocked offline mount and systemd responses.
It checks preview redaction and refusal, changed inputs, retirement before
staging, expected-identity routing, configuration integrity and rollback
after deletion. For separate end-to-end evidence follow the
[move trial](move.md) on disposable systems. Record power and exclusive mount
proof, elapsed downtime, signed reply readback and a failed cutover followed
by verified destination retirement and source recovery. Offline checks
cannot verify Desktop startup, sudo, a real system manager or signed replies.

### End-to-end move fixture

On a disposable unprivileged Linux runner with verified Buzz binaries in
DIR, run `timeout 120s /usr/bin/python3 -IB scripts/acceptance_move.py --disposable --tools DIR`.
The fixture exercises both a cancellation after source shutdown and a
successful cutover. It uses real registry and target file operations and
a dedicated restore with the expected identity. A release request before
deletion must fail. After verified removal in the synthetic manager, only
the matching receipt restores the original registry. The success path checks
the profile, prompt, principal, missing Goose secret and selected work file.
It runs the real Buzz bridge, signs a synthetic owner grant, rejects an
unrelated member and verifies a signed threaded reply from the original key.

The [Ubuntu fixture run](https://github.com/j2-ms/buzz-server/actions/runs/50115141714/job/154522179033)
measured 0.3 seconds through cancelled setup and rollback and 1.0 second
through signed readback. These are fixture timings. The later adapter check
in that run failed independently. The fixture simulates physical source
exclusion, account and systemd authority, operator transfer and fresh
authorization. An actual move must include those in its downtime. No
physical exclusion, vendor sign-in or migration of modern keyring-backed
identities was demonstrated by this test.
