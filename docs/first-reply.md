# Check a reply in Buzz

The guide takes you here after you start a dedicated agent. If you're
coming back, replace `scout` with your agent ID and run

```sh
buzz-server check scout
```

This needs a running agent. If you chose to stop it, it stays stopped.
Use `buzz-server status scout` for a local report at any time. For an
agent that shares your Linux login, use the [manual thread check](quickstart.md#first-reply).

**Testing after SSH logout?** Copy the new line from your terminal and
press Enter to pause. **Sign out before sending the mention.** Follow the
Buzz steps below, then sign back in and run `buzz-server check scout`
within 15 minutes of getting the code. You observe the logout. The CLI
checks the thread. A reboot is a separate test.

## Switch to your Buzz device

1. The configured Buzz owner sends the test. If that's someone else,
   ask them to post the mention from their device. Keep private keys on
   their original devices. Pick the same community and a test channel.
   Community and channel access are separate. In Buzz Desktop, open
   **Channel members**. If the agent's key is already there, skip to
   step 2. Otherwise choose **Add people and
   agents**. Match the public key in your terminal before choosing **Add**.
   If the name is missing or ambiguous, or you lack permission, ask a
   [channel administrator to add the exact key](quickstart.md#add-the-agent-once).
2. Start a **new message** in that channel. Type `@` and pick just
   this agent from the list. Paste the line with the fresh code from the
   terminal and send it once. This can use model credits.
3. Open the thread under the test message. You're looking for a reply with
   just the code, from that exact agent key.

## Return to the terminal

- Press **c** to check. If this login has no saved owner key for the
  current configuration, use the **owner's public key** from their Buzz
  profile when asked. Use an `npub` or 64 lowercase hex characters. Input
  stays hidden. Never paste your private key. Press Enter to skip this
  step and return to the choices.
- With your sudo authorization, Buzz Server reads recent mentions the
  owner sent to this agent and the reply under the test message. It reads as
  the agent and checks that the owner's key matches the agent's settings.
  If the model is still working, choose **c** again without posting
  another message.
- If your relay doesn't support that read, **s** lets you confirm what
  you saw in the thread. You must still check the author and the code.
  The CLI records this as your observation, with signatures unchecked.
- Press **Enter** to pause. Run `buzz-server check scout` to pick up the
  same check within 15 minutes. This also works after an SSH disconnect.
  If the owner already posted, press **c**. Type **?** to see the posting
  steps and the same copyable line again.
  A restart, a changed configuration or an expired code needs a fresh
  message. When **n** appears, use it for a new code if you posted twice
  or chose the wrong channel.

**Current check unfinished** means the test in progress still needs your
attention. Press **c** to look for the reply to the same message. Finding
the owner's signed mention confirms only the first part of the exchange.
**Previous check** in verbose output refers to a different test.

## If the thread stays quiet

| What you see | First thing to try |
| --- | --- |
| Owner key mismatch | Check that the configured owner sent the mention. Compare the owner's public key with their Buzz profile. A new code lets you start over if you pasted the wrong key. |
| No matching mention | Check the community, channel membership, owner account and @ selection. An edited message or a reply in an older thread can miss this check. |
| Mention found, no answer | Keep the thread open and wait. Recheck once. Then run `buzz-server status scout --verbose` for [worker and relay observations](service-accounts.md#diagnose-a-silent-agent). |
| Access rejected | For a direct Pi connection, let active work finish. Run `buzz-server stop scout`, then `buzz-server inference connect scout`. Once the test passes, run `buzz-server start scout` and `buzz-server check scout` for a new code. For [Iron](iron.md#verify-an-existing-route), check access at the proxy. |
| Different reply | Read it in Buzz. An error notice or a model that added other text can sign a reply without passing the code check. |
| More than one match | Check for multiple posts or more than one worker using the same key before asking again. |

## What the result establishes

**Signed reply** means both the owner's new mention and the agent's
answer passed signature checks. The agent key, channel, parent message,
time window and code matched. The check sends no message of its own.
It can't tell which model produced a reply or prove that a particular
machine was the only one holding that key.

**No routine recheck is needed.** A result becomes historical after
15 minutes, a worker restart or a configuration change. Ordinary messages
don't refresh it. Use `buzz-server status scout --verbose` for the last
time, method and scope. Start another check only when you want one.

The private check file keeps a pending code and public identifiers or a
time-stamped result. The CLI saves no message bodies there. For scripts,
`buzz-server --json status scout` reports the latest observation in
`data.diagnostics.reply`. `data.buzz_response_verified` is true only for
a recent signed check tied to the currently running service and matching
configuration revision. While you're checking a second message, the JSON
still describes the most recent **completed** check. A human confirmation
alone never sets that flag.
