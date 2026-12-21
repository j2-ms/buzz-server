# Renew sign-ins one at a time

Use your private Linux operator terminal to work through upcoming
sign-ins. You choose when to stop each agent, verify access and decide
whether to bring it back online. Already started? [Find your queue](#after-a-disconnect).

The queue follows [your UTC reminders](fleet.md#plan-sign-ins-through-monday).
Set one with `buzz-server inference remind ID YYYY-MM-DD`. A date means
midnight UTC at the start of that day. The CLI never reads provider login
files to guess expiry.

## Check the window

```sh
buzz-server maintain renew preview
```

Preview is read-only. It includes overdue reminders and runs through next
Monday. Add `--through YYYY-MM-DD` to change the window. If nothing is due,
check your dates with `buzz-server fleet`. For a smaller queue, preview
specific IDs with `buzz-server maintain renew preview alice bob`. Choose
up to 128 distinct agents with a reminder in the window.

Check the IDs, service states and any deferred rows before saving a queue.

- Same-account Goose uses the agent's own home under your operator login.
  Other processes under your login share that access.
- A dedicated agent needs its own account and a versioned worker.
  [Review a worker upgrade](service-accounts.md#maintain-an-existing-agent)
  separately or use the [single-agent renewal procedure](quickstart.md#renew-provider-access) for an
  unversioned worker. Dedicated actions use ordinary operator sudo. Use the
  same account and state directory when you return.
- For [Iron](iron.md#verify-an-existing-route), renew access on the proxy host
  and verify the protected route separately. Keep direct access blocked.
- Resolve holds, recovery, shared dedicated UIDs, incomplete operations or
  unknown service state before making a new plan.

## Save the queue

Use the command shown by preview to keep the same IDs and window. To
include all reminders through next Monday, use the default selection.

```sh
buzz-server maintain renew plan
```

When reminders are due, the CLI saves a private list on this host in
deadline order. Planning leaves services alone and opens no sign-in
screen. Each eligible agent's identity, definition, reminder and verified
service state are recorded. New reminders do not join an existing queue.

## Sign in privately

Replace `PLAN` with the 20-character queue ID and `alice` with one queued
agent. Check the saved list before acting.

```sh
buzz-server maintain renew status PLAN --attention
```

Check for active work in Buzz and the harness. If busy or unsure, leave
the agent queued and choose another. The CLI cannot infer idleness from
service health. Use a private terminal with no redirects, recording or
`--json`.

**For a running agent**, `--idle` authorizes stopping and disabling the
service so sign-in can begin. For an agent that was already stopped,
omit `--idle`.

```sh
buzz-server maintain renew resume PLAN alice --idle
```

The CLI checks the stopped service and empty cgroup before opening the
native setup screen. Sign in there and follow the provider's guidance to
check access. In Pi use `/login`, `/model` and `/quit`. In Goose choose
**Configure Providers** and complete the provider's sign-in. Exit setup.
The agent stays stopped and the old reminder stays in place.

## Confirm access and choose whether to restart

A zero exit only means setup finished. Confirm **only after** checking
that setup has ended and provider access works. If you cannot verify
access, [defer the item](#after-a-disconnect).

Decide whether to restart **before** running `confirm`. The command below
leaves the agent stopped. Replace `YYYY-MM-DD` with a new future UTC date
or replace `--next YYYY-MM-DD` with `--clear` to remove the reminder.
If this queue stopped a running agent, setup exited normally and a restart
is safe, add `--restart --idle` to the same command to restore service.

```sh
buzz-server maintain renew confirm PLAN alice --verified --next YYYY-MM-DD
```

Confirmation closes the item. A service stopped before the plan stays stopped.
Another operator stop, even on an inactive service, cancels the queue's
permission to restart. Use reminder-only confirmation to respect that stop.
After a restart, check [a fresh Buzz reply](quickstart.md#first-reply)
under the same agent key. Repeat the status check for the next agent.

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
alone. The deferred row can still appear under `--attention` while the
old reminder remains. The CLI has no copy of the credentials to restore.
