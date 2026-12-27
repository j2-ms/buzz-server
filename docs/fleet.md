# Check the fleet before you sign off

To act on this inventory, [work through sign-ins](renew.md) or
[preview worker upgrades](maintenance.md). Each workflow keeps a private
receipt so you can reconnect without repeating a service change.

Run `buzz-server` from your usual operator login for a short local
overview. It points to interrupted setups, current reply checks and the
next action for agents needing attention. On a complete scan, choose
**See all agents** with `buzz-server list` to find an agent by ID. If
coverage is incomplete, use `buzz-server fleet` to see the readable entries
and check the gaps before creating another identity.

A deliberate stop is a normal state. **Saved and stopped** during setup
means you can continue where you left off with `buzz-server setup ID`.
Use `buzz-server setup` to add another agent with a new ID and
dedicated account. If output is redirected, the bare command prints the
version for compatibility.

To see the whole host, narrow the report to alerts or inspect one
agent, use the following commands. Replace `assistant` with your agent ID.

```sh
buzz-server fleet
buzz-server fleet --attention
buzz-server fleet assistant
```

Add `--verbose` to the overview or fleet command for details about each
agent. Use `buzz-server list --verbose` for all the public keys.
For one agent, `buzz-server status assistant` distinguishes the configured
prompt from an approved copy. When the setup copy is active, you can
match the revision and see whether you typed the instructions or selected
a file. The CLI keeps the text and directory private.

The overview, fleet, list and status read local records and systemd. They skip update offers,
sudo, target logins, private provider settings, relay traffic and model
requests. The overview and fleet report flag gaps and still show readable
neighbors. Check **Coverage incomplete** before relying on the totals.
`list` requires a complete inventory.
The scan covers this operator's state directory. Other installations,
deleted agents and services outside Buzz Server are outside its scope.
Terminal headings and results use color and symbols when supported. Set
`NO_COLOR=1` for plain output. `TERM=dumb`, pipes, logs and JSON keep the
words without terminal styling.

To verify a new thread, run [`buzz-server check assistant`](first-reply.md).
Choosing **c** uses sudo to read the mention and reply from the relay
as the agent. Sending a test mention in Buzz may use model credits.
A concurrent start, stop or configuration change can span a scan. Run it
again after the change settles.

## Decide what needs attention

The overview and fleet report use the same counts. **Now** covers urgent
failures. **Check** covers unresolved questions, including an approved
setup interrupted before installation finished. **Soon** marks upcoming
login reminders. A pending reply check leaves these service counts intact.

For **Recovery in progress**, use `buzz-server recover status ID` on that
host. [Recovery](recover.md) keeps autostart off during the reply trial.
An ordinary release or start stays blocked until recovery finishes.

| Group | What to check |
| --- | --- |
| Act now | An unexpected stop, a requested stop with a service or autostart still present, a recent worker, relay or harness failure, or a past login reminder for an agent meant to run. |
| Check | Missing evidence of service readiness or stop, a transition, an interrupted change, a shared dedicated UID or an unreadable record. Inspect before acting. |
| Plan ahead | A login reminder for an agent meant to run falls within the window. |
| Running | Local startup observed. Check the separate reply and relay evidence before assuming anyone can reach the agent. |
| Stopped | The unit is inactive or failed, the main PID is clear, the service cgroup is empty and autostart is off. Individual entries distinguish **Stopped by request**, setup waiting for approval to start, and a hold. |

`--attention` keeps the first three groups and the full counts. Use
`buzz-server status assistant` for further startup and recovery advice.
A stale observation describes the past. Unknown means evidence is missing.
Neither alone indicates failure. A fresh authorization error doesn't tell
you whether a login expired.

### Block restarts for one agent

Use `buzz-server stop assistant` for an ordinary stop. To keep the agent
out of service while you investigate, use a hold.

```sh
buzz-server hold assistant
buzz-server fleet assistant
```

The hold removes the managed systemd unit and checks that the service
is absent and no processes remain in its cgroup. Managed starts and
changes stay blocked. The account, private files, keys, external access
and sign-ins remain. Check other processes, revoke external access and
handle account restrictions separately as needed. A hold only covers the
managed service.

Run `buzz-server release assistant` to restore the service **stopped**
with autostart disabled. Start explicitly when ready. Dedicated service
changes use operator sudo. If interrupted, check `buzz-server status assistant`
and retry the interrupted hold or release before relying on it.
Release also disables stale enablement links. If the service file went
missing while a worker was still active, inspect the service locally and
establish its ownership before stopping it. The CLI cannot authorize a
stop based only on a unit name. Retry the hold after a verified stop.
For a dedicated unit the CLI accepts only the expected system manager
states (`enabled`, `disabled` or `static`). Unexpected overrides or
runtime-only enablement require administrator inspection before retrying.

### Plan sign-ins through Monday

If your provider tells you when a login needs renewal, save a reminder
for the next scan. A date alone means midnight UTC at the start of that day.
You can enter a past date to flag a missed renewal. A past reminder appears
under **Act now** if the agent was meant to run, even if the service check
failed. When the agent's requested state is unreadable, the reminder stays
with that entry under **Check**. After renewing, change the date or clear it.

