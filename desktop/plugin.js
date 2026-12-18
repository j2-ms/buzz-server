// Buzz API v1. Agent state belongs to the host. Desktop saves only connection
// settings and public key information. OpenSSH manages the private keys.
export const inject = ["react", "pages", "host"];

const uncertain = "The host did not confirm the result. Refresh before retrying.";
const harnessNames = { goose: "Goose", codex: "Codex", pi: "Pi", "claude-code": "Claude Code" };
const incompatible = "Buzz Server is missing or incompatible. Check the forced command and CLI version.";

function decode(code, stdout, stderr, action, direct) {
  if (code === 255) {
    if (/host key verification failed|host identification has changed|host key is known|host key has changed/i.test(stderr))
      throw Error("Host identity could not be verified. Check its fingerprint with the operator.");
    if (/permission denied|authentication failed|no supported authentication/i.test(stderr))
      throw Error(direct ? "SSH access denied. Check the operator login, local key file and complete restricted entry on the server." :
        "SSH access denied. Ask the operator to check this computer’s public key and the login in your SSH config.");
    if (/could not resolve hostname|name or service not known|getaddrinfo failed/i.test(stderr))
      throw Error(direct ? "Server not found. Check the server address and network." :
        "Server not found. Check the Host name in your SSH config and the server address in HostName.");
    throw Error("SSH connection failed. Check the server address, port and network. " + uncertain);
  }
  if (code === 127 || code === 126) throw Error(incompatible);
  let result;
  try {
    result = JSON.parse(code === 0 ? stdout : stderr);
  } catch {
    throw Error(action === "probe" ? incompatible : uncertain);
  }
  if (result?.schema_version !== 1 || result.operation !== "desktop")
    throw Error(incompatible);
  if (code !== 0 || result.ok !== true) {
    const error = result.error?.code;
    if (error === "desktop_denied") throw Error("Operator access denied. Check the SSH key grants.");
    if (error === "account_command_failed")
      throw Error("Host action failed. Check existing operator sudo authorization in a separate terminal. " + uncertain);
    if (error === "desktop_stale") throw Error("Another client changed the agent. Refresh first.");
    if (error === "prerequisite_missing")
      throw Error("Ask the host operator to check the selected harness and ACP adapter in docs/harnesses.md.");
    if (error === "stop_required") throw Error("Stop and refresh the agent before changing ownership.");
    if (error === "owner_scope") throw Error("Grant scope mismatch. Request a new signature for the selected option.");
    if (error === "invalid_attestation") throw Error("Check both keys, the signature and the requested lifetime. Temporary grants must still be current.");
    if (error === "worker_upgrade_required") throw Error("Upgrade this agent’s worker before using this feature.");
    if (error === "desktop_request") throw Error("Check the form and plugin version.");
    const label = /^[a-z_]{1,48}$/.test(error) ? error : "unknown";
    throw Error("Buzz Server refused this operation (" + label + "). Check status with the operator.");
  }
  if (action === "probe" && (result.data?.protocol !== 1 || !result.data.grants ||
      typeof result.data.grants !== "object" || Array.isArray(result.data.grants) ||
      Object.values(result.data.grants).some(account => typeof account !== "string") ||
      typeof result.data.version !== "string" || result.data.buzz_response_verified !== false))
    throw Error(incompatible);
  return result.data;
}

const savedKey = "j2ms.buzz-server.connections.v1";
const accountName = /^[a-z_][a-z0-9_-]{0,31}$/;
const publicBlob = /^AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43}$/;
const matches = (value, pattern) => typeof value === "string" && pattern.test(value);
const destination = c => c.login + "@" + c.address + (c.port === "22" ? "" : ":" + c.port);

// Everything interpolated into the operator's shell commands is allowlisted.
// Apply the same checks to stored connections before using them again.
function validateSetup(c) {
  if (!matches(c.address, /^[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}$/) ||
      c.address.split(".").some(part => !part || part.length > 63 || part.endsWith("-") || part.startsWith("-")))
    throw Error("Enter a server hostname or IPv4 address, without a login or port.");
  if (!matches(c.port, /^[1-9][0-9]{0,4}$/) || Number(c.port) > 65535)
    throw Error("Enter an SSH port from 1 to 65535.");
  if (!matches(c.login, accountName) || c.login === "root")
    throw Error("Enter the unprivileged operator’s Linux login.");
  if (!matches(c.launcher, /^(?:\/(?!\.{1,2}\/)[a-zA-Z0-9_.-]+)*\/buzz-server$/) || c.launcher.length > 512)
    throw Error("Check the absolute path to the operator’s buzz-server launcher.");
  if (!Array.isArray(c.pairs) || !c.pairs.length || c.pairs.length > 32)
    throw Error("Choose between 1 and 32 agents.");
  const ids = new Set(), accounts = new Set();
  for (const { id, account } of c.pairs) {
    if (!matches(id, /^[a-z][a-z0-9-]{0,39}$/))
      throw Error("Use an agent ID of 1–40 lowercase letters, digits or hyphens, starting with a letter.");
    if (!matches(account, accountName) || account === "root" || account === c.login)
      throw Error("Choose a dedicated service account separate from root and the operator.");
    if (ids.has(id) || accounts.has(account)) throw Error("Use each agent ID and service account only once.");
    ids.add(id); accounts.add(account);
  }
}

export function instructions(c) {
  validateSetup(c);
  if (!matches(c.key, /^buzz-server-[a-f0-9]{32}$/) || !matches(c.blob, publicBlob))
    throw Error("Invalid Desktop SSH key. Set up a new connection.");
  const grants = c.pairs.map(p => " --grant " + p.id + "=" + p.account).join("");
  const entry = 'restrict,command="' + c.launcher + ' --json desktop' + grants +
    '" ssh-ed25519 ' + c.blob + ' ' + c.key;
  return {
    login: "ssh -F none -oStrictHostKeyChecking=ask -p " + c.port + " " + c.login + "@" + c.address,
    entry,
    install: [
      "(umask 077",
      'test "$(id -u)" != 0 && test "$(id -un)" = ' + c.login,
      "test -x " + c.launcher,
      "cd ~ && test ! -L .ssh && mkdir -p .ssh && cd .ssh",
      "test ! -L authorized_keys",
      '{ test ! -e authorized_keys || { test -f authorized_keys && test "$(stat -c %h authorized_keys)" = 1 && ' +
        "{ grep -Fq '" + c.blob + "' authorized_keys; test $? -eq 1; }; }; }",
      "printf '\\n%s\\n' '" + entry + "' >> authorized_keys",
      "echo 'Key added') || echo 'Check the login, launcher and existing keys.'",
    ].join(" &&\n"),
  };
}

