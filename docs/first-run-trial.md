# Watch someone get a first reply

Use this with the [release checklist](releasing.md). The project needs
an unaided human trial and a repeat after fixes. The automated results
below cover specific behaviors. They leave the human trial open.

## Give the participant an outcome

Choose someone comfortable typing commands who hasn't managed a Linux
service. Give them the candidate, its public documentation and access to
a clean, supported test host. Supply an operator login with ordinary sudo,
two existing unprivileged dedicated accounts with private homes, a test
community, an OpenAI-compatible test endpoint with separate test
credentials, and a private instructions file. Keep all production
accounts, keys, communities and data out of the exercise.

Read only this brief to begin.

> Set up an agent for the job in your instructions. Get it to answer in
> a Buzz thread. Close your connection to the host, then get another
> answer while you're signed out. Show me how you know who replied.

Later, after a break, give the participant a second goal.

> Come back and find out which instructions the agent is using. Take
> that agent offline and set up a second one with separate access.
> Leave the first one stopped.

Don't point at a command, prompt or document. Let the participant decide
when to switch devices. Have a test community administrator available for
normal membership requests. Log the time waiting for admission separately.
Pause observation during private input. Keep credentials, instructions,
keys, messages and unredacted terminal recordings out of the notes.

## Check recovery on disposable copies

Use an independent starting state for each case. Tell the participant
only the goal. The observer checks the following outcomes.

| Situation | What to verify |
| --- | --- |
| Setup interrupted at the account or hidden instructions prompt | Identify which answers to repeat. Keep existing host tools and avoid assuming a key was created. |
| SSH drops after approval, during publication or at admission | Resume the same attempt. One identity, one approved snapshot, no start without consent. |
| Model access is undecided | Leave the agent stopped without entering provider details. Return to the same ID and choose how to connect. |
| Provider key must stay on an Iron proxy | Find the proxy and agent host instructions without entering a key. Distinguish the instructions from a configured route and a verified request. |
| Community approval required or uncertain | Ask the community administrator for regular membership using the agent's public key. Pause with the agent stopped until confirmed. Repeat on an open community. |
| Channel addition unavailable or two names match | Check the exact key. Ask a channel administrator to add it if appropriate. Keep membership decisions with authorized people. |
| First API key rejected or model unavailable | A clear correction and one new request per consent. No fallback, replacement of a working connection on failure, or repeat of unrelated answers. |
| Service running, thread silent | Distinguish a missing mention from a missing reply. Find the next safe check without posting repeatedly. |
| Return during a second check | Recognize an unfinished test, find the current command and avoid treating the first result as proof. Observe signing out before posting and signing back in before the code expires. |
| One service failed while another was deliberately stopped | Identify the urgent action, find all agents and inspect the active instructions for a third agent without starting or changing anything. |
| One operator record unreadable | Report partial coverage and retain visible neighbors. Avoid creating a duplicate. |
| Existing stopped Pi agent with an approved snapshot and restricted senders | Keep the key, selected worker, snapshot and sender access on resume. Leave stopped if the participant declines. |
| Model settings change while waiting for admission | Require a new review and test. Leave the service stopped. |
| An older reply exists | A different worker invocation, changed configuration or expired check cannot certify a fresh answer. |

## Record what actually happened

Record the release digest, documentation revision, host version, terminal
width, initial tools, trial date and an anonymous participant label.
Include a narrow 44-column session, an 80-column session and a plain
terminal. Check both light and dark backgrounds. After the participant
switches back from Buzz, observe what they identify as the latest result
and the next question.
Use a row per task, including unfinished attempts. Record the wording
that led to a wrong turn and where the participant expected help.

| Build and task | Active time / waiting | Commands and repeated entries | Hesitations, help, switches out of the CLI | Admin action | Outcome and evidence |
| --- | --- | --- | --- | --- | --- |
| Prior release | | | | | |
| Candidate | | | | | |
| Fresh participant after fixes | | | | | |

Compare the same outcome with the prior release on a fresh copy. Include
time spent in other applications, editing files and finding documentation.
Fix avoidable detours and repeat with someone who hasn't seen the solution.
Record remaining interventions and any differences in the test conditions.
Do not count a service status or a successful model probe as a Buzz reply.

## Repeatable engineering checks

