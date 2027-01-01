# Contributing to Buzz Server

[Run an agent](README.md#run-an-agent-from-your-operator-login) ·
[Report a problem](#report-a-problem) · [Make a change](#develop-and-verify) ·
[Find the code](#code-map) · [Prepare a release](docs/releasing.md)

## Report a problem

- For help setting up an agent, ask in [Discussions](https://github.com/j2-ms/buzz-server/discussions).
- For a reproducible bug, open an [issue](https://github.com/j2-ms/buzz-server/issues).
  Include the CLI version, OS, account type, harness, steps and sanitized result.
  Remove private prompts, keys, credentials and endpoint URLs.
- For a security concern, use private vulnerability reporting under the
  repository's [Security tab](https://github.com/j2-ms/buzz-server/security)
  if available. Otherwise ask for a private contact in an issue without
  describing the finding. Keep details out of public issues and PRs.

## Develop and verify

Use the [j2-ms engineering principles](https://github.com/j2-ms/handbook/blob/main/PRINCIPLES.md)
when planning, implementing and reviewing changes. For installation,
updates, recovery or removal, follow the [installed software guide](https://github.com/j2-ms/handbook/blob/main/experiences/installed-software.md).
Try both a new setup and a return to an existing agent.

Follow the [CLI guidance](https://github.com/j2-ms/handbook/blob/main/experiences/cli.md)
for operator commands. Start with the [help and reports](buzz_server/cli.py)
and [terminal helpers](buzz_server/terminal.py). Use the
[shared Python components](https://github.com/j2-ms/cli/blob/dd36dd9acbd0a893b5abd8b73efeaf50f31ac9dd/USAGE.md)
for human output. Give a command or literal its own row. Buzz Server
validates targets, quotes shell arguments and owns private input, consent,
permissions, actions and machine output.

### Update the shared CLI

Propose reusable changes in [j2-ms/cli](https://github.com/j2-ms/cli).
Copy [shared_cli.py](buzz_server/shared_cli.py) unchanged from a reviewed
revision. Check its Apache license and attribution. Update the full commit,
SHA-256 and notice in [release.py](buzz_server/release.py), the guide link
above and the [notice](NOTICE) together. Compare the file with the upstream
Git blob before review. No checkout or network access is needed at build time.

Build twice, run the [upgrade trial](docs/testing.md#release-candidate-acceptance)
and check `buzz-server licenses` offline. The operator archive groups the
component with the commands to stay within 64 members and 8 MiB. Leave the
[worker allowlist](buzz_server/worker_payload.py) unchanged and compare
the worker bytes at the same version.

### Test and submit your change

Create an isolated worktree and topic branch. Read the [project rules](AGENTS.md),
[vision](VISION.md) and [glossary](UBIQUITOUS_LANGUAGE.md) before changing
scope or terminology. Use Linux and Python 3.12+ as an ordinary user. The
CLI uses only the standard library. You can run it straight from the checkout.

```sh
/usr/bin/python3 -B entry.py --help
```

1. Pick the relevant [code and tests](#code-map). Add a regression test for
   behavior changes. Use synthetic identities, messages, prompts and credentials.
   Preserve agent identity and private state. For CLI changes, compare
   [terminal output](tests/test_terminal.py) at 44 and 80 columns, without
   color and through a pipe. For [v1 JSON](docs/quickstart.md#operate-and-recover),
   put `--json` before the subcommand. As in [`CliTests.call`](tests/test_cli.py),
   expect a result on stdout and exit status 0 on success. For a handled
   error, expect an error object on stderr and exit status 1.
   A [fleet scan](docs/fleet.md#read-the-report-from-a-script) can succeed
   with incomplete results, so check `data.complete` too.
2. Run one job at a time in a resource-limited cgroup. Use Bash for these
   additional memory, CPU and wall-clock limits. A nonzero exit means the
   check needs attention.

```bash
(
  set -e
  ulimit -v 524288
  ulimit -t 120
  timeout 240s /usr/bin/python3 -B -m unittest discover -s tests -v
  git diff --check
)
```

3. For installation, worker or systemd changes, run the
   [disposable lifecycle test](docs/testing.md#disposable-lifecycle-test)
   on isolated Linux. Choose additional [checks by change](docs/testing.md).
   Never run project or agent code as root. Keep production relays and model
   APIs out of testing unless explicitly authorized.
4. Open a pull request for independent review. Describe what changes for
   operators, how to recover if interrupted, the checks you ran and what
   remains untested. Distinguish local fixtures, real systemd, real relays
   and live provider results.

## Code map

| If you are changing… | Start in | Check |
| --- | --- | --- |
| Commands, output or state | [CLI](buzz_server/cli.py), [configuration](buzz_server/config.py), [storage](buzz_server/storage.py), [identity](buzz_server/identity.py) | [CLI tests](tests/test_cli.py) |
| Private inputs and sender selection | [Preparation](buzz_server/inputs.py), [guided review](buzz_server/inputs_cli.py), [bridge](buzz_server/runtime.py) | [Offline sets and signed turns](docs/testing.md#private-preparation-and-sender-selection) |
| Guided first reply | [Setup](buzz_server/terminal.py), [host tools](buzz_server/pi_tools.py), [model connection](buzz_server/pi_provider.py), [thread check](buzz_server/first_reply.py) | [Installed terminal journey](tests/test_setup_pty.py), [optional newcomer trial](docs/first-run-trial.md) |
| Installation or updates | [Bootstrap](buzz_server/bootstrap.py), [release](buzz_server/release.py), [builder](scripts/build_release.py) | [Transport parity](tests/test_public_transport.py), [update consent](docs/testing.md#installed-cli-and-update-consent-offline) |
| Services or harnesses | [User units](buzz_server/supervisor.py), [worker runtime](buzz_server/runtime.py), [Pi](buzz_server/pi.py), [Iron](buzz_server/iron_route.py) | [Integration trials](docs/integration-tests.md), [runtime decisions](docs/qualification.md) |
| Dedicated accounts | [Lifecycle](buzz_server/account_lifecycle.py), [bindings](buzz_server/accounts.py), [system units](buzz_server/account_supervisor.py), [worker bundle](buzz_server/worker_payload.py) | [Dedicated checks](docs/testing.md#dedicated-account-offline-checks) |
| Resource limits | [Limit changes](buzz_server/limits.py), [cgroup checks](buzz_server/resource_limits.py) | [Unit and recovery tests](tests/test_limits.py), [transient services](scripts/acceptance_limits.py) |
| Local retirement | [Removal](buzz_server/purge.py), [manager and transfer proofs](buzz_server/purge_checks.py), [private files](buzz_server/purge_target.py) | [Disposable removal tests](tests/test_purge.py) |
| Fleet inspection and holds | [Fleet](buzz_server/fleet.py), [hold and release](buzz_server/hold.py) | [Fleet tests](docs/testing.md#fleet-inspection-and-control) |
| Monitoring | [Coordinator](buzz_server/monitor.py), [signals](buzz_server/monitor_signals.py), [incidents](buzz_server/monitor_events.py), [timer](buzz_server/monitor_timer.py) | [Cutover trial](docs/testing.md#outbound-monitoring) |
| Fleet maintenance | [Planning](buzz_server/maintenance_plan.py), [coordinator](buzz_server/maintenance.py), [worker switches](buzz_server/maintenance_worker.py), [attended sign-ins](buzz_server/maintenance_renew.py) | [Protected workers](docs/testing.md#protected-worker-maintenance), [renewal tests](tests/test_maintenance_renew.py) |
| Shared charters | [Git inputs](buzz_server/charter_sources.py), [coordinator](buzz_server/charter.py), [prompt switches](buzz_server/charter_deployment.py) | [Pilot and rollback](docs/testing.md#shared-charters) |
| Pi recovery | [Coordinator](buzz_server/recovery.py), [receipts](buzz_server/recovery_record.py), [dedicated files](buzz_server/recovery_target.py), [reply proof](buzz_server/recovery_reply.py) | [Recovery trials](docs/testing.md#dedicated-pi-recovery) |
| Standalone adoption | [Source inspection](buzz_server/adoption_source.py), [coordinator](buzz_server/adoption.py), [receipts](buzz_server/adoption_record.py), [private transfer](buzz_server/recovery_target.py), [relay verification](buzz_server/adoption_reply.py) | [Claude Code to Pi and back](docs/testing.md#standalone-adoption) |
| Owner enrollment | [Verifier](buzz_server/enrollment.py), [offline profile signer](scripts/sign_owner.py) | [Ownership and replies](docs/testing.md#owner-enrollment-and-signed-replies) |

**Changing a rollout?** Workers and charters share the [journal](buzz_server/rollout.py)
and [dedicated service checks](buzz_server/rollout_deployment.py). The journal
freezes the plan, requires a pilot, serializes switches and tracks reverse
rollback order. Each adapter must recheck approval and identity, compare
interrupted actions with the actual installation and define what proves
success. Sign-in queues share the journal and keep their own attended steps.

## Maintenance

Buzz Server has one human maintainer and uses AI-assisted development.
Merges and releases remain human decisions. Reviews and releases may pause
when the maintainer is unavailable. There is no guaranteed support or release
schedule. Use the [maintainer checklist](docs/releasing.md) to prepare a
release candidate.
