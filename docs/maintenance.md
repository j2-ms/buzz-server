# Upgrade workers one agent at a time

Try a new worker on one running dedicated agent. Check its reply, then
move to the next agent when it can safely restart. In this example Alice
is the pilot and Bob follows. Use your own IDs and the unprivileged
operator login that manages them on this host.

Already have a plan? [Check its status](#reconnect-or-undo) before
continuing. For expiring credentials use the [private sign-in queue](renew.md)
first. Keep the state directory private. No provider tokens or prompts
belong on the command line.

## Find a safe first change

```sh
buzz-server fleet --attention
buzz-server maintain preview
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

Agents marked `current` need no switch. A batch needs dedicated agents with
versioned workers, known tool pins and verified runtime state. Same-account
workers follow the CLI. For a legacy worker, review the [single-agent
procedure](service-accounts.md#maintain-an-existing-agent). Experimental
runtimes, holds, missing rollback files, ambiguous accounts, interrupted
changes, overdue running agents and recent failures can defer a member.
Check `buzz-server fleet ID` and `buzz-server status ID`. Never fix a
deferral by changing a protected agent to direct access.

## Save the reviewed selection

Preview just the agents you want to upgrade together.

```sh
buzz-server maintain preview alice bob
```

Compare each account, public key, prior state and proposed worker. A plan
can include up to 64 distinct eligible IDs. Pick **one running pilot**.
The rest follow in ID order. Deliberately stopped agents stay disabled
and stopped. If all selected agents are stopped, planning is refused.

### Protected agents

If any selected agent requires Iron, pick a **running protected pilot**.
Check [Iron traffic](iron.md#verify-an-existing-route) for each running
protected agent before planning. If an agent was deferred because
traffic was unverified, confirm the evidence and preview again.
Confirm the separately qualified Iron version, destination, CA, allowlist
and enforced egress with the gateway operator. Only then include the
preview's `--iron-compatible CODE` in the plan command. This second code
binds the qualified Iron version, routes and host runtime. It does not
probe the gateway's installed version, install it or edit policy.

### Save the plan

Copy the command from your preview after checking the IDs. The following
example is for two unprotected agents. Replace `CODE` with the exact
worker approval code. If you change the selection, preview it again.

```sh
buzz-server maintain plan alice bob --pilot alice --approve CODE
```

Planning saves a private receipt on this host without sudo or service
changes. Replace `PLAN` below with the 20-character ID it prints.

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

**If the test failed**, record the failure with
`buzz-server maintain verify PLAN alice --failed INVOCATION` using the
invocation ID shown in status. This blocks further upgrades. Investigate
the cause and [roll back](#restore-the-previous-workers). If evidence is
missing, leave the check pending.

**For Iron only**, match the test request to fresh gateway audit evidence.
After checking the route and policy, record traffic for the exact
`INVOCATION` shown in plan status.

```sh
buzz-server iron verify alice --confirm INVOCATION
```

**After a successful reply**, record it for that running invocation.
Copy `INVOCATION` from plan status. If the service restarted, check
status again. A stale token cannot establish a pass.

```sh
buzz-server maintain verify PLAN alice --confirm INVOCATION
```

### Continue to the next agent

Check that Alice's reply is confirmed. Wait for Bob's active turns to
finish before authorizing his restart.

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

Find the plan ID with `buzz-server maintain status`. Check outstanding
work on the original host, using the same login and state directory.

```sh
buzz-server maintain status PLAN --attention
```

Follow the next step shown by status. Even an automatic restart of an
untouched agent changes its invocation and blocks the upgrade. Inspect the change,
then prepare a new plan for remaining targets or roll back the original.
Keep the original CLI available for an interrupted upgrade.

| What you see | What to do |
| --- | --- |
| Untouched | No switch attempted. Check active turns before authorizing the next restart. |
| Applying or reverting | Check for a failed or interrupted switch. A selected unit can still have unknown readiness. Resume in the recorded direction. |
| Changed or unknown | Recheck the agent, service, rollback files and account. A changed invocation invalidates the old proof. |
| Reply pending | Check a new reply and, if protected, its gateway traffic. |
| Restored with a check pending or failed | The earlier selection and service state have been checked. Rollback pauses before the next member until the running pilot or protected worker passes. If Iron is down, follow the stopped-service procedure below. |

### Continue in the recorded direction

Resume checks approval for forward changes, the worker build, agent
identities and actual selection. It never adds agents. The CLI records
the intended switch before changing a service. If the manager already
started the new worker, resume checks it without repeating the start.
If status calls for Bob next, check his active turns again before using
`--idle bob`.

```sh
buzz-server maintain resume PLAN --idle bob
```

### Restore the previous workers

To withdraw approval without undoing installed changes, use
`buzz-server maintain revoke PLAN`. This cancels an untouched plan
and prevents further upgrades in a partially applied one.

**Rollback commits the plan to restoring attempted changes in reverse
order.** It can immediately restore stopped agents. Use it only when
you want to undo those changes. After this, `resume` continues rollback.

```sh
buzz-server maintain rollback PLAN
buzz-server maintain status PLAN --attention
```

Follow the displayed `rollback PLAN --idle ID` command only after checking
that a restart is safe. The previous selection comes from retained,
verified local files. No download or forward approval is needed. Rollback
respects later deliberate stops and leaves untouched agents alone.

**Rollback pauses after each restored running protected worker and the
running pilot.** Even if you supplied several `--idle` flags, the next
member stays on the candidate until the restored worker passes its checks.
Check a fresh reply and, for Iron, the gateway audit for the restored
invocation. Record each with the commands shown by status. A failed check
keeps rollback paused. After correcting the cause, verify again and repeat
rollback with fresh idle confirmation for the next agent.

### Restore with a gateway outage

Keep egress restricted. Never attest to traffic you cannot verify. You can
wait for the gateway operator to restore service. If the incident requires
returning to the earlier bundles while offline, first check for active
turns and decide whether the affected services can stay **stopped**.

For example, Bob is restored but cannot reach Iron. Alice is still on the
candidate. Once Bob is safe to stop, use the ordinary operator stop and
inspect his status.

```sh
buzz-server stop bob
buzz-server status bob
```

Confirm Bob is stopped. When Alice can safely stop, do the same for her.

```sh
buzz-server stop alice
buzz-server status alice
```

Continue only after verifying both stops. If either is uncertain,
investigate first.

```sh
buzz-server maintain rollback PLAN --idle alice
buzz-server maintain status PLAN --attention
```

The plan checks Bob's restored files and deliberate stop before proceeding.
It still requires Alice's idle confirmation because she was running when
planned. The verified stop takes precedence and Alice stays stopped. A
stopped service has no live traffic or reply proof. Keep it offline until
the gateway and route are safe. After a separate deliberate start, verify
fresh traffic and a threaded reply for each agent. If the stop or the
restored selection cannot be verified, investigate before continuing.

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