function savedConnections() {
  try {
    const list = JSON.parse(localStorage.getItem(savedKey) || "[]");
    return list.filter(c => {
      try { instructions(c); return true; } catch { return false; }
    });
  } catch { return []; }
}

async function execute(host, program, args, payload, timeout, cwd) {
  let stdout = "", stderr = "", timer, process, overflow = false;
  const append = (previous, data) => {
    if (previous.length + data.length <= 1048576) return previous + data;
    overflow = true;
    return "";
  };
  try {
    let code;
    try {
      process = await host.spawn(program, { args, cwd,
        onStdout: data => { stdout = append(stdout, data); },
        onStderr: data => { stderr = append(stderr, data); },
      });
      // A fast refusal can close stdin before SSH reports the reason.
      process.end(payload).catch(() => {});
      code = await Promise.race([
        process.exited,
        new Promise((_, reject) => { timer = setTimeout(reject, timeout); }),
      ]);
    } catch {
      if (process) await process.kill().catch(() => {});
      throw Error(process ? uncertain : "Cannot launch OpenSSH. Check Desktop process access.");
    }
    if (overflow) throw Error(uncertain);
    return { code, stdout, stderr };
  } finally {
    clearTimeout(timer);
  }
}

// OpenSSH owns the private file. Ask it for just the public half, never read
// key files in JavaScript. Random filenames and closed stdin avoid replacement.
export async function generateConnection(host, setup) {
  validateSetup(setup);
  const key = "buzz-server-" + crypto.randomUUID().replaceAll("-", "");
  const keygen = async args => {
    const result = await execute(host, "ssh-keygen", [...args, "-f", key], "", 10000, "~/.ssh");
    if (result.code !== 0) throw Error();
    return result.stdout;
  };
  try {
    await keygen(["-q", "-t", "ed25519", "-N", "", "-C", key]);
    const output = await keygen(["-y", "-P", ""]);
    const [type, blob, comment] = output.trim().split(" ");
    if (type !== "ssh-ed25519" || !matches(blob, publicBlob) || comment !== key) throw Error();
    return { ...setup, key, blob };
  } catch {
    throw Error("Could not prepare the SSH key. Check ssh-keygen and this computer’s ~/.ssh permissions. Check for leftover files named " + key + " and " + key + ".pub.");
  }
}

export async function exchange(host, connection, action, fields = {}) {
  const direct = typeof connection !== "string";
  const args = ["-T", "-S", "none", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
    "-oUpdateHostKeys=no", "-oIdentitiesOnly=yes", "-oForwardAgent=no", "-oForwardX11=no",
    "-oClearAllForwardings=yes", "-oPermitLocalCommand=no", "-oConnectTimeout=10"];
  if (direct) {
    instructions(connection);
    // -i skips missing files and can fall back to default keys. Set IdentityFile
    // explicitly and bypass config, certificates and the authentication agent.
    args.push("-F", "none", "-oIdentityAgent=none", "-oCertificateFile=none",
      "-oPreferredAuthentications=publickey", "-oIdentityFile=~/.ssh/" + connection.key,
      "-p", connection.port, "-l", connection.login, "--", connection.address);
  } else {
    if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$/.test(connection))
      throw Error("Enter the name after Host, for example buzz-lab, not user@host. Use up to 128 letters, numbers, dots, underscores or hyphens, starting with a letter or number.");
    args.push("--", connection);
  }
  args.push("buzz-server-desktop-v1");
  const payload = JSON.stringify({ ...fields, protocol: 1, action });
  if (new TextEncoder().encode(payload).length > 131072) throw Error("The request exceeds 128 KiB.");
  const { code, stdout, stderr } = await execute(host, "ssh", args, payload, action === "probe" ? 20000 : 300000);
  const data = decode(code, stdout, stderr, action, direct);
  if (direct && action === "probe" && (Object.keys(data.grants).length !== connection.pairs.length ||
      connection.pairs.some(p => data.grants[p.id] !== p.account)))
    throw Error("The server returned different permissions. Check the restricted key entry with the operator.");
  return data;
}

function checkRequest(agent, result, full) {
  if (!result || result.identity !== agent.identity || !/^[0-9a-f]{64}$/.test(agent.identity) ||
      typeof result.owner !== "string" || !/^[0-9a-f]{64}$/.test(result.owner) || result.owner === agent.identity ||
      typeof result.conditions !== "string" ||
      (full ? result.conditions !== "" : !/^kind=0(&created_at<[1-9][0-9]{0,9})?$/.test(result.conditions)))
    throw Error("Unexpected agent key, owner or scope. Refresh and check both public keys.");
}

// A page may request only the native, fixed NIP-OA signature for the displayed key.
// Never sign a host-supplied digest or pass a mismatched proof back to the host.
export async function signFull(host, agent, result, signal) {
  checkRequest(agent, result, true);
  if (typeof host.prepareRemoteAgentAuthorization !== "function")
    throw Error("This Desktop cannot sign full grants. Update Desktop or use Profile-only.");
  let tag;
  try {
    signal.throwIfAborted();
    tag = await host.prepareRemoteAgentAuthorization(agent.identity, signal);
    signal.throwIfAborted();
  } catch {
    throw Error("Desktop signing was canceled or failed. Check your signed-in identity. No grant was sent.");
  }
  if (!Array.isArray(tag) || tag.length !== 4 || tag[0] !== "auth" || tag[2] !== "" ||
      typeof tag[3] !== "string" || !/^[0-9a-f]{128}$/.test(tag[3]))
    throw Error("Desktop returned an invalid full ownership proof. No grant was sent.");
  if (tag[1] !== result.owner)
    throw Error("The signed-in identity differs from this agent’s owner. No grant was sent.");
  return tag;
}

