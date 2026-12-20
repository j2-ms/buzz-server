# Vision for Buzz Server

Manage a Buzz agent from an unprivileged operator terminal on the Linux host
where it runs. The host holds the management state. Buzz carries the agent's
public identity, published profile and messages. Operators choose how to
reach their host independently of Buzz Server.

## Operator workflow

I create the agent, configure its harness and provider, start it and verify
a reply in Buzz. I close my terminal and mention the agent from Mobile or
Desktop. It can reply without an open management session. Later I can check
which prompt is active, revise the agent's charter, upgrade its worker and
verify a new reply from the same identity. I can stop it or remove it from
management while retaining private data.

## Dedicated Linux accounts

An administrator supplies a separate unprivileged account for each isolated
agent. The operator authorizes privileged work explicitly on the host through
ordinary sudo. The CLI installs no standing privilege grants. The agent runs
with its account's access to files and other resources. Its Linux account,
Buzz identity and any signed owner grant have separate lifetimes.

## Move, don't copy

A move should preserve identity, profile, configuration, memory, saved
sessions and working files. The operator needs to know which credentials
require a fresh sign-in. The source and destination must never run an agent
under the same identity simultaneously. If cutover fails, the operator should
be able to verify destination retirement and recover the source. See the
[dedicated Pi recovery workflow](docs/recover.md) and the
[limited offline Desktop procedure](docs/move.md) for supported cases.

See [Ubiquitous Language](UBIQUITOUS_LANGUAGE.md).