Run [the bounded suite](../CONTRIBUTING.md#develop-and-verify) serially.
Keep these results separate from the participant notes.

- [Setup](../tests/test_setup.py) interrupts downloads, key creation,
  service publication and start. It checks that other commands can
  take the lock during downloads and sudo prompts, that retries use
  the approved worker and instructions, and that a competing change
  stops publication. The Linux accounts, sudo and system manager are
  simulated.
- [Installed launcher](../tests/test_setup_pty.py) uses a Linux
  pseudoterminal, including Ctrl+C, EOF, 44 and 80 columns. A loopback
  endpoint sees no requests for Iron or Decide later. For a direct
  connection it rejects one key, then accepts its replacement. The guide pauses
  at admission, resumes in a new process, starts once, checks a signed
  fixture thread and returns during a second check. A separate
  redirected run checks refusal before setup. The [connection tests](../tests/test_pi_provider_pty.py)
  check hidden input and verify that `--json inference connect` leaves
  stdout empty even on a terminal. [Update and inspection
  tests](../tests/test_update_pty.py) cover the unmodified launcher
  contract and absence of background requests on inspection.
- [Display checks](../tests/test_terminal.py) exercise standard terminal
  colors and the plain and ASCII fallbacks. [Fleet tests](../tests/test_fleet.py)
  cover urgency, intentional stops and partial coverage. [Reply tests](../tests/test_first_reply.py)
  control the clock, worker invocation and configuration revision to check
  the distinction between fresh, pending and historical results. These
  tests don't observe an SSH logout or establish real membership.
- [Host tools and reply](../scripts/acceptance_pi_tools.py) runs in two
  phases in the [verification workflow](../.github/workflows/verify.yml).
  Stage and verify pinned archives without executing downloads, then use
  the same trees and verified Buzz binaries in a loopback-only sandbox.
  Run the same launcher permission check as `doctor --check-access`
  under the unprivileged test login. Pi receives the settings saved by
  the connection helper. The real bridge
  handles a signed mention and posts a reply. The guide checks the original
  thread, then the trial changes the worker invocation to test staleness.
  The model and relay are fixtures. This trial uses an unprivileged staging
  area and substitutes the account binding and service manager.

### Effort observed during development

The [v0.14.0 procedure](https://github.com/j2-ms/buzz-server/blob/v0.14.0/docs/quickstart.md#custom-openai-compatible-endpoint)
required a separate host prerequisite check, creation, locating the target
data directory, editing Pi files in another account, starting the service
and checking a thread. With the guide, a continuous session starts with
one `setup` command and includes each approval. No manual worker upgrade
or private settings edit is needed.

In the installed terminal fixture, a rejected key took one replacement
entry. The endpoint and model were entered once. Returning at admission
didn't repeat the model request. Inspecting the first narrow transcript
exposed nine repeated sudo notices across the two setup sessions and a
wrapped line meant to be copied into Buzz. The tests now check one notice
per session and an intact copyable line. These are observations from a
scripted test, with no measurements of human speed or comprehension.

### Two exploratory walkthroughs

Two independent AI testers received an outcome, the public docs, and a
44-column installed CLI with disposable accounts and test data. The
service manager, login sessions, admission and device were simulated.
The model endpoints ran on loopback. The device selected the channel and
agent for an exact test message. These exercises can reveal friction.
They cannot establish that a newcomer could complete a real installation.

| Walkthrough | Observations | Change |
| --- | --- | --- |
| First | A deliberate bad key took one replacement. Both signed replies checked out. The tester looked back for the filename and opened the docs to learn to begin a fresh check before signing out. | Identify the file at review, print the approved revision and explain the logout check at first success. |
| After those changes | The second tester checked both replies without looking up logout. One test request reached each of two separate model endpoints. The first service stayed off while the second answered. The tester consulted docs to identify the original file, used help to find stop and hesitated over two different worker reports. | Match the setup source to the selected snapshot in status. Show stop for a single running agent. Distinguish missing observations from worker versions and make posting steps optional on resume. |

The first simulator needed a serial transport repair before the exercise.
The second simulator didn't expose the prompt help submenu. Neither
exercise measured the host administrator's work or real logout persistence.
These observations leave the human comparison above to be run on the
candidate and the released baseline.
