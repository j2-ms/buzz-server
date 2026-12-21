# Renew sign-ins one at a time

Use your own Linux operator terminal. The queue follows the UTC reminders
you set with `buzz-server inference remind ID YYYY-MM-DD`. A reminder says
when **you** want to check access. The CLI never reads the provider's login
files to guess expiry.

## Check the window

```sh
buzz-server maintain renew preview
buzz-server maintain renew plan
buzz-server maintain renew status
```

The default window includes overdue reminders and runs through next Monday.
Add `--through YYYY-MM-DD` to change it. For a smaller queue, use the same
selection in both steps, for example `preview alice bob` and `plan alice bob`.
Use up to 128 distinct agents with a reminder in that window.

Preview is read-only. Plan saves a private, host-bound list ordered by deadline
without changing services or opening a sign-in screen. The list pins each
eligible agent's identity, definition, reminder and verified service state.
A later reminder does not join an existing queue. Check any deferred rows
separately.

- Same-account Goose uses the agent's own home under your operator login.
  Other processes under your login share that access.
- A dedicated agent needs its own account and a versioned worker.
  [Review a worker upgrade](service-accounts.md#maintain-an-existing-agent)
  separately or use the [single-agent renewal procedure](quickstart.md#renew-provider-access) for an
  unversioned worker. Dedicated actions use ordinary operator sudo. Use the
  same account and state directory when you return.
- For Iron, renew access on the proxy host and verify the protected route
  separately. Do not sign in directly or relax egress restrictions.
- Resolve holds, recovery, shared dedicated UIDs, incomplete operations or
  unknown service state before making a new plan.

## Sign in privately

Replace `PLAN` with the 20-character queue ID and `alice` with one queued
agent. Check for active work in Buzz and the harness. If busy or unsure,
leave the agent queued and choose another. The CLI cannot infer idleness
from service health.

```sh
buzz-server maintain renew status PLAN --attention
buzz-server maintain renew resume PLAN alice --idle
```

For a running agent, `--idle` authorizes stopping and disabling the service.
For an already stopped agent, omit it. The CLI checks the stopped service
and empty cgroup before opening the native setup screen. Use a private
terminal with no redirects, screen recording or `--json`. Sign in there,
follow the provider's guidance to check access, then exit setup. In Pi, use
`/login`, `/model` and `/quit`. The agent stays stopped. The old reminder
remains in place.

A zero exit only means setup finished. Once you have independently verified
access and confirmed the setup process has ended, record that decision.
Replace `YYYY-MM-DD` with a future date, or use `--clear` instead of
`--next YYYY-MM-DD` to remove the reminder.

```sh
buzz-server maintain renew confirm PLAN alice --verified --next YYYY-MM-DD
```

That command leaves the service stopped. To restore a previously running
service in the same confirmation, first check it is safe to restart, then
add `--restart --idle`. A service stopped before the plan stays stopped.
Another operator stop, even on an inactive service, cancels the queue's
permission to restart. Use reminder-only confirmation to respect that stop.
Provider access and [a fresh Buzz reply](quickstart.md#first-reply) are
separate checks. Neither a native exit nor worker readiness proves a reply.

## After a disconnect

Use `buzz-server maintain renew status` to find the queue, then
`buzz-server maintain renew status PLAN --attention` to see what remains.
You can use `--json` before `maintain` to inspect the queue privately in a
script. Only one agent can be in progress in a queue. An unresolved attempt
also blocks another renewal queue or a batch worker upgrade for that agent.

| Last step | Safe next action |
| --- | --- |
| Queued | Recheck work in progress, then choose one agent with `resume`. |
| Stopping | Check `buzz-server status ID`. Resolve an incomplete stop with `buzz-server stop ID`. Resume only when safe. A stop with lost acknowledgment does not grant restart permission. |
| Setup outcome unknown or failed | Check whether a native session is still open. The CLI never retries this screen from that receipt. Verify access independently before reminder-only confirmation. |
| Setup exited | Verify the new access. Confirm or defer this agent. |
| Starting or saving reminder | Inspect the service first. Use `resume PLAN ID` to reconcile a successful effect. The CLI never retries a pending start. |
| Changed or unavailable | Check the current identity, account, reminder and service. Resolve the discrepancy before any further changes. |

To set an unresolved sign-in aside, finish any open native session and
inspect what it changed. Use `buzz-server maintain renew defer PLAN ID`.
This is also available during an interrupted stop or start. Check the
actual service state first because the manager may have acted already.
This closes the item for this queue and leaves its service and reminder
alone. The CLI has no copy of the credentials to restore.
