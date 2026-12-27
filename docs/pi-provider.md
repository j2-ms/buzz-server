# Connect Pi to an OpenAI-compatible model

For a first agent, run `buzz-server setup` and choose **1. Direct connection**.
If you need [Iron Proxy](iron.md), choose **2. Iron Proxy** and keep the
key on the proxy host. **3. Decide later** leaves the agent stopped.

To renew or check the connection of an existing **stopped** Pi agent, use
your usual operator login and a private terminal. Replace `scout` with its
ID. If it's running, let it finish its work and run `buzz-server stop scout`
first.

```sh
buzz-server inference connect scout
```

## What to enter

1. **API base URL.** Copy the HTTPS address from your provider, for example
   `https://models.example.org/v1`. A full URL ending in `/chat/completions`
   also works. Keep credentials out of this address. Use a service that
   accepts direct requests without a redirect.
2. **Model ID.** Copy the exact ID for a model that supports Chat Completions
   with streaming and tool calls. Your provider may have a separate display
   name for it.
3. **API key.** Paste only this agent's bearer token at the hidden prompt.
   Nothing appears while you type. Press Enter once. Keep your Buzz private
   key on your Buzz device.

If a connection is already saved, the CLI offers to test it without asking
for the key. At the confirmation, type `back` to edit the connection, press
Enter to pause, or answer `y` to send **one small request**. A successful
test saves any changes. The agent stays stopped.

If it took a while to find the key, `sudo` may ask for your **Linux
password** after you confirm the test. Enter the provider key only at
the hidden API key prompt.

For details about the request limits and private files, add `--verbose`.
Other agents can still be stopped while the guide waits for your answer.
If this agent's settings change during the review, check its status before
trying again.

## What the check proves

The service account asks the endpoint to reply with “OK”. This may use paid
tokens. The test sends no agent instructions, previous messages or tools.
It asks for at most 16 output tokens in one non-streaming request and waits
up to 20 seconds for an answer. HTTP works only for test services on a
literal loopback IP address such as `127.0.0.1`.

A successful check means the endpoint returned assistant text with the
requested model ID. It does not exercise Pi's tools or prove that a message
can get through Buzz. For an ordinary setup, continue with
`buzz-server setup scout` for admission, startup and a fresh reply. During
adoption or recovery, follow `buzz-server adopt status scout` or
`buzz-server recover status scout` instead.

Setup can reuse a successful check for 15 minutes. It verifies that the
saved Pi connection still matches before starting. If the settings changed,
review the connection again. The operator's setup record keeps the check
time and a fingerprint of file metadata. The API key stays with Pi.

## If the test fails

- **Access denied.** Check that the key is current and can use this model.
  For a new connection, try another key at the hidden prompt.
- **Different model.** A short alias can point at a dated release. Check
  the full model ID with the provider and retry with that ID. The CLI never
  picks a replacement or uses a different endpoint on its own.
- **No answer.** Check the base URL, model ID and quota. The service account
  must be able to reach that address and verify the server certificate.
  The provider must support the short Chat Completions test, including
  `max_tokens`, and send a complete response with a content length or
  chunked transfer encoding.
- **Disconnected.** Run the same command again. If the connection reached
  disk, you can test it again and finish selecting the model without
  re-entering the key. Each request requires another confirmation.

Failed tests leave the previous settings in place. Changes to the destination
require a fresh key. Use a separate credential for each agent.

## How Pi uses the connection

The CLI saves one [custom provider](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/models.md#configure-a-compatible-endpoint)
and its key in the agent's private Pi `models.json`, then selects it in
[Pi's startup settings](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/settings.md#model-and-thinking).
The key is readable by that Linux account, including its unattended tools.
Use a limited key that you can revoke. Keep this terminal out of session
recordings and never put a key in a command.

A simple, single-provider configuration can be tested or replaced with
your consent. The guide leaves more complex native setups intact, including
other credentials, executable key lookups, multiple providers, project
settings and [extensions](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/extensions.md).
For a built-in Pi provider, use
`buzz-server inference configure scout` and [Pi's own sign-in](pi.md).
