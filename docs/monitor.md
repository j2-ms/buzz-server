# Monitor agents after logout

Use a fresh destination to test alerts alongside your existing checks.
[Set up one heartbeat](#a-first-heartbeat), [run after logout](#running-unattended)
and [test the handover](#cutover-drill). For an existing monitor, see
[the evidence](#reading-the-evidence) and [endpoint privacy](#keep-endpoint-urls-private).

## A first heartbeat

On a **separate** monitoring host, create a new Uptime Kuma Push monitor
for this host. Give it its own token. Start with a 150-second interval
for the one-minute sender. Enable the notifications you want to test.
Keep your existing monitors, recipients and checks in place.

**Configure locally.** Run `buzz-server monitor setup` for guided setup
or use the example below to select destinations. Give the host a short
public name and an alias to each agent you want included. Paste each URL
at its **hidden prompt**. Setup saves your choices and shows a preview.
Nothing is scheduled yet.

The example selects both destinations and shares the aliases `east` and
`helper`. Omit `--webhook` for Kuma only. Add `--agent ID=ALIAS` for each
additional agent, up to 24. Use lowercase names starting with a letter,
up to 32 characters with digits, underscores or hyphens.

```sh
buzz-server monitor setup --host east --agent assistant=helper --kuma --webhook
```

**Review what will leave the host.** Check the aliases, destinations and
incident details with `buzz-server --json monitor preview` before sending.

A typical preview for an intentionally stopped same-account agent looks
like this.

```text
east  ·  Preview only · nothing sent  ·  2026-12-20 12:00:00 UTC

Host
  collector  ok           Fleet scan complete

helper
  worker     ok           Stopped by request
  login      unsupported  Automatic login diagnostics unavailable for this worker
  version    unsupported  No separately deployed worker version to compare

Kuma Push      up  no_alerts
Webhook v1     0 due
Incidents      0 open
Delivery       0 queued · 0 exhausted · 0 deferred
```

`monitor` alone shows status. `monitor preview` does a fresh read-only
[fleet scan](fleet.md) and shows the next heartbeat and due events. In
JSON, inspect `data.kuma` and `data.webhook` for the outbound payloads.
The other fields describe the local decision. New IDs and timestamps in
a preview are provisional until the actual scan. Preview never acknowledges
an alert or refreshes the heartbeat.

**Send once.** When the preview is correct, run `buzz-server monitor send`. Exit 0 includes successful reports of a down
worker. A failed delivery exits 1 with a fixed error on stderr. Check
`monitor status` for the last run, acknowledgement time and queue.
`--json` uses the normal version 1 success and error envelopes.
A webhook-only installation can be silent for a healthy month. Include
Kuma if you need to detect the loss of the sender itself.

## Running unattended

Confirm receipt in Kuma first. When you want to schedule checks, run
`buzz-server monitor enable` as your unprivileged operator. Check
`buzz-server monitor status` and verify the notification path with the
[cutover drill](#cutover-drill). A successful HTTP exchange alone cannot
verify delivery to the person on call.

`monitor enable`
checks for existing linger with `loginctl`, installs
`buzz-server.monitor.timer` and `buzz-server.monitor.service` in your
systemd user manager and schedules a first run within a few seconds.
Linger keeps that manager available across logout and boot. The command
never changes login policy. Have your administrator confirm linger and
that the home and state directories remain accessible after logout.
For a session-only trial, `monitor enable --session` allows scheduling
without proof of linger. It still enables the timer for future sessions.
Use `monitor disable` to remove it.

There is no listener, privilege elevation, update check, credential
renewal, synthetic model request or automatic worker repair. The oneshot
has a 55-second systemd timeout. A scan exceeding 12 seconds reports stale
coverage when it can. A run older than 150 seconds or in the future is
stale in local status. If the clock moves behind a recorded observation
or delivery attempt, the collector reports stale coverage. Kuma continues to get down
heartbeats. Affected events keep their IDs and retry order until the clock
catches up. Check time synchronization and keep the journal intact.
Only an independent receiver can notice silence
while the host itself is down.

If the clock was years ahead and cannot catch up, first correct the clock
and confirm that your old checks cover the gap. Disable the timer. Record
open incident IDs at the receiver and reconcile any missed notifications.
Keep a private copy of the journal. Create a fresh Push token or choose a
new host alias and run the complete `monitor setup --replace` command.
Identical settings keep the old journal. Replacing changed settings loses
queued deliveries and **old incidents will never send recovery events**.
Close them manually at the receiver and repeat the cutover drill.

## Reading the evidence

| Signal | What can trigger an incident | What a good result establishes |
| --- | --- | --- |
| Worker | Unexpected stop, unverified stop, startup or autostart uncertainty, fresh worker, relay or harness failure, unfinished configuration or recovery | Local startup or a verified intentional stop. A reply can still fail. |
| Login | A due or past [operator reminder](fleet.md), a fresh authorization failure, or an explicit report of expiry | A recent operator verification of access. No credential or provider lookup. |
| Version | The dedicated worker selected for launch differs from this CLI version | The two local version labels match. No comparison with a public release. Same-account workers have no separate selection. |
| Collector | Partial, missing or stale inventory, an ambiguous or unreadable agent, or a missing selected agent | The scan had coverage. Unsupported checks stay explicit and provider access may still be unknown. |

The collector reads the same inventory as `fleet`. A failure outside the
selection can affect overall coverage. No unselected agent ID is exported.
A local ID continues to select that name if it is reused. Review the
mapping before replacing an agent. The personal sign-in observation is
bound to the agent identity and configuration revision.

### Tell expiry from uncertainty

Run **one** command to record what your own provider check established.

| What you observed | Run |
| --- | --- |
| Provider confirmed expiry | `buzz-server monitor login assistant expired` |
| Access could not be established | `buzz-server monitor login assistant inconclusive` |
| You verified access | `buzz-server monitor login assistant verified` |
| You want to remove your previous observation | `buzz-server monitor login assistant clear` |

Only use `expired` for a confirmed expiry. A harness authorization error
and an overdue reminder have different reasons. A check ages out after
15 minutes. Inconclusive, cleared, stale and unsupported checks never
resolve a known failure. After renewal, move or clear any due reminder
with `buzz-server inference remind assistant --clear` and record
`verified` once you have checked access. The next conclusive scan can
then recover the login incident. Keep the reminder if it is still due.

## Receiver contract

The [Kuma Push route](https://github.com/louislam/uptime-kuma/blob/master/server/routers/api-router.js)
gets an HTTPS GET with `status=up` or `status=down` and one fixed reason in
`msg`. Copy the full Push URL including example query values. The sender
replaces those values. HTTP 2xx and JSON `ok: true` acknowledge a request.
Kuma can coalesce repeated pushes within a window. Check the receiver's
own history and timeout. A warning, critical observation, unknown worker
or collector, or an unresolved incident keeps the summary down. An
unsupported check alone does not trigger a page.

An HTTPS webhook receives one JSON POST per due transition. For example,
a worker going down can produce this version 1 event.

```json
{
  "schema_version": 1,
  "event": "opened",
  "host": "east",
  "agent": "helper",
  "signal": "worker",
  "status": "critical",
  "reason": "unexpected_stop",
  "observed_at": 1797768000,
  "incident_id": "7246ca25ac9e8fea8538f32fa930a740",
  "event_id": "52cdfa3eb0ec6a27721cd1f2d1386a5b"
}
```

- `agent` is null for the host collector. Times are Unix seconds. Only
  approved aliases, generated IDs and the fixed version, event, signal,
  status and [reason codes](../buzz_server/monitor_signals.py) travel
  in the body. No account names, paths, version strings, provider errors,
  prompt text, message content or keys are included.
- Webhooks are unsigned. Use a private, unguessable URL on a receiver
  you control and protect that URL like a password. A receiver requiring
  signed events cannot authenticate these messages that way.
- `opened`, `changed` and `recovered` share an incident ID. Changes to
  status or reason matter. Repeated identical checks stay quiet. A
  reminder cannot downgrade a critical login failure. An `ok` observation
  closes the incident. Deduplicate by event ID and return HTTP 2xx.
- A failed POST is eligible again after 60, 300 and 900 seconds on
  subsequent runs. Each pass attempts up to eight events, oldest due
  first and at most one per signal per agent. Each request has a
  four-second deadline, subject to OS resolver delays. The sender persists
  IDs before delivery. A crash can repeat an event after receipt.
- Each signal holds six ordered events. During overflow, one deferred
  observation keeps the latest conclusive change. Intermediate changes
  may be coalesced. Exhausted attempts release the next queued event.
  The exhausted count stays visible until a later success for that signal.
  Reconcile missed changes against the receiver and current fleet state.

## Keep endpoint URLs private

Use direct, trusted HTTPS destinations. Redirects, URL user information,
fragments and proxy forwarding are disabled. Treat the full URL as a
credential. Protect access logs at the receiver and any reverse proxy.
A URL in a shell command, transcript or issue can expose its token.
For automation use `--kuma-file FILE` and/or `--webhook-file FILE` with
one URL per private, operator-owned mode 0600 file. The CLI copies the
values at setup. Changes to the input files alone have no effect.

The operator's private state directory holds `monitor.json` with settings,
host binding and incident history, and optional `login-observations.json`.
Same-account agents share the operator's file access. Use separate
[dedicated accounts](service-accounts.md) when that matters. Keep monitoring
state out of transfers and tickets. A different Linux machine ID blocks
a copied configuration. Clones with duplicated IDs or an operator pasting
the same Push token twice can defeat this protection. Use unique machine IDs,
host aliases and tokens, and prove isolation at the receiver.

To rotate a URL, check pending events, disable the timer, run the complete
`monitor setup` command with `--replace`, preview and re-enable. Changed
settings reset the entire journal. Identical settings preserve it. Disable
the timer before uninstalling. Disabling keeps private settings, history
and sign-in observations. Retire secrets separately at the receiver.

## Cutover drill

1. Keep the old checker running against its own monitor and existing
   notification routes. Give the destination a **new** Push token and
   a distinct host alias. Copy the intended notification routing to that
   monitor without muting the old one. Confirm the independent receiver
   shows two separate check histories.
2. Exercise a failure on a disposable agent or test configuration. For
   example, put a test agent with a verified working sign-in on a due
   reminder, run `monitor send`, move the reminder into the past and
   send again. Check a down heartbeat, one opening and a material change.
   Clear the test reminder and record actual verified access. Send again
   and check recovery under the same incident ID. Confirm the intended
   recipient saw the notifications.
3. Run `buzz-server monitor disable` on the destination. Do **not** send
   manually. Wait through the receiver's interval and retries. The old
   monitor must stay up while the new one alerts on silence. If it stays
   green, check for a shared token, another sender or paused notifications.
4. Re-enable and verify recovery. Sign out and confirm at the receiver
   that heartbeats continue. For an [agent move](recover.md), keep the
   source worker fenced throughout. Only checkers overlap.
5. **Roll back** by disabling the new timer and verifying the old checks
   and notifications still work. Restore prior routing if you changed
   it. Leave the old checker available until the destination has passed
   every step. Monitoring rollback never starts an old agent.
