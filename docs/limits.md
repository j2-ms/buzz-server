# Limit one dedicated worker and its children

Set a ceiling on memory, swap, CPU time or the number of tasks the
worker may use. The limits cover its whole system service, including
the harness and any helpers it starts inside the same cgroup. Choose
values with the host administrator. Other agents keep their own settings.

## Before the first start

Use an existing [dedicated Linux account](service-accounts.md#dedicated-account).
Choose the point in your workflow where the service is installed and stopped.

| Workflow | When to set limits | Afterward |
| --- | --- | --- |
| [Guided setup](setup.md) | Press Enter to leave the saved agent stopped before starting it. | Resume with `buzz-server setup scout`. |
| [Create](service-accounts.md#create-and-check-the-stopped-service) | After `create`, before you start the worker. | Finish provider setup and check admission. |
| [Adopt](adopt.md) | After `adopt stage` reports `staged`, before the first trial. | Follow `buzz-server adopt status scout`. Keep the original offline during the trial. |

Substitute your agent ID for `scout`. Here is one example budget.

```sh
buzz-server limits set scout --memory 1G --swap 0 --cpu 75 --tasks 64
```

This uses [operator sudo](service-accounts.md#operator-sudo) to replace
the managed service definition. It leaves the worker stopped with automatic
starts disabled. No account, identity, instructions, model or access rules
change. An older service with unbounded startup retries needs a
[worker upgrade](service-accounts.md#upgrade-one-worker) first.

| Option | Meaning |
| --- | --- |
| `--memory 1G` | One GiB for the service. Use a whole number followed by `M` or `MiB` for mebibytes, `G` or `GiB` for gibibytes. |
| `--swap 0` | No swap. Use the same size units as memory to allow a separate amount of swap. |
| `--cpu 75` | Up to 75% of one CPU across all tasks. Integers from 1 to 10000. For example, `150` allows one and a half CPUs. |
| `--tasks 64` | Up to 64 tasks, counting processes and individual threads. Integers from 1 to 4194304. |

Small limits can prevent startup, delay replies or interrupt work. CPU
quotas throttle work. Memory pressure may trigger an out-of-memory kill.
The task limit can prevent a tool from creating a new thread or process.
Allow headroom for the worker, runtime and tools together.

## Check what is active

```sh
buzz-server limits show scout
```

This check is local and read-only. It needs no sudo. **Requested** shows
what you selected. `default` leaves the host's setting in place. While
stopped, there are no live limits to confirm. After your next approved
start, run the same command again to compare **Effective** ceilings.

```text
scout · active

        Requested    Effective
Memory  1 GiB        1 GiB
Swap    0            0
CPU     75%          75%
Tasks   64           64

Requested limits verified for the worker and its children.
```

The service can inherit tighter ceilings from a parent cgroup. Siblings
share that parent's allowance. The amount available now can be lower.
Use `--verbose` for the service's own cgroup values. `no cap` means no
finite ceiling was observed for that control. `unknown` means the evidence
was unavailable or inconsistent.

### If the limits cannot be verified

When the CLI starts a new worker, it checks the live ceilings before
reporting success. If a required value differs, is missing or cannot be
confirmed, the CLI asks systemd to disable automatic starts and stop the
service. This also applies to `restart` and to adoption and recovery trials.
The command still fails with `limits_unverified`. It keeps the saved limits.

* **Stop confirmed and automatic starts off** means the CLI also checked
  that the service has no processes left. If the saved stopped state was
  not confirmed, repeat `buzz-server stop scout` to finish recording it.
* **Stop or automatic starts uncertain** means the worker could still
  run or come back at boot. Run `buzz-server status scout --verbose` and
  `buzz-server stop scout`. Ask the host administrator for help if the
  service changed or you cannot confirm the stop.
* **Already running** workers stay under operator control. Read-only
  checks and a repeated `start` do not stop an existing worker on a
  failed check. If limits differ or are unknown, stop it explicitly.

Keep the worker stopped while the administrator checks cgroup v2,
controller availability and host pressure. Review `buzz-server limits
show scout` before another start. For a trial, keep other copies offline
and follow `buzz-server adopt status scout` or `buzz-server recover
status scout` before trying again. A failed process alone cannot
identify the cause.

[Fleet](fleet.md) flags a requested ceiling it cannot confirm. Monitoring
uses the `resource_limits` reason without sending the budget values.
Maintenance sets that agent aside until the limits can be confirmed.

## Change or remove one limit

Wait for work to finish. For an existing running agent outside adoption
or recovery, stop it before changing the service. This example raises
memory, returns CPU to its host default and keeps the swap and task limits.

```sh
buzz-server stop scout &&
buzz-server limits set scout --memory 2G --cpu default
```

Check the saved values. When you are ready to enable automatic starts again,
run

```sh
buzz-server start scout &&
buzz-server limits show scout
```

**Interrupted during the change?** Check `buzz-server limits show scout`.
If it shows a pending request, review it and finish the same change.

```sh
buzz-server limits set scout --resume
```

Starts and unrelated edits stay blocked until the switch finishes. An
explicit stop remains available. If a unit or staging file conflicts,
leave it in place for the administrator to inspect. Keep the operator
state and retry after the conflict is resolved.

Worker upgrades, prompt changes, Iron routing and hold/release preserve
the limits. [Pi recovery](recover.md) includes them in the approved backup
and checks the receiving host before reserving it. For [manual Goose
recovery](recovery.md), record and reapply them before starting.
Keep a CLI version that understands these limits to manage the service.

## How verification works

The CLI accepts only the four bounded numbers. It generates fixed
[systemd resource directives](https://www.freedesktop.org/software/systemd/man/255/systemd.resource-control.html)
and checks the root-owned unit and loaded commands. Manual drop-ins block
management. Before every launch, including automatic restarts and reboot,
a check under the service UID requires the requested values in
`memory.max`, `memory.swap.max`, `cpu.max` and `pids.max` where specified.
The operator independently checks the running invocation, process membership
and [cgroup v2 hierarchy](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html).
Separate logins, sign-in helpers and processes outside the service are
outside this budget. Limits alone cannot isolate an untrusted account.

`buzz-server --json limits show scout` returns the v1 envelope on stdout.
In `data.resource_limits`, `requested` stores explicit choices, `unit`
contains observed service ceilings and `effective` includes tighter ancestors.
The keys are `memory_bytes`, `swap_bytes`, `cpu_percent` and `tasks`.
`"max"` means no observed cap. Absent observations are unknown.
`enforcement` is `defaults`, `inactive`, `verified`, `unavailable`,
`unverified` or `mismatch`. Check `unavailable`, `mismatch` and `last_exit`
for details. During a switch, `data.previous`, `data.pending` and `data.next`
replace live claims. Refusals return a nonzero exit and a v1 error on stderr.

See the [bounded fixture](testing.md#dedicated-worker-limits) for verification coverage.
