# Check Pi instructions before creating or adopting an agent

Use your usual operator login. You can do this offline, before the
dedicated account is ready. You need the approved instructions, the
community relay address and the owner's **public** Buzz key. Keep the
agent's signing key, grants, provider login and the custodian's source
record out of these files.

## Prepare on this host

Start in a directory you own outside any repository or shared folder.
Use a private terminal. Give the CLI paths to files, never their contents.

```sh
umask 077
buzz-server inputs prepare scout
```

Choose **create** for a new agent or **adopt** to preserve an existing
identity. For a local file, enter its path and any private additions in
order. For Git, supply a local clone, branch, full reviewed commit and
the file paths in order. The CLI reads the committed bytes even if the
checkout has uncommitted edits. It contacts no remote.

Review the public profile, owner, sender access, conversation scope,
automatic memory, byte count and SHA-256 checksums. Press **Enter** at
**Save these private files?** to cancel. Answer **yes** to write a new
directory. The default location for this example is `scout-inputs`.

```sh
buzz-server inputs verify scout-inputs
```

A successful check means the local set is internally consistent. Compare
the **whole set** digest with an independent approval to establish which
set was intended. The separate **instructions** digest covers just the
assembled prompt. Neither digest proves who approved a file.

| Choice | Default | What to check |
| --- | --- | --- |
| Public profile | ID as name, blank description and image | Everyone who sees the profile can read these values. |
| [Senders](quickstart.md#sender-policy) | `owner-only` | This includes verified agents with the same owner. For a new worker, use `selected` with no additional keys to restrict direct requests to the owner. |
| [Conversation scope](quickstart.md#channel-sessions-and-core-memory) | `channel` | Choose `thread` for separate thread sessions. |
| Automatic memory | `on` | Choose `off` to skip automatic core memory injection. Explicit memory tools can still work. |

A choice is marked as **chosen** even when you explicitly supply the
default value. For adoption, keep the original ordered list of allowed
public keys and the same sender policy. Compare with the custodian
before transferring any key. Changing policy is a separate decision
after adoption.

## Use files from another login

Prepare and verify on the trusted machine that has the approved inputs.
Export a single private file **outside** the prepared directory. The
export contains the prompt in plaintext.

```sh
buzz-server inputs export scout-inputs --output scout.private
```

Use your own authenticated, encrypted transport. Keep the export private
at both ends, including any backups or staging copies. Transfer only
`scout.private` to the destination operator. Confirm the **whole set**
SHA-256 over an independent trusted channel.

On the destination, keep the received file under your own login with
mode `0600`. Replace `SHA256` with the confirmed 64 lowercase hex digits.

```sh
buzz-server inputs import scout.private --output scout-inputs --check SHA256
buzz-server inputs verify scout-inputs --check SHA256
```

Import checks the bytes before parsing the file. It creates a new
`0700` directory containing three `0600` files. The local `pi.json`
points to the absolute path of the private prompt. `buzz-inputs.json`
records the review information. Keep the three files together. If a
path must change, export and import again. The destination needs no Git
clone or repository credentials.

## Continue when ready

For a new agent, check the [existing dedicated account and host
tools](service-accounts.md#create-and-check-the-stopped-service).
Substitute that account name for `buzz-scout`. Use the next command
printed by the CLI. It fills in `SET_SHA256` to reject a different set
even if its files are internally consistent.

```sh
buzz-server create scout --account buzz-scout --inputs-check SET_SHA256 \
  --config scout-inputs/pi.json
```

For an adoption, prepare with `--for adopt` and use the custodian's
private review file and independently confirmed digest and public key.
The [source check and destination preview](adopt.md) remain separate.

```sh
buzz-server adopt compare scout --source review.json --check REVIEW_SHA256 \
  --expect-identity PUBLIC_KEY --inputs-check SET_SHA256 --config scout-inputs/pi.json
```

Keep the source key on its original host until the comparison succeeds
and both operators have reviewed the handover. Supply the same
`--inputs-check SET_SHA256` at `adopt preview`. Neither preparation nor
comparison reserves an account, runs sudo, verifies the signing key,
tests a model or relay, changes a service or proves a reply.

## Prepare from a script

Put `--json` before `inputs` for the v1 response without questions.
Supply a local file with `--prompt` or a pinned set with `--repository`.
This example uses public values and private file paths. Replace the
placeholders before running it.

```sh
buzz-server --json inputs prepare scout --for create \
  --prompt "$HOME/approved.txt" --add "$HOME/site.txt" \
  --prompt-sha256 APPROVED_DIGEST --output scout-inputs \
  --relay wss://relay.example.org --owner OWNER_PUBLIC_KEY \
  --name Scout --senders selected --sessions thread --memory off
```

With a local clone, replace `--prompt "$HOME/approved.txt"` with
`--repository "$HOME/instructions" --branch main --commit FULL_COMMIT --file shared.md --file roles/scout.md`.
Keep private additions outside the clone. The branch must still point
to the reviewed commit. Only ordinary Git files are accepted.
`--allowlist FILE` takes one public key per line in npub or lowercase
hex. Preserve order and omit duplicates. Include at least one key for
`allowlist`. With `selected`, omit the owner from this file.

Each file must contain nonblank UTF-8 text with Unix line endings.
The CLI preserves the bytes, including trailing newlines, and inserts
exactly two LF bytes between consecutive parts. The assembled limit is
64 KiB. The optional `--prompt-sha256` checks the final bytes.

Successful commands write one response to stdout, with the whole-set
digest in `data.check`, the instruction digest in `data.prompt_sha256`,
and the fields that used defaults in `data.defaults`. Failures write
one error to stderr. Reports omit prompt text and sender lists. Keep
reports private because they include public profile and local path details.

## If a check fails or a connection drops

- Verify any completed directory against the original digest. If the
  destination does not exist, repeat the original command. Existing
  files and directories are never overwritten. Keep any interrupted
  staging copies private.
- If an export was interrupted, run `sha256sum -- scout.private` on
  the completed file. Compare it with the whole-set SHA-256 before
  transferring anything. If it differs, choose a fresh output name.
- Check ownership and modes. Use real paths under directories controlled
  by you or the system. Links, extra directory entries, a different ID,
  a different operation and changes to any prepared file fail the check.
- If approval changes, prepare a new directory. Preserve the original
  files while any creation or adoption using them is unfinished.
