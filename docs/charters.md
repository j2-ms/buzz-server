# Roll out a shared charter

In this example Alice writes and Bob edits. Both get the same rules,
each gets role instructions and Alice gets a private exception. You'll
review both prompts, try Alice first and verify her signed answer before
switching Bob. Returning after a disconnect? [Check the plan](#interrupt-resume-or-undo).

Use one private manifest per group of dedicated agents on this host.
**A charter replaces the complete system prompt supplied by Buzz Server.**
The configured prompt stays available as a fallback. Worker versions,
sender policy, tools, Linux permissions, owner grants, sign-ins and required
Iron routes stay separate. Instructions cannot enforce isolation or grant
access. A harness may also read other instructions or earlier sessions.

Start with `buzz-server fleet`. Each agent needs its own Buzz key and
dedicated account, a stable running or stopped service and a
[versioned worker](service-accounts.md#maintain-an-existing-agent).
Finish pending changes and keep held or recovering agents out of the
manifest. Pick a representative running agent for the pilot.

## Approve the inputs

`buzz-server charter example` prints an incomplete template. The shell
redirection below saves it as `approved.json` only after creating a new
private directory. If that directory already exists, inspect your existing
files before choosing a new location.

```sh
(
  umask 077
  mkdir -m 700 "$HOME/private-charters" &&
    buzz-server charter example > "$HOME/private-charters/approved.json"
)
```

Fill in this file locally. The manifest is your approval record. A merge
or local edit alone never changes a running agent.

Use a complete local Git clone you control and `/usr/bin/git`. Keep a separate
private directory for the manifest and any local exceptions. Own both
directories as the operator. Use mode 0700 on the private directory and 0600
on those files. Avoid symlinks, hard links and directories other users can
replace. Keep the private files outside version control.

Review the shared and role files at the **exact commit** using your usual
review process. Update your local branch separately. In the private JSON
manifest, replace the example commit with the full, lowercase output of
`git -C /home/operator/charters rev-parse refs/heads/main` after checking it
matches what you approved. Use your absolute paths and agent IDs.
Replace each `owner` with the public Buzz key of the person who will
send that agent's test message. Use 64 lowercase hex characters.
The signer must be allowed to reach
the agent. To use relay readback (`--query`), choose the agent's
configured owner. This field grants no rights.

```json
{
  "version": 1,
  "repository": "/home/operator/charters",
  "branch": "main",
  "commit": "0123456789abcdef0123456789abcdef01234567",
  "shared": ["rules.md"],
  "roles": {
    "writer": ["roles/writer.md"],
    "editor": ["roles/editor.md"]
  },
  "agents": {
    "alice": {
      "role": "writer",
      "local": "/home/operator/private-charters/alice.md",
      "owner": "abababababababababababababababababababababababababababababababab",
      "check": "Writer-v2-local"
    },
    "bob": {
      "role": "editor",
      "owner": "abababababababababababababababababababababababababababababababab",
      "check": "Editor-v2"
    }
  }
}
```

Both agents inherit `rules.md`. Alice also gets `roles/writer.md` and her
local exception. Save that exception privately as `alice.md` in the
manifest directory, or omit `local` if Alice needs no exception. Bob
gets `roles/editor.md`. The CLI joins shared files,
role files and the optional private file in that order, preserving every byte
and adding two LF bytes between files. Write exceptions explicitly. The CLI
doesn't resolve conflicts between instructions. The complete text reaches
the selected agent and may reach its model. Keep secrets out of it.

Choose a harmless, public behavior for each role. For example, have the
instructions say that on receiving `Charter check NONCE` the agent should
answer with its role, current shared version and any applicable exception
marker, then a space and the same nonce. For Alice the exact expected reply
here is `Writer-v2-local NONCE`. For Bob it is `Editor-v2 NONCE`. The
`check` value lets the verifier compare the answer. The CLI doesn't insert
it into the prompt. Change it when the expected behavior changes.

### Source limits

- The manifest can contain up to 128 KiB, 64 agents and 64 roles. Give each
  agent one role. Role names follow the same rules as agent IDs. Use 6–48
  ASCII letters, digits or hyphens for `check`, starting with a letter or digit.
- Choose 1–16 files in each list, up to 128 distinct Git paths. Use relative
  paths of up to eight components and 160 characters. Branch names and paths
  allow ASCII letters, digits, dots, hyphens and underscores in each component.
  Begin each with a letter or digit. Avoid `..` and trailing `.` or `.lock`.
- Use regular, non-executable Git files and a distinct local file for each
  exception. Use nonblank UTF-8 text with LF line endings. Each assembled
  charter and each Git object read during assembly must fit within 64 KiB.
- Use a conventional clone with a real `.git` directory, local branch and
  self-contained objects. Both SHA-1 and SHA-256 repositories work. The CLI
  checks the local branch tip and reads the committed objects directly. It
  ignores working files, repository configuration, filters and replacement
  refs. It never fetches, checks a remote review service or verifies commit
  signatures. You own the review decision and keep the local approval current.

## Preview, then freeze a plan

```sh
buzz-server charter preview "$HOME/private-charters/approved.json"
```

Preview reads local evidence without sudo, writes no state and makes no
network requests. Inspect the keys, roles, ordered sources, local exceptions
and prior states. Only explicitly listed agents participate. One blocked row
prevents a plan and leaves other rows visible.

For an agent already on a recorded charter, the comparison uses the actual
selected revision. Identical text skips the restart, even on a new commit.
A first charter replaces any existing approved snapshot or configured
prompt. Check that the full text carries forward the choices you want.
If no text changed, there is nothing to install. If every affected
agent is stopped, **planning is refused**. The pilot must be running
and have a change to test.

Choose a pilot from the preview. If you intend to remove a recorded local
exception, add `--remove-local ID` once for each removal. Saving the plan
keeps private copies of the exact text and target details without changing
any services.

```sh
buzz-server charter plan "$HOME/private-charters/approved.json" --pilot alice
```

Replace `PLAN` with the 20-character ID from the output. Check the order
and review both assembled prompts before restarting anyone.

```sh
buzz-server charter status PLAN
buzz-server charter review PLAN alice
buzz-server charter review PLAN bob
```

Review writes a mode-0600 copy inside the plan directory and prints its
location. Inspect it in a trusted local editor. You can also supply the file
as `--approved-prompt` for [recovery](recover.md) while that revision is
selected. Edits to a review copy cannot change the plan. To revise inputs,
edit the original files and create a new plan.

## Prove the pilot

Finish active turns before using `--idle`. This flag confirms your decision
to proceed with possible restarts. The CLI cannot see an in-flight model
request. Use the ordinary operator login and the same
[sudo authorization](service-accounts.md) as for prompt activation.
For JSON or redirected use, validate sudo in your terminal beforehand.

```sh
buzz-server charter pilot PLAN --idle
```

Only Alice switches. Check that the restarted worker is ready. On the approved
signer's device, use the [Buzz CLI](quickstart.md#first-reply) with the
intended identity and relay. Set `CHANNEL_ID` to the test channel where
Alice is a member. Check the full agent key, then run the exact
`buzz messages send` command printed by `charter pilot` or
`buzz-server charter status PLAN`.

Keep the content exactly `Charter check CODE` with the current code from
the plan. The `--mention` argument puts the key in the signed `p`
tag. An inline `@Alice`, a mention link or any other additional text in
the content will fail verification. Send once in a **new thread**. This
can invoke the model. Keep the expected answer out of the request. Ask
for a single reply in the instructions. Once it arrives, choose one
readback method on the operator host.

**Query the relay.** This uses the dedicated account to look for a
mention signed by the configured owner and one reply from the agent.

```sh
buzz-server charter verify PLAN alice --query
```

**Or verify a file offline.** Save the original signed mention and the
final signed reply, in that order, as a private JSON array in a mode-0600
file. Use this method if the agent also posted a progress message or if
the approved signer differs from the configured owner.

```sh
buzz-server charter verify PLAN alice --events alice-events.json
```

Both methods check signatures, authors, channel, thread, freshness and
the exact answer. The CLI never sends a test message. A failed check
blocks the remaining rollout. If an authentic answer was wrong, inspect the
instructions before requesting a new check. Use
`buzz-server charter challenge PLAN alice` for a new code after a restart
or after 24 hours. This invalidates earlier evidence. A signed example
cannot prove the instructions will be followed on every turn.

## Apply and inspect

Continue only after the pilot passes. **One `--idle` covers every
remaining running agent in this charter plan.** Wait until all of them
can safely restart.

```sh
buzz-server charter apply PLAN --idle
buzz-server --json charter status PLAN
```

The remaining agents switch in ID order. Each running agent restarts once
on a normal switch. A stopped one stays stopped and disabled. Check other
running agents with their own challenges and `charter verify`. If you
request a check during a pause, verify it before continuing. If you later
start an agent installed stopped, request a new challenge for that ID.
For protected agents, check traffic separately with
[`iron verify`](iron.md#verify-an-existing-route). A signed answer cannot verify proxy traffic.

| Evidence | What it establishes |
| --- | --- |
| Approval matched | The private manifest, local branch tip, Git objects and exceptions still produce the pinned plan. |
| Installation verified | The root credential matched the assembled bytes during the switch or check. The selected revision and file metadata still match. |
| Installation selected | The manager selects the planned revision but the switch has no final verification receipt yet. |
| Loading `worker_ready` | The fresh systemd invocation reported ready after the managed worker read the credential and launched the bridge. Harness interpretation remains unproven. |
| Behavior verified | The approved signer and the same agent signed a fresh thread with the required answer for this invocation. |
| Behavior failed | A verified reply to the challenge gave a different answer. |
| Unknown | Evidence is unavailable, stale or inapplicable. No success is inferred. |

Status makes no relay requests and needs no sudo. It compares the current
service and credential metadata with the saved receipt. A challenge or
verification rechecks the actual bytes with sudo. The versioned JSON
response includes the order, previous state, selected revision, steps and
separate evidence for every agent. Neither output mode prints prompt text,
expected answers, private exception paths or raw replies.

## Interrupt, resume or undo

Find the plan ID with `buzz-server charter status`. Inspect the last
attempted agent and the untouched ones before making any changes.

```sh
buzz-server charter status PLAN
```

Do not repeat a start because the connection closed. If a worker
cannot be verified, inspect `buzz-server status ID`.
Use `buzz-server stop ID` to settle an interrupted switch offline when
necessary. The stop takes precedence over the plan.

### Continue forward

If the plan is still moving forward, complete any pending checks.
When every affected running agent can restart, resume. This rechecks
the original approval, keys, accounts, configuration revisions, workers,
unit state and pilot. It compares the saved step with the actual service
if an acknowledgement was lost.

```sh
buzz-server charter resume PLAN --idle
```

### Restore the previous prompts

Choose rollback to undo attempted changes in reverse order. Check active
turns first. Stop any originally stopped agent you started manually
before undoing its switch. Once rollback has begun, use the same rollback
command to continue after a disconnect.

```sh
buzz-server charter rollback PLAN --idle
```

Rollback needs the private plan and the retained local installation. It
requires no Git, original files, downloads or relay verification. A restarted
worker may itself contact its configured services. Rollback leaves
untouched agents alone. It reselects the prior snapshot or the original
configured prompt. An interrupted switch can leave an agent stopped for
safety. Inspect service state and test the restored behavior separately.

Keep the private state directory outside Git. Each plan under
`rollouts/PLAN/` contains private text, source metadata and a receipt tied
to the host and operator. Retain and protect these with your operator
backups. A plan provides a one-step rollback window. A later manual change
or a new deployment can displace the prior selection. Rollback refuses
conflicting state. Finish or undo the current change before beginning another.