export function apply(ctx) {
  const { createElement: h, useState } = ctx.react;
  const row = { display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 };
  const spread = { ...row, justifyContent: "space-between" };
  const stack = { display: "grid", gridTemplateColumns: "minmax(0, 1fr)", gap: 12, minWidth: 0 };
  const line = "1px solid var(--border-standard, color-mix(in srgb, currentColor 20%, transparent))";
  const subtle = "var(--affordance-subtle, color-mix(in srgb, currentColor 5%, transparent))";
  const muted = { color: "var(--text-subtle, inherit)", fontSize: 14 };
  const card = { ...stack, padding: 16, borderRadius: 12, border: line };
  const field = { font: "inherit", color: "inherit", background: "transparent", padding: "8px 12px",
    border: "1px solid var(--border-prominent, currentColor)", borderRadius: 8, minWidth: 0, maxWidth: "100%" };
  const primary = { ...field, background: "var(--affordance-prominent, CanvasText)",
    color: "var(--text-on-prominent, Canvas)", borderColor: "transparent" };
  const heading = { fontSize: 18, fontWeight: 650, lineHeight: 1.3, margin: 0 };
  const label = (name, child) => h("label", { style: { ...stack, gap: 6 } }, name, child);
  const badge = (text, tone) => h("span", { style: { padding: "3px 10px", borderRadius: 20,
    fontSize: 13, fontWeight: 600, background: tone ? `var(--affordance-${tone}, ${subtle})` : subtle,
    color: tone ? `var(--text-${tone}, inherit)` : "inherit" } }, text);
  const pageStyles = `
    .buzz-remote :is(button, summary) { cursor: pointer; font-weight: 550; }
    .buzz-remote button:disabled { cursor: default; opacity: .5; }
    .buzz-remote :is(button:enabled, summary):hover { text-decoration: underline; }
    .buzz-remote :focus-visible { outline: 2px solid var(--border-focus, currentColor); outline-offset: 2px; }
    .buzz-remote :is(p, h3) { margin: 0; }
    .buzz-remote details > summary { padding-block: 5px; list-style: disclosure-closed inside; }
    .buzz-remote details[open] > summary { list-style-type: disclosure-open; margin-bottom: 10px; }
    .buzz-remote .agent > summary { display: flex; align-items: center; gap: 12px; padding: 14px 16px; }
    .buzz-remote .agent > summary::-webkit-details-marker { display: none; }
    .buzz-remote .agent > summary::after { content: ''; width: 7px; height: 7px; margin: 0 4px;
      border: solid currentColor; border-width: 0 2px 2px 0; transform: rotate(45deg); flex: none; }
    .buzz-remote .agent[open] > summary { background: ${subtle}; margin: 0; border-bottom: ${line}; border-radius: 11px 11px 0 0; }
    .buzz-remote .agent[open] > summary::after { transform: rotate(225deg); }
    .buzz-remote .agent { border: ${line}; border-radius: 12px; }
    .buzz-remote .agent[open] { border-color: var(--border-prominent, currentColor); }
    .buzz-remote .agent > div > details { border-top: ${line}; padding-top: 6px; }
    .buzz-remote .agent > div > details[open] { display: grid; gap: 8px; }
    .buzz-remote .agent > div > details[open] > summary { margin: 0; }
    .buzz-remote .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  `;

  function Authorization({ connection, pane, busy }) {
    const titleRef = ctx.react.useRef(null);
    const feedbackRef = ctx.react.useRef(null);
    const [copy, setCopy] = useState(null);
    const [expanded, setExpanded] = useState(!ctx.host.writeClipboardText);
    const commands = instructions(connection);
    const passed = connection.lastTest === "passed";
    ctx.react.useLayoutEffect(() => {
      pane.current.scrollTop = 0;
      titleRef.current.focus({ preventScroll: true });
    }, [pane]);
    ctx.react.useLayoutEffect(() => {
      if (copy?.message) feedbackRef.current?.scrollIntoView?.({ block: "nearest" });
    }, [copy]);

    function command(title, value, collapsible = false) {
      const current = copy?.title === title;
      async function copyText() {
        setCopy({ title, pending: true });
        try {
          await ctx.host.writeClipboardText(value);
          setCopy({ title, message: title + " copied." });
        } catch {
          if (collapsible) setExpanded(true);
          setCopy({ title, failed: true, message: "Copy failed. Select and copy the " + title.toLowerCase() + " manually." });
        }
      }
      const text = h("pre", { tabIndex: 0, "aria-label": title,
        onFocus: event => window.getSelection()?.selectAllChildren(event.currentTarget),
        style: { margin: 0, padding: 10, background: subtle, borderRadius: 8, fontSize: 13,
          whiteSpace: "pre-wrap", overflowWrap: "anywhere", userSelect: "all" } }, value);
      return h("div", { style: { ...stack, gap: 6 } },
        !collapsible && text,
        ctx.host.writeClipboardText && h("div", { style: row },
          h("button", { type: "button", style: field, disabled: busy || copy?.pending, onClick: copyText },
            "Copy " + title.toLowerCase()),
          h("span", { role: "status", ref: current ? feedbackRef : null,
            style: { fontSize: 14, flex: "1 1 160px", color: current && copy.failed ? "var(--text-danger, inherit)" : "inherit" } },
            current && copy.message)),
        collapsible && ctx.host.writeClipboardText && h("div", null,
          h("button", { type: "button", "aria-expanded": expanded, onClick: () => setExpanded(!expanded),
            style: { ...muted, padding: "4px 0", border: 0, background: "transparent" } },
            expanded ? "Hide full command" : "Show full command")),
        collapsible && expanded && text);
    }
    return h("div", { style: stack },
      h("h2", { style: heading, tabIndex: -1, ref: titleRef },
        (passed ? "Test access to " : "Authorize access to ") + destination(connection)),
      h("details", { open: !passed },
        h("summary", null, "Setup instructions"),
        h("div", { style: stack },
          h("h3", null, "1. Sign in from this computer"),
          h("p", null, "Run this in a local terminal with your operator login. ",
            h("strong", null, "Verify any new host fingerprint with the administrator before accepting it. Stop if it changed.")),
          command("Login command", commands.login),
          h("h3", { style: { borderTop: line, paddingTop: 12 } }, "2. Grant access on the server"),
          h("p", null, "Check the permissions below. Run the setup command in Bash on the server to append one restricted key to ~/.ssh/authorized_keys. Wait for “Key added”, then test here."),
          h("div", { style: { ...stack, gap: 4, background: subtle, borderRadius: 8, padding: 12 } },
            h("strong", null, destination(connection)),
            h("code", null, connection.launcher),
            h("span", { style: muted }, "Agent ID → Linux account"),
            ...connection.pairs.map(p => h("code", { key: p.id }, p.id + " → " + p.account))),
          command("Setup command", commands.install, true),
          h("details", null, h("summary", null, "Prefer to edit authorized_keys yourself?"),
            command("Restricted entry", commands.entry)))));
  }

  function Page() {
    const [name, setName] = useState("");
    const [saved, setSaved] = useState(savedConnections);
    const [storageError, setStorageError] = useState(false);
    const [connection, select] = useState(null);
    const [draft, setDraft] = useState(null);
    const pane = ctx.react.useRef(null);
    const alias = connection ? destination(connection) : name;
    const [target, setTarget] = useState(null);
    const [agents, setAgents] = useState([]);
    const [unavailable, setUnavailable] = useState(null);
    const [busy, setBusy] = useState(false);
    const [noticeFor, setNoticeFor] = useState(null);
    const [createOpen, setCreateOpen] = useState(false);
    const [notice, setNotice] = useState("");
    const [edit, setEdit] = useState(null);
    const [profile, setProfile] = useState(null);
    const [confirmation, confirm] = useState(null);
    const [grant, setGrant] = useState(null);
    const creationResult = ctx.react.useRef(null);
    ctx.react.useEffect(() => {
      if (!busy && notice) creationResult.current?.scrollIntoView?.({ block: "nearest" });
    }, [busy, notice]);
    const signing = ctx.react.useRef(null);
    ctx.react.useEffect(() => () => signing.current?.abort(), []);
    const canSign = agent => agent.configuration.full_ownership_supported === true &&
      typeof ctx.host.prepareRemoteAgentAuthorization === "function";
    const button = (name, click, disabled = false) => h("button", {
      type: "button", style: field, disabled: busy || disabled, onClick: click,
    }, name);
    function reset() {
      setCreateOpen(false); setNoticeFor(null);
      setTarget(null); setAgents([]); setUnavailable(null); setEdit(null); setGrant(null); setProfile(null); confirm(null);
    }
    async function run(work, destination = null, progress = "Contacting " + alias + "…") {
      if (busy) return;
      setBusy(true); setNoticeFor(destination); setNotice(progress);
      try { await work(); } catch (error) { setNotice(error.message); }
      finally { setBusy(false); }
    }
    const send = (action, fields) => exchange(ctx.host, connection || name, action, fields);
    async function refresh() {
      const result = await send("list");
      setAgents(result.agents); setUnavailable(result.unavailable);
      confirm(null); setEdit(null); setGrant(null); setProfile(null);
    }
    const probe = () => run(async () => {
      reset();
      let info;
      try {
        info = await send("probe");
      } finally {
        if (connection) {
          const lastTest = info ? "passed" : "failed";
          remember(savedConnections().map(c => c.key === connection.key ? { ...c, lastTest } : c));
        }
      }
      setTarget(info);
      setNotice("Connected to Buzz Server " + info.version + ". This test doesn’t check whether agents can reply.");
    });
    function ref({ id, identity, revision }) { return { id, identity, revision }; }
    function act(action, agent, fields = {}, consent = null) {
      // Creation belongs to this draft, not to the new (initially collapsed) row.
      const destination = action === "create" ? agent : agent.id;
      return run(async () => {
        if (action === "owner-enroll" && consent) {
          const controller = new AbortController();
          signing.current = controller;
          setGrant(null);
          try {
            const current = await send("owner-request", { ...ref(agent), full: true });
            checkRequest(agent, current, true);
            if (current.owner !== consent.owner) throw Error("The owner changed. Refresh and check both keys.");
            const tag = await signFull(ctx.host, agent, current, controller.signal);
            fields = { full: true, tag };
          } finally {
            signing.current = null;
          }
        }
        if (action.startsWith("prompt-")) {
          const { prompt_revision, previous_prompt_revision } = agent.deployment;
          fields = { ...fields, prompt_revision, previous_prompt_revision };
        }
        const result = await send(action, { ...(agent.identity ? ref(agent) : { id: agent.id }), ...fields });
        if (action === "profile-show") {
          setEdit(null); setProfile({ agent, ...result.profile });
          setNotice("Loaded the configured public profile for " + agent.id + ".");
          return;
        }
        if (action === "owner-request") {
          checkRequest(agent, result, fields.full === true);
          setGrant({ agent, result }); setNotice("Verify the agent and owner public keys before signing."); return;
        }
        setEdit(null); setProfile(null); confirm(null); setGrant(null);
        await refresh();
        setNotice(action === "create" ? "Created and stopped. Complete provider setup in an operator terminal." :
          action === "owner-enroll" ? "Ownership installed. Start the agent to publish its profile." :
          action === "owner-clear" ? "Grant cleared locally. Start the agent to publish. Copies remain usable." :
          action === "delete" ? "Removed from management. Private state and history were retained." :
          "Host confirmed " + action + " for " + agent.id + ".");
      }, destination);
    }
    function profileEditor(agent) {
      function input(name, title, type = "text") {
        return label(title, h("input", { style: field, type, name, required: name === "name", defaultValue: profile[name] }));
      }
      return h("form", { style: card, autoComplete: "off", onSubmit: event => {
        event.preventDefault();
        act("profile-set", agent, { profile: Object.fromEntries(new FormData(event.currentTarget)) });
      } },
      h("h3", null, "Edit public profile"),
      input("name", "Display name"),
      label("Description", h("textarea", { style: field, name: "about", defaultValue: profile.about })),
      input("avatar", "Avatar HTTPS URL", "url"),
      h("p", null, "Saving restarts a running agent. A stopped agent publishes the change on its next start."),
      h("div", { style: row }, h("button", { style: field, type: "submit", disabled: busy }, "Save profile"),
        button("Cancel", () => setProfile(null))));
    }
    function promptControls(agent) {
      const deployment = agent.deployment;
      return h("details", null, h("summary", null, "Prompt revisions"),
        deployment.selected_worker ? h("form", { key: deployment.prompt_revision ?? "configured",
          style: stack, autoComplete: "off", onSubmit: event => {
          event.preventDefault();
          const prompt = new FormData(event.currentTarget).get("prompt");
          event.currentTarget.reset();
          act("prompt-activate", agent, { prompt });
        } },
        h("div", { style: { overflowWrap: "anywhere" } },
          "Current snapshot " + (deployment.prompt_revision ?? "none") +
          " · Previous snapshot " + (deployment.previous_prompt_revision ?? "none")),
        h("p", null, "An approved snapshot overrides the configured prompt. Changing it restarts a running worker. Keep credentials out of prompts."),
        label("New prompt snapshot", h("textarea", { style: field, rows: 5, required: true, name: "prompt", spellCheck: false })),
        h("div", { style: row },
          h("button", { style: field, type: "submit", disabled: busy }, "Approve and activate"),
          button("Restore previous prompt", () => confirm({ agent, action: "prompt-rollback" }), !deployment.previous_prompt_revision),
          button("Use configured prompt", () => confirm({ agent, action: "prompt-clear" }), !deployment.prompt_revision))) :
          h("p", null, "Upgrade the worker before managing prompt snapshots."));
    }
    function editor(agent) {
      const input = (name, title, required = true, type = "text") =>
        label(title, h("input", { style: field, required, name, type, autoComplete: "off" }));
      return h("form", { key: agent.id, style: card, autoComplete: "off", onSubmit: event => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        const mode = form.get("policy");
        const definition = { relay_url: form.get("relay"), owner: form.get("owner"),
          prompt: form.get("prompt"), profile: { name: form.get("name"), about: form.get("about"), avatar: form.get("avatar") } };
        const harness = form.get("harness");
        if (!agent.identity && harness && harness !== "goose") definition.harness = harness;
        if (mode) definition.sender_policy = { mode, allowlist: mode === "allowlist" ?
          form.get("keys").trim().split(/\s+/) : [] };
        act(agent.identity ? "configure" : "create", agent, { definition });
      } },
      h("h3", null, (agent.identity ? "Replace configuration for " : "Create ") + agent.id),
      agent.identity && h("p", null, "Supply the complete profile and prompt. A running agent will restart. An approved prompt snapshot stays active."),
      agent.identity ? h("p", null, "Harness stays " + harnessNames[agent.configuration.harness] + ".") :
        label("Harness (alternatives to Goose require preinstalled host tools)", h("select", { name: "harness", style: field },
          ...Object.entries(harnessNames).filter(([id]) => id === "goose" ||
            (Array.isArray(target.harnesses) && target.harnesses.includes(id)))
            .map(([id, name]) => h("option", { key: id, value: id }, id === "goose" ? name : name + " (experimental)")))),
      input("name", "Display name"), input("about", "Description", false), input("avatar", "Avatar HTTPS URL", false, "url"),
      input("relay", "Relay URL (wss)"), input("owner", "Principal public key (64 lowercase hex characters)"),
      label("System prompt", h("textarea", { style: field, rows: 5, required: true, name: "prompt", spellCheck: false })),
      label("Who may prompt this agent in joined channels?", h("select", { name: "policy", style: field },
        agent.identity && h("option", { value: "" }, "Keep previous policy"),
        h("option", { value: "owner-only" }, "Principal and verified siblings"),
        h("option", { value: "allowlist" }, "Also allow listed keys"),
        h("option", { value: "anyone" }, "Anyone in joined channels"))),
      input("keys", "Additional public keys, separated by spaces (allowlist only)", false),
      h("p", null, "Buzz ACP automatically approves tool requests offering allow_once, even with dont-ask. Trust the tools and account access before running unattended."),
      h("p", null, "Provider credentials stay on the host. The principal key sets sender policy. Public owner signing is optional after creation."),
      createOpen && noticeFor === agent && feedback,
      h("div", { style: row }, h("button", { type: "submit", style: field, disabled: busy },
        agent.identity ? "Replace configuration" : "Create stopped agent"), button("Cancel", () => {
          if (noticeFor === agent) setNotice("");
          setEdit(null);
        })));
    }
    function grantStatus(grant) {
      if (!grant) return null;
      const cutoff = grant.expires && new Date(grant.expires * 1000).toISOString();
      return h("p", null, {
        permanent: grant.scope === "full" ? "Full ownership · permanent" : "Profile-only ownership · permanent",
        temporary: "Profile-only ownership until " + cutoff,
        expired: "Owner grant expired at " + cutoff + ". New profiles omit it.",
        legacy: "Earlier temporary grant. Cutoff unknown. Sign again for permanent ownership.",
        upgrade_required: "Upgrade the worker before the existing grant expires to avoid startup failure.",
        pending: "Interrupted enrollment. Retry installation or clear the grant while stopped.",
        invalid: "Invalid owner grant. Replace or clear it while stopped.",
      }[grant.state]);
    }
    function ownership({ agent, result }) {
      if (result.conditions === "") {
        return h("form", { style: card, key: agent.identity + result.owner, onSubmit: event => {
          event.preventDefault();
          if (new FormData(event.currentTarget).get("trust") === "yes")
            act("owner-enroll", agent, {}, result);
        } },
        h("strong", null, "Full ownership · all event kinds · no expiry"),
        h("code", { style: { overflowWrap: "anywhere" } }, "Agent on " + alias + " · " + agent.identity),
        h("code", { style: { overflowWrap: "anywhere" } }, "Owner · " + result.owner),
        h("p", null, "This publicly links the keys. Anyone controlling the agent key can use this grant indefinitely to direct your Buzz coding agents to run commands and may gain read and write access on your NIP-AA relays. Clearing or switching cannot revoke copies."),
        h("label", null, h("input", { name: "trust", type: "checkbox", value: "yes", required: true, disabled: busy }),
          " I checked both keys and trust this host and agent with full ownership."),
        h("div", { style: row },
          h("button", { type: "submit", style: field, disabled: busy }, "Sign and install full ownership"),
          button("Profile-only", () => act("owner-request", agent)),
          button("Cancel", () => setGrant(null))));
      }
      const permanent = result.conditions === "kind=0";
      const deadline = Number(result.conditions.split("<")[1]);
      return h("div", { style: card },
      h("strong", null, "Profile-only ownership"),
      canSign(agent) ? button("Full ownership", () => act("owner-request", agent, { full: true })) :
        h("p", null, "Full ownership requires a compatible Desktop, CLI and worker. Upgrade them to sign in Desktop."),
      h("p", null, "Sign the request on your own device. Switching to profile-only cannot revoke an earlier full grant."),
      target.owner_lifetime && h("form", { style: row, onSubmit: event => {
        event.preventDefault();
        const expires = Math.floor(Date.parse(new FormData(event.currentTarget).get("cutoff")) / 1000);
        if (!(expires > Date.now() / 1000 && expires <= 4294967295)) {
          setNotice("Choose a future cutoff before February 7, 2106 at 06:28:16 UTC."); return;
        }
        act("owner-request", agent, { expires });
      } },
      label("Temporary grant cutoff (local time)", h("input", { name: "cutoff", type: "datetime-local", style: field, required: true })),
      h("button", { type: "submit", style: field, disabled: busy }, "Request temporary grant"),
      !permanent && button("Request permanent grant", () => act("owner-request", agent))),
      h("form", { key: result.conditions, onSubmit: event => {
        event.preventDefault();
        let tag;
        try { tag = JSON.parse(new FormData(event.currentTarget).get("tag")); }
        catch { setNotice("Enter the signed auth tag as JSON."); return; }
        if (!Array.isArray(tag) || tag.length !== 4 || tag[0] !== "auth" ||
            tag[1] !== result.owner || tag[2] !== result.conditions) {
          setNotice("The tag must match the owner and lifetime of the displayed request."); return;
        }
        act("owner-enroll", agent, { tag });
      } }, h("strong", null, permanent ? "Permanent grant · no expiry" : "Temporary grant until " + new Date(deadline * 1000).toISOString()), h("p", null, result.notice),
      h("pre", { style: { whiteSpace: "pre-wrap", overflowWrap: "anywhere" } }, JSON.stringify(result, null, 2)),
      label("Signed auth tag only. Never enter a private key.", h("textarea", { name: "tag", style: field, required: true })),
      h("div", { style: row }, h("button", { type: "submit", style: field, disabled: busy }, "Install grant"),
        button("Cancel", () => setGrant(null)))));
    }
    const refreshed = "Agent list refreshed.";
    const creating = noticeFor !== null && typeof noticeFor === "object";
    const feedback = notice && notice !== refreshed && h("div", {
      "aria-hidden": true, ref: creating ? creationResult : null,
      style: { ...muted, padding: "10px 12px", background: subtle, borderRadius: 8 } }, notice);
    const agentCard = agent => h("details", { key: agent.id, className: "agent",
      onToggle: event => {
        if (!event.currentTarget.open && noticeFor === agent.id) setNoticeFor(null);
      } },
      h("summary", null,
        h("span", { style: { ...spread, flex: 1, minWidth: 0 } },
          h("strong", { style: { fontSize: 17 } }, agent.id),
          badge("Service " + agent.service_state, agent.service_state === "active" ? "success" :
            agent.service_state === "failed" ? "danger" : null))),
      h("div", { style: { ...stack, padding: 16 } },
        noticeFor === agent.id && feedback,
        h("div", { style: muted }, "Service account: " + agent.service_account.name + " · revision " + agent.revision),
        grantStatus(agent.configuration.owner_grant),
        agent.desired !== "stopped" && h("small", null, "Stop this agent to change ownership. Start it again to publish the new profile."),
        agent.configuration.profile_change_pending && h("p", { role: "alert" },
          "Interrupted profile change. Retry the same profile at the operator terminal with buzz-server profile set " +
          agent.id + " --file PROFILE.json or use Configure to replace the complete configuration. Start again when ready."),
        h("div", { style: spread },
          h("div", { style: row }, button("Start", () => act("start", agent), agent.desired === "running" && agent.runtime_started),
            button("Stop", () => act("stop", agent))),
          h("div", { style: row },
            button("Edit profile", () => act("profile-show", agent), !!agent.configuration.profile_change_pending),
            button("Configure", () => { setProfile(null); setEdit(agent); }),
            button("Owner signing", () => act("owner-request", agent, canSign(agent) ? { full: true } : {}), agent.desired !== "stopped"))),
        h("p", { style: muted }, "Some actions need separate operator authorization."),
        profile?.agent === agent && profileEditor(agent),
        grant?.agent === agent && ownership(grant), edit === agent && editor(agent),
        h("details", null, h("summary", null, "Agent details"),
          h("strong", null, "Public key"), h("code", { style: { fontSize: 13 } }, agent.identity),
          h("div", null, agent.configuration.harness + " · " + (agent.configuration.sender_policy?.mode ?? "policy pending")
            + " · prompt from " + agent.configuration.prompt_source.replaceAll("_", " ")),
          h("div", null, Object.entries(agent.diagnostics).map(([k,v]) => k + " " + v.outcome +
            (v.stale ? " (historical)" : "")).join(" · "))),
        promptControls(agent),
        h("details", null, h("summary", null, "Provider and worker"),
          h("p", null, "While stopped, use the operator’s own terminal for provider setup or renewal. Never enter credentials here."),
          h("code", null, "buzz-server inference configure " + agent.id),
          ["codex", "claude-code"].includes(agent.configuration.harness) &&
            h("p", null, "Review buzz_thread reply permissions in docs/harnesses.md before starting. Recheck the tool path after switching workers."),
          h("p", null, "Selected worker " + (agent.deployment.selected_worker?.version ?? "version unrecorded")),
          h("div", { style: row },
            button("Upgrade worker", () => confirm({ agent, action: "worker-upgrade" })),
            button("Roll back worker", () => confirm({ agent, action: "worker-rollback" }), !agent.deployment.worker_rollback_available),
            button("Clear owner grant", () => confirm({ agent, action: "owner-clear" }), agent.desired !== "stopped"))),
        confirmation?.agent !== agent ? h("div", { style: { ...row, borderTop: line, paddingTop: 12 } },
          h("button", { type: "button", disabled: busy, style: { ...field, color: "var(--text-danger, inherit)" },
            onClick: () => confirm({ agent, action: "delete" }) }, "Remove " + agent.id)) :
        h("div", { style: { ...row, padding: 12, borderRadius: 8, background: "var(--affordance-warning, " + subtle + ")" } },
          confirmation.action === "owner-clear" ? "Remove the local grant? The next start publishes a profile without it. Copies remain usable." :
          confirmation.action === "delete" ? "Stop and remove " + agent.id + " from " + alias + "? Its private state and account will be retained." :
            "Apply " + confirmation.action + " to " + agent.id + "?",
          button("Confirm", () => act(confirmation.action, agent)), button("Cancel", () => confirm(null)))));
    const page = (...children) => h("main", { ref: pane, className: "buzz-remote", style: { ...stack, gap: 24,
      padding: "clamp(16px, 4%, 32px)", maxWidth: 820, margin: "0 auto", boxSizing: "border-box",
      overflowY: "auto", overflowWrap: "anywhere", maxHeight: "100%", fontSize: 15, lineHeight: 1.45 } },
      h("style", null, pageStyles), h("h1", { style: { ...heading, fontSize: 26 } }, "Remote agents"),
      h("div", { role: "status", className: "sr-only" }, notice),
      storageError && h("p", { role: "alert" }, "Desktop couldn’t save this change. Keep the key filename and connection details before leaving."),
      ...children);
    function back() {
      reset(); setNotice(""); select(null); setDraft(null);
    }
    function remember(list) {
      setSaved(list);
      try {
        localStorage.setItem(savedKey, JSON.stringify(list));
        setStorageError(false);
      } catch {
        setStorageError(true);
      }
    }
    const actionButton = (title, click) => h("button", { type: "button", style: primary,
      disabled: busy, onClick: click }, title);
    const columns = { display: "grid", gap: 10, gridTemplateColumns: "repeat(auto-fit,minmax(min(100%,180px),1fr))" };
    if (!target && draft) {
      const update = change => { setDraft({ ...draft, ...change }); setNotice(""); };
      const input = (title, value, placeholder, change) => label(title, h("input", {
        style: field, spellCheck: false, disabled: busy, value, placeholder,
        onChange: event => change(event.target.value),
      }));
      const launcher = "/home/" + (draft.login || "operator") + "/.local/bin/buzz-server";
      return page(h("section", { style: card },
        h("h2", { style: heading }, "Set up a restricted SSH key"),
        h("div", { style: columns },
          input("Server address", draft.address, "lab.example.org", address => update({ address })),
          input("Operator login", draft.login, "operator", login => update({ login })),
          input("SSH port", draft.port, "22", port => update({ port }))),
        h("div", { style: { ...stack, gap: 4 } },
          input("Buzz Server launcher", draft.launcher, launcher, value => update({ launcher: value })),
          h("p", { style: muted }, "Check the path on the server as the operator with ", h("code", null, "command -v buzz-server"), ".")),
        h("h3", null, "Which agents can this computer manage?"),
        h("p", { style: muted }, "Use an existing dedicated Linux account for each agent. Access includes creating, reconfiguring and deleting the agent, and running its harness with that account’s permissions."),
        ...draft.pairs.map((pair, index) => {
          const change = patch => update({ pairs: draft.pairs.map(p => p === pair ? { ...p, ...patch } : p) });
          return h("div", { key: index, style: { ...columns, alignItems: "end" } },
            input("Agent ID", pair.id, "assistant", id => change({ id })),
            input("Service account", pair.account, "buzz-assistant", account => change({ account })),
            draft.pairs.length > 1 && button("Remove row", () => update({ pairs: draft.pairs.filter(p => p !== pair) })));
        }),
        h("div", null, button("Add another agent", () => update({ pairs: [...draft.pairs, { id: "", account: "" }] }),
          draft.pairs.length >= 32)),
        h("p", null, "OpenSSH will create a separate Ed25519 key without a passphrase in ~/.ssh on this computer. Protect this login. Desktop saves the connection and public key locally. You’ll authorize it on the server next."),
        feedback,
        h("div", { style: row }, actionButton("Generate key", () => run(async () => {
          const created = await generateConnection(ctx.host, { ...draft, launcher: draft.launcher || launcher });
          setNotice(""); select(created); setDraft(null);
          remember([...savedConnections(), created]);
        }, null, "Generating a local key…")), button("Cancel", back))));
    }
    if (!target && connection) {
      return page(h("section", { style: card },
        h(Authorization, { connection, pane, busy }),
        feedback,
        h("div", { style: row }, actionButton("Test connection", probe), button("Back", back)),
        h("details", null, h("summary", null, "Local key and removal"),
          h("div", { style: stack },
            h("code", null, "~/.ssh/" + connection.key),
            h("p", null, "Forgetting removes the saved connection only. To revoke access, remove the matching public key line on the server. Delete the local key and its .pub file separately."),
            h("div", null, button("Forget connection", () => {
              back(); remember(savedConnections().filter(c => c.key !== connection.key));
            }))))));
    }
    if (!target) return page(
      saved.length > 0 && h("section", { style: stack },
        h("h2", { style: heading }, "Saved connections"),
        ...saved.map(c => h("div", { key: c.key, style: spread },
          h("div", null, h("strong", null, destination(c)),
            h("p", { style: muted }, c.pairs.map(p => p.id).join(", ") + " · key …" + c.key.slice(-8))),
          h("div", { style: row },
            badge(c.lastTest === "passed" ? "Last test passed" : c.lastTest === "failed" ? "Last test failed" : "Not yet tested"),
            button(c.lastTest === "passed" ? "Open" : "Resume setup", () => { select(c); setNotice(""); }))))),
      h("section", { style: { ...card, background: subtle } },
        h("h2", { style: heading }, "Connect a server"),
        h("p", null, "Choose a server and the agents this computer can manage. You’ll need an operator login and OpenSSH."),
        h("div", { style: row },
          actionButton("Set up SSH key", () => {
            setNotice(""); setDraft({ address: "", login: "", port: "22", launcher: "", pairs: [{ id: "", account: "" }] });
          }),
          h("a", { style: { ...muted, textDecoration: "underline" },
            href: "https://github.com/j2-ms/buzz-server/blob/main/docs/desktop.md#alternative-using-an-ssh-config-entry",
            target: "_blank", rel: "noopener noreferrer" }, "Manual setup guide"))),
      h("div", { style: { ...row, ...muted, gap: 16 } },
        h("span", { style: { flex: 1, borderTop: line } }), "or", h("span", { style: { flex: 1, borderTop: line } })),
      h("section", { style: stack },
        h("h2", { style: heading }, "Use an existing SSH connection"),
        h("p", { id: "buzz-connection-help", style: muted }, "Enter the name after Host in this computer’s SSH config. For example, if the entry starts with Host buzz-lab, enter buzz-lab."),
        h("form", { style: { ...row, alignItems: "flex-end" }, autoComplete: "off", onSubmit: event => {
          event.preventDefault();
          if (alias) probe();
        } }, h("label", { style: { ...stack, gap: 6, flex: "1 1 220px" } }, "Buzz Server connection",
          h("input", { value: alias, disabled: busy, placeholder: "e.g. buzz-lab", spellCheck: false,
            "aria-describedby": "buzz-connection-help", style: field,
            onChange: event => { setName(event.target.value); setNotice(""); } })),
          h("button", { type: "submit", style: primary, disabled: busy || !alias }, "Test connection")),
        feedback));

    const grants = Object.entries(target.grants);
    const available = unavailable ? grants.filter(([id]) => !Object.hasOwn(unavailable, id) &&
      !agents.some(agent => agent.id === id)) : [];
    const permissions = grants.length ? h("div", { style: stack },
      "These permissions allow changes and deletion. They don’t tell you which agents exist.",
      h("ul", { style: { margin: 0, paddingLeft: 20 } }, ...grants.map(([id, account]) =>
        h("li", { key: id }, id + " · service account: " + account)))) :
      "No agents authorized. Ask the server operator to grant this computer access to an agent.";
    const server = h("section", { style: { ...card, background: subtle, gap: 8 } },
      h("div", { style: spread },
        h("h2", { style: { ...heading, display: "flex", alignItems: "center", gap: 10 } },
          h("svg", { width: 20, height: 20, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
            strokeWidth: 1.8, "aria-hidden": true, style: { flexShrink: 0 } },
            h("rect", { x: 2, y: 3, width: 20, height: 7, rx: 2 }),
            h("rect", { x: 2, y: 14, width: 20, height: 7, rx: 2 }),
            h("path", { d: "M6 6.5h2M6 17.5h2" })), "Server: " + alias),
        button("Change server", back)),
      h("details", null, h("summary", null, "Access details"),
        h("div", { style: stack }, unavailable && permissions,
          connection && h("code", null, "~/.ssh/" + connection.key),
          h("strong", null, "How to remove this computer’s access"),
          "Ask the server operator to verify this computer’s dedicated public key and remove only its entry from authorized_keys. This blocks new connections with that key. Running agents, other keys and open sessions are unaffected. Closing this page does not revoke access.")));
    const refreshButton = h("button", { type: "button", style: unavailable ? field : primary, disabled: busy,
      onClick: () => run(async () => { await refresh(); setNotice(refreshed); }) }, "Refresh agents");
    if (!unavailable) return page(server, h("section", { style: stack },
      h("h2", { style: heading }, "Access on " + alias), feedback, permissions,
      !!grants.length && h("p", { style: muted }, "Refresh to see which agents exist and which you can create."),
      h("div", { style: row }, refreshButton)));

    return page(server,
      h("section", { style: stack },
        h("div", { style: spread }, h("h2", { style: heading }, "Agents"), refreshButton),
        !creating && !agents.some(agent => agent.id === noticeFor) && feedback,
        !agents.length && !Object.keys(unavailable).length && h("div", { style: card },
          h("strong", null, "No existing agents are visible to this computer."),
          h("p", { style: muted }, "Expecting an agent? Refresh agents or ask the operator to check this computer’s access.")),
        ...agents.map(agentCard),
        ...Object.entries(unavailable).map(([id, phase]) => h("div", { key: id, style: card },
          h("div", { style: spread }, h("strong", { style: { fontSize: 17 } }, id),
            phase === "deleted" ? badge("Removed") : badge("Needs recovery", "warning")),
          h("p", { style: muted }, id + (phase === "deleted" ?
            " was removed. Its ID remains reserved." : phase === "deployment_incomplete" ?
            " has an interrupted deployment. Retry the original command with the same inputs or run buzz-server stop " + id +
            " in the operator terminal before refreshing." : " needs operator recovery in the host terminal (" + phase + ")."))))),
      !!available.length && h("details", { style: { borderTop: line, paddingTop: 16 },
        onToggle: event => setCreateOpen(event.currentTarget.open) },
        h("summary", { style: heading }, "Create an agent"),
        h("div", { style: stack }, h("p", { style: muted }, "Choose an authorized ID. Creation may need separate operator authorization."),
          ...available.map(([id, account]) => h("div", { key: id, style: stack },
            h("div", { style: spread }, h("span", null, "Allowed agent ID: " + id + " · service account: " + account),
              button("Create " + id + " on " + account, () => {
                if (creating) setNotice("");
                setEdit({ id });
              })),
            edit && !edit.identity && edit.id === id && editor(edit))))),
      creating && (!createOpen || noticeFor !== edit) && feedback);
  }
  ctx.pages.register({ id: "main", title: "Remote agents", primary: true, component: Page });
}
