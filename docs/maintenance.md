# Upgrade workers one agent at a time

Start in the unprivileged operator login that manages the agents on this
host. For expiring credentials use the [private sign-in queue](renew.md)
first. A worker change needs no provider tokens or prompts on the command
line. Keep the state directory private.

## Find a safe first change

```sh
buzz-server fleet --attention
buzz-server maintain preview
buzz-server maintain preview alice bob
```

Preview reads the local inventory, checks worker and rollback files and
shows who would restart. It does not save a plan, request sudo, install
anything or send a message. Hashing large binaries may take time. The
candidate comes from **this installed CLI**. Check the release and
[qualification](qualification.md) before approving it.

| Preview group | What can change |
| --- | --- |
| Managed worker | The dedicated worker archive and pinned Buzz and Goose binaries. The CLI stages a separate root-owned slot per service and retains the active bundle for rollback. |
| Host Pi | Pi, pi-acp and Node stay under host administration. The plan checks and pins their versions and entry points. Coordinate shared runtime changes separately. |
| External Iron | Members share a configured route. The CLI knows the qualified version. It cannot observe the deployed gateway version. Only the proxy operator changes the gateway or its rules. |

Current members need no switch. A batch needs dedicated agents with
versioned workers, known tool pins and verified runtime state. Same-account
workers follow the CLI. For a legacy worker, review the [single-agent
procedure](service-accounts.md#maintain-an-existing-agent). Experimental
runtimes, holds, missing rollback files, ambiguous accounts, interrupted
changes, overdue running agents and recent failures can defer a member.
Check `buzz-server fleet ID` and `buzz-server status ID`. Never fix a
deferral by changing a protected agent to direct access.

## Save the reviewed selection

Compare the account, public key, prior state and proposed worker for each
member. Copy the command from the preview only after checking the IDs.
Use a fresh preview for a smaller selection. Replace the example names and
`CODE` with your selection and its exact approval code.

```sh
buzz-server maintain plan alice bob --pilot alice --approve CODE
```

A plan names up to 64 distinct eligible IDs. Pick **one running pilot**.
The remaining members follow in ID order. A worker stopped on purpose can
join the plan and stays disabled and stopped. An all-stopped selection has
no running pilot. Planning saves a private host-bound receipt without sudo
or service changes. Keep its 20-character ID in place of `PLAN` below.

### Protected agents

Include a running protected pilot if any member requires Iron. Check
[Iron traffic](iron.md) for each running protected agent before planning.
Confirm the separately qualified Iron version, destination, CA, allowlist
and enforced egress with the gateway operator. Only then include the
preview's `--iron-compatible CODE` in the plan command. This second code
binds the qualified Iron version, routes and host runtime. It does not
probe the gateway's installed version, install it or edit policy.

## Pilot, check a reply and continue

The CLI cannot tell whether a turn has finished. Check Buzz and the
harness first. If work is active or uncertain, wait. When Alice may
restart, run the pilot.

```sh
buzz-server maintain pilot PLAN --idle alice
buzz-server maintain status PLAN
```

The CLI checks operator sudo, the account, configuration, rollback files
and approval again around staging. Local pins are reused when available.
Staging can fetch pinned upstream packages. The worker starts under the
dedicated UID. A ready worker still needs a [fresh threaded reply](quickstart.md#first-reply)
under the public key shown. Use an authorized test channel and sender.
Check the actual reply and thread independently. The CLI records **your
confirmation** bound to the exact running invocation. It does not read a
channel, validate the message itself or make a model call.

For a protected worker, check fresh gateway audit evidence for the test
request before recording the reply. Replace `INVOCATION` with the token
from this check. Omit the first command for an unprotected worker.

```sh
buzz-server iron verify alice --confirm INVOCATION
buzz-server maintain verify PLAN alice --confirm INVOCATION
```

If the test failed, use `buzz-server maintain verify PLAN alice --failed INVOCATION`
instead. That blocks expansion. Check the failure and roll back. A stale
token cannot establish a pass. An unverified pilot blocks every peer.

After a successful pilot, check Bob's active turns before authorizing
his restart.

```sh
buzz-server maintain apply PLAN --idle bob
buzz-server maintain status PLAN --attention
```

Each running agent requires its own `--idle ID` for this invocation only.
Repeat the option for additional agents only if every listed agent may
restart now. The CLI pauses at the first missing consent or outstanding
protected check. A single command may switch subsequent stopped agents.
Check each running protected member as for the pilot. For ordinary
non-pilot members the receipt distinguishes verified installation and
local readiness from an unknown reply. You can also record a check for
these running members. Check stopped agents' behavior when you deliberately
start them later.

## Reconnect or undo

```sh
buzz-server maintain status
buzz-server maintain status PLAN --attention
buzz-server maintain resume PLAN --idle bob
```

First read the status and follow its next step. Resume checks the same
host, operator, state directory, approval, worker build, agent identities
and actual selection. It never adds a new fleet member. A switch records
intent before changing a service. If the manager already started the new
worker, resume checks that invocation without starting it again. When a
change cannot be reconciled, inspect the service before retrying. Keep the
original CLI available for an interrupted upgrade.

| What you see | What to do |
| --- | --- |
| Untouched | No switch attempted. Check active turns before authorizing the next restart. |
| Applying or reverting | Check for a failed or interrupted switch. A selected unit can still have unknown readiness. Resume in the recorded direction. |
| Changed or unknown | Recheck the agent, service, rollback files and account. A changed invocation invalidates the old proof. |
| Reply pending | Check a new reply and, if protected, its gateway traffic. |
| Restored | The earlier selection and service state have been checked. Finish any outstanding reply and Iron checks. |

Withdraw approval with `buzz-server maintain revoke PLAN`. This cancels
an untouched plan and prevents further upgrades in a partially applied
one. Revocation leaves already installed changes in place. To undo
attempted changes in reverse order, run

```sh
buzz-server maintain rollback PLAN
buzz-server maintain status PLAN --attention
```

Rollback immediately records the direction. It can restore stopped agents
without asking. Follow the displayed `rollback PLAN --idle ID` command
after checking that a restart is safe. Resume now continues rollback only.
The previous selection comes from retained, verified local files. No
download or forward approval is needed. Rollback respects later deliberate
stops and leaves untouched agents alone. Recheck any restored pilot and
protected running workers under their new invocations. Keep traffic
restricted on failure. Investigate the gateway and route separately.

## Automation and evidence

Use `buzz-server --json maintain status PLAN --attention` for the version 1
envelope. Success goes to stdout. Errors go to stderr with a nonzero exit.
A successful command can report a safe pause. Inspect `state`,
`outstanding` and each agent's `step`, `failure`, `installation`, `service`,
`reply` and `iron` separately. Use the unfiltered report for untouched
agents after rollback. Public keys and invocation IDs are operational
data. Keep receipts private. Never automate a confirmation from the
presence of a suggested command, a running PID or an exit code.

See the [protected pilot trial](testing.md#protected-worker-maintenance)
for the exact test boundary, including what is simulated.