```sh
buzz-server inference remind assistant 2027-02-01T09:00:00Z
buzz-server fleet --attention
buzz-server inference remind assistant --clear
```

This edits the operator's local reminders only. It never schedules a job,
changes the worker or accesses provider settings. You can also supply a
private JSON file you own (mode 0600, up to 128 KiB). Use agent IDs and
UTC timestamps only. Leave out tokens, account details and prompts.

```json
{
  "assistant": "2027-02-01T09:00:00Z",
  "editor": "2027-02-03T18:30:00Z"
}
```

Save it as `login-deadlines.json` inside the state directory (normally
`~/.local/share/buzz-server`) to include it automatically. To use another
file for one scan, pass `--deadlines`.

```sh
buzz-server fleet --attention
buzz-server fleet --through 2027-02-04
buzz-server fleet --deadlines ~/buzz-logins.json
```

The default window ends at the end of the next Monday in UTC. On Monday
it covers the following Monday too. Use `--through YYYY-MM-DD` for today
or any later UTC day. A later reminder stays visible in the full scan.
Stopped agents retain their reminders without prompting a restart. Revise
the file after renewal. Omitted dates stay
unknown. Invalid entries trigger a coverage warning. A duplicate key or
unreadable file invalidates the whole reminder list.

These reminders come from the operator. The scan never checks the login
with the provider. Confirm the need for renewal first. For agents using
[Iron](iron.md), manage provider access on the proxy host. Otherwise
follow the [stopped-agent setup procedure](quickstart.md#renew-provider-access).

## Check what the evidence means

- **Worker and relay.** For dedicated workers the CLI uses the same bounded
  service observations as `status`. Events older than 15 minutes or from
  an inactive worker are historical. A quiet connection can go stale.
  Same-account workers report local startup via their readiness marker.
  Detailed relay and reply observations are unavailable there.
- **Reply.** [Check a new thread](first-reply.md) to verify both signatures
  and the reply in context. If you could only confirm it by sight, you can
  record that observation with `buzz-server diagnostics confirm-reply assistant`.
  Skip this manual step after a signed check. A changed worker invocation
  or configuration revision makes the evidence historical. Use
  `buzz-server fleet --verbose` to see previous observations. **Current
  check unfinished** means to resume the existing check with
  `buzz-server check assistant`. If you already sent the mention, press
  **c** without sending it again. A fleet scan never sends a test.
- **Versions.** A [dedicated deployment](service-accounts.md#maintain-an-existing-agent)
  can record a selected worker, a running worker and bundled Buzz and Goose
  versions. Original unversioned workers stay unknown. The same-account
  launcher follows the CLI installation. Its active process can predate an
  update. External tools such as Pi are managed on the host. A scan doesn't
  execute them or infer their versions from the CLI.
- **Access.** Same-account agents share the operator's login. A dedicated
  account separates UIDs but shares access with other processes under that
  UID. The scan can spot multiple visible bindings to the same UID. It
  cannot prove exclusive account use, file or network isolation, or
  provider-side revocation. Pi's configured permissions describe the
  unattended grant. Native extensions and the live tool set are outside
  the scan.

## Read the report from a script

```sh
buzz-server --json fleet
buzz-server --json fleet assistant
```

The version 1 envelope uses operation `fleet`. A completed scan exits
zero with one object on stdout, including when it found problems. Check
`data.complete`, `data.warnings` and `data.summary` before processing
`data.agents`. A fatal input or state error exits nonzero and sends the
error object to stderr. Timestamps are Unix seconds, except the inclusive
UTC date `through`.

Use `fleet` to check coverage on an unfamiliar host. Use `buzz-server --json list`
when your script needs a complete list. If it can't provide one, it exits
with status 1 and sends a single error to stderr. Treat empty stdout as a
failed check when the exit status is nonzero.

| Error | What to do |
| --- | --- |
| `state_missing` | Check your login and state directory. Inspection leaves the missing directory untouched. |
| `inventory_incomplete` | Run `buzz-server fleet` to find the records that need attention. |
| `account_incomplete` | Check `buzz-server fleet` and resume the interrupted operation for that agent. |
| `state_busy` | A change is in progress. Retry the inspection after it finishes. |

### Fields in a fleet report

- `summary` counts `now`, `check`, `soon`, `running` and `stopped` before
  `--attention` filtering. Selecting an ID scopes the counts to that ID.
- Each agent has an `id`, `scope` (`system` or `user`), `priority`, `reasons`
  and an `error` code or null. `desired`, `service`, `autostart` and
  `runtime_started` are separate signals. Unavailable values can be null.
- `diagnostics` separates `worker`, `relay`, `harness` and `reply`. Check
  `outcome`, `observed_at` and `stale` together. `login` includes a
  `source` of `operator` or `unknown`, a `deadline` and a `status` of
  `past`, `due`, `later` or `unknown`.
- `versions`, `worker_owner` and `harness_owner` distinguish deployment,
  CLI and external management. `uid`, `shared_uid`, `tool_permissions`
  and `iron` describe observable access. A verified hold is included
  in `hold`. Treat this report as local operator data.
