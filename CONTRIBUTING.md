# Contributing

Use a topic branch and open a pull request for review. Describe the operator-visible change, the checks you ran, and what remains untested. File ordinary bugs in [GitHub Issues](https://github.com/j2-ms/buzz-server/issues) with versions, steps, and sanitized output. Use [GitHub Discussions](https://github.com/j2-ms/buzz-server/discussions) for setup questions and reports from other environments.

For a security concern, use private vulnerability reporting under the repository's Security tab if available. Otherwise, open an issue asking for a private contact without describing the finding. Do not post credentials, private prompts, or vulnerability details in an issue or pull request.

## Maintenance

Buzz Server has one human maintainer and uses AI-assisted development. Merges and releases remain human decisions. If the maintainer is unavailable, reviews and releases may pause; there is no guaranteed support or release schedule.

## Develop and verify

Use Python 3.12+ on Linux. The CLI uses the standard library; there is no dependency installation or build step. See the [release guide](docs/releases.md) for local tools and the reference test environment.

```sh
python3 -B -m unittest discover -s tests -v
```

Add a regression test for behavior changes. For changes to installation, the worker, or systemd, also run the [disposable lifecycle test](docs/testing.md) in an isolated Linux environment. Use synthetic identities and data. Keep lifecycle, real relay, and live model results separate in the PR.

## Code map

- [Fleet maintenance](docs/maintenance.md) uses [qualification and approval](buzz_server/maintenance_plan.py), [the worker coordinator](buzz_server/maintenance.py) and [the bundle adapter](buzz_server/maintenance_worker.py). Workers and charters share [dedicated service reconciliation](buzz_server/rollout_deployment.py). [Sign-in queues](buzz_server/maintenance_renew.py) use the same private journal with their own attended steps.

- [Shared charters](docs/charters.md) use [the local Git resolver](buzz_server/charter_sources.py), [the coordinator](buzz_server/charter.py) and [the dedicated prompt adapter](buzz_server/charter_deployment.py). [The rollout journal](buzz_server/rollout.py) owns the frozen plan, pilot gate, serial switches and reverse rollback order. A new adapter must recheck approval and identity, reconcile uncertain effects against the actual installation and supply its own evidence for success.

- [`cli.py`](buzz_server/cli.py) handles commands and output. [`config.py`](buzz_server/config.py), [`storage.py`](buzz_server/storage.py), and [`identity.py`](buzz_server/identity.py) own configuration and local state.
- [`supervisor.py`](buzz_server/supervisor.py) manages user units. [`runtime.py`](buzz_server/runtime.py) launches [`buzz-acp`](https://github.com/block/buzz/tree/desktop-v0.5.30/crates/buzz-acp), which connects to the selected harness over ACP.
- [`fleet.py`](buzz_server/fleet.py) collects read-only evidence. [`hold.py`](buzz_server/hold.py) removes and restores a selected service. [`pi.py`](buzz_server/pi.py) checks external Pi tools and [`iron_route.py`](buzz_server/iron_route.py) validates required Iron routes at launch.
- [`account_lifecycle.py`](buzz_server/account_lifecycle.py) routes dedicated-account operations; [`accounts.py`](buzz_server/accounts.py) owns private operator bindings. [`account_supervisor.py`](buzz_server/account_supervisor.py) verifies native system units before fixed system-tool effects. [`worker_payload.py`](buzz_server/worker_payload.py) assembles the separate worker archive.
- [`monitor.py`](buzz_server/monitor.py) coordinates [outbound monitoring](docs/monitor.md). [`monitor_signals.py`](buzz_server/monitor_signals.py) reduces fleet observations, [`monitor_events.py`](buzz_server/monitor_events.py) tracks incidents and [`monitor_timer.py`](buzz_server/monitor_timer.py) owns the user timer.
- [`recovery.py`](buzz_server/recovery.py) coordinates [dedicated Pi recovery](docs/recover.md). [`recovery_record.py`](buzz_server/recovery_record.py) owns operator receipts, [`recovery_target.py`](buzz_server/recovery_target.py) handles private files under the dedicated UID and [`recovery_reply.py`](buzz_server/recovery_reply.py) verifies the fresh signed thread.
- [Owner enrollment](docs/enrollment.md) uses [the CLI verifier](buzz_server/enrollment.py) and an optional [offline profile signer](scripts/sign_owner.py).
- See the [vision](VISION.md), [glossary](UBIQUITOUS_LANGUAGE.md), and [agent instructions](AGENTS.md) before changing the project boundaries.
