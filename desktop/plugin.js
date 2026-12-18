// Buzz API v1. All agent state belongs to the host. Only this page's current
// selection and transient form data live in React.
export const inject = ["react", "pages", "host"];

const uncertain = "The host did not confirm the result. Refresh before retrying.";
const harnessNames = { goose: "Goose", codex: "Codex", pi: "Pi", "claude-code": "Claude Code" };
const incompatible = "Buzz Server is missing or incompatible. Check the forced command and CLI version.";

function decode(code, stdout, stderr, action) {
  if (code === 255) {
    if (/host key verification failed|host identification has changed|host key is known|host key has changed/i.test(stderr))
      throw Error("Host identity could not be verified. Check its fingerprint with the operator.");
    if (/permission denied|authentication failed|no supported authentication/i.test(stderr))
      throw Error("SSH access denied. Ask the operator to check this computer’s public key and the login in your SSH config.");
    if (/could not resolve hostname|name or service not known|getaddrinfo failed/i.test(stderr))
      throw Error("Server not found. Check the Host name in your SSH config and the server address in HostName.");
    throw Error("SSH connection failed. Check the alias and network. " + uncertain);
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

export async function exchange(host, alias, action, fields = {}) {
  if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$/.test(alias))
    throw Error("Enter the name after Host, for example buzz-lab, not user@host. Use up to 128 letters, numbers, dots, underscores or hyphens, starting with a letter or number.");
  const args = ["-T", "-S", "none", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
    "-oUpdateHostKeys=no", "-oIdentitiesOnly=yes", "-oForwardAgent=no", "-oForwardX11=no",
    "-oClearAllForwardings=yes", "-oPermitLocalCommand=no", "-oConnectTimeout=10",
    "--", alias, "buzz-server-desktop-v1"];
  const payload = JSON.stringify({ ...fields, protocol: 1, action });
  if (new TextEncoder().encode(payload).length > 131072) throw Error("The request exceeds 128 KiB.");
  let stdout = "", stderr = "", timer, process, overflow = false;
  const append = (previous, data) => {
    if (previous.length + data.length <= 1048576) return previous + data;
    overflow = true;
    return "";
  };
  try {
    let code;
    try {
      process = await host.spawn("ssh", { args,
        onStdout: data => { stdout = append(stdout, data); },
        onStderr: data => { stderr = append(stderr, data); },
      });
      // A fast refusal can close stdin before SSH reports the reason.
      process.end(payload).catch(() => {});
      code = await Promise.race([
        process.exited,
        new Promise((_, reject) => { timer = setTimeout(reject, action === "probe" ? 20000 : 300000); }),
      ]);
    } catch {
      if (process) await process.kill().catch(() => {});
      throw Error(process ? uncertain : "Cannot launch OpenSSH. Check Desktop process access.");
    }
    if (overflow) throw Error(uncertain);
    return decode(code, stdout, stderr, action);
  } finally {
    clearTimeout(timer);
  }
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
  const row = { display: "flex", flexWrap: "wrap", alignItems: "center", gap: 10 };
  const stack = { display: "grid", gap: 12, minWidth: 0 };
  const card = { ...stack, padding: 16, borderRadius: 12, border: "1px solid currentColor" };
  const field = { font: "inherit", color: "inherit", background: "transparent", padding: 8,
    border: "1px solid currentColor", borderRadius: 6, minWidth: 0 };
  const label = (name, child) => h("label", { style: { ...stack, gap: 4 } }, name, child);

  function Page() {
    const [alias, setAlias] = useState("");
    const [target, setTarget] = useState(null);
    const [agents, setAgents] = useState([]);
    const [unavailable, setUnavailable] = useState(null);
    const [busy, setBusy] = useState(false);
    const [notice, setNotice] = useState("");
    const [edit, setEdit] = useState(null);
    const [profile, setProfile] = useState(null);
    const [confirmation, confirm] = useState(null);
    const [grant, setGrant] = useState(null);
    const signing = ctx.react.useRef(null);
    ctx.react.useEffect(() => () => signing.current?.abort(), []);
    const canSign = agent => agent.configuration.full_ownership_supported === true &&
      typeof ctx.host.prepareRemoteAgentAuthorization === "function";
    const button = (name, click, disabled = false) => h("button", {
      type: "button", style: { ...field, cursor: "pointer" }, disabled: busy || disabled, onClick: click,
    }, name);
    function reset() {
      setTarget(null); setAgents([]); setUnavailable(null); setEdit(null); setGrant(null); setProfile(null); confirm(null);
    }
    async function run(work) {
      if (busy) return;
      setBusy(true); setNotice("Contacting " + alias + "…");
      try { await work(); } catch (error) { setNotice(error.message); }
      finally { setBusy(false); }
    }
    const send = (action, fields) => exchange(ctx.host, alias, action, fields);
    async function refresh() {
      const result = await send("list");
      setAgents(result.agents); setUnavailable(result.unavailable);
      confirm(null); setEdit(null); setGrant(null); setProfile(null);
    }
    const probe = () => run(async () => {
      reset();
      const info = await send("probe");
      setTarget(info);
      setNotice("Connected to Buzz Server " + info.version + ". This test doesn’t check whether agents can reply.");
    });
    function ref({ id, identity, revision }) { return { id, identity, revision }; }
    function act(action, agent, fields = {}, consent = null) {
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
      });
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
      h("div", { style: row }, h("button", { type: "submit", style: field, disabled: busy },
        agent.identity ? "Replace configuration" : "Create stopped agent"), button("Cancel", () => setEdit(null))));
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
    const agentCard = agent => h("section", { key: agent.id, style: card },
      h("div", { style: row }, h("strong", null, agent.id), agent.service_state, " · " + agent.service_account.name,
        " · revision " + agent.revision),
      h("code", { style: { overflowWrap: "anywhere" } }, agent.identity),
      h("div", null, agent.configuration.harness + " · " + (agent.configuration.sender_policy?.mode ?? "policy pending")
        + " · prompt from " + agent.configuration.prompt_source.replaceAll("_", " ")),
      h("div", null, Object.entries(agent.diagnostics).map(([k,v]) => k + " " + v.outcome +
        (v.stale ? " (historical)" : "")).join(" · ")),
      grantStatus(agent.configuration.owner_grant),
      agent.desired !== "stopped" && h("small", null, "Stop this agent to change ownership. Start it again to publish the new profile."),
      agent.configuration.profile_change_pending && h("p", { role: "alert" },
        "Interrupted profile change. Retry the same profile at the operator terminal with buzz-server profile set " +
        agent.id + " --file PROFILE.json or use Configure to replace the complete configuration. Start again when ready."),
      h("div", { style: row }, button("Start", () => act("start", agent), agent.desired === "running" && agent.runtime_started),
        button("Stop", () => act("stop", agent)),
        button("Edit profile", () => act("profile-show", agent), !!agent.configuration.profile_change_pending),
        button("Configure", () => { setProfile(null); setEdit(agent); }),
        button("Owner signing", () => act("owner-request", agent, canSign(agent) ? { full: true } : {}), agent.desired !== "stopped"),
        button("Remove", () => confirm({ agent, action: "delete" }))),
      profile?.agent === agent && profileEditor(agent),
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
      confirmation?.agent === agent && h("div", { style: row },
        confirmation.action === "owner-clear" ? "Remove the local grant? The next start publishes a profile without it. Copies remain usable." :
        confirmation.action === "delete" ? "Stop and remove this agent? Its private state and account will be retained." :
          "Apply " + confirmation.action + " to " + agent.id + "?",
        button("Confirm", () => act(confirmation.action, agent)), button("Cancel", () => confirm(null))),
      grant?.agent === agent && ownership(grant), edit === agent && editor(agent));
    return h("main", { style: { ...stack, padding: 24, maxWidth: 820, margin: "0 auto", overflowY: "auto", maxHeight: "100%" } },
      h("h1", null, "Remote agents"),
      !target && h("section", { style: stack },
        h("strong", null, "Connect a server"),
        h("span", null, "Give this computer access to specific agents. A normal server login isn’t enough. Use a separate, restricted SSH key."),
        h("a", { href: "https://github.com/j2-ms/buzz-server/blob/main/docs/desktop.md#grant-access",
          target: "_blank", rel: "noopener noreferrer" }, "Set up SSH access for Buzz Desktop")),
      h("strong", null, "Use an existing SSH connection"),
      h("span", { id: "buzz-connection-help" }, "Enter the name after Host in this computer’s SSH config. For example, if the entry starts with Host buzz-lab, enter buzz-lab."),
      h("form", { style: { ...row, alignItems: "flex-end" }, autoComplete: "off", onSubmit: event => {
        event.preventDefault();
        if (alias) probe();
      } },
        label("Buzz Server connection", h("input", { value: alias, disabled: busy, placeholder: "e.g. buzz-lab",
          "aria-describedby": "buzz-connection-help", style: field, spellCheck: false,
          onChange: event => { reset(); setAlias(event.target.value); setNotice(""); } })),
        h("button", { type: "submit", style: field, disabled: busy || !alias }, "Test connection"),
        target && button("Refresh agents", () => run(async () => { await refresh(); setNotice("Connected to " + alias + "."); }))),
      h("div", { role: "status", style: { overflowWrap: "anywhere" } }, notice),
      target && !unavailable && h("section", { style: { ...card, overflowWrap: "anywhere" } },
        h("strong", null, "Access on " + alias),
        Object.keys(target.grants).length ? h("div", null,
          "This computer may manage these agent IDs, including changing or deleting agents. This is a permission list, not a list of existing agents.",
          h("ul", null, ...Object.entries(target.grants).map(([id, account]) =>
            h("li", { key: id }, id + " · service account: " + account))),
          "Choose Refresh agents to see which agents exist and which you can create.") :
          "No agents authorized. Ask the server operator to grant this computer access to an agent."),
      unavailable && agents.length > 0 && h("strong", null, "Existing agents visible to this computer"),
      unavailable && !agents.length && !Object.keys(unavailable).length &&
        h("div", null, h("strong", null, "No existing agents are visible to this computer."),
          " Expecting an agent? Refresh agents or ask the operator to check this computer’s access."),
      target && h("small", null, "Some actions need separate operator authorization."),
      ...agents.map(agentCard),
      unavailable && Object.entries(unavailable).map(([id, phase]) => h("p", { key: id }, id + (phase === "deleted" ?
        " was removed. Its ID remains reserved." : phase === "deployment_incomplete" ?
        " has an interrupted deployment. Retry the original command with the same inputs or run buzz-server stop " + id +
        " in the operator terminal before refreshing." : " needs operator recovery in the host terminal (" + phase + ")."))),
      target && unavailable && Object.entries(target.grants)
        .filter(([id]) => !Object.hasOwn(unavailable, id) && !agents.some(a => a.id === id))
        .map(([id, account]) => h("div", { key: id, style: { ...card, overflowWrap: "anywhere" } },
          h("span", null, "Allowed agent ID: " + id + " · service account: " + account),
          button("Create " + id + " on " + account, () => setEdit({ id })))),
      edit && !edit.identity && editor(edit),
      target && h("details", { style: { overflowWrap: "anywhere" } }, h("summary", null, "How to remove this computer’s access"),
        "Ask the server operator to verify this computer’s dedicated public key and remove only its entry from authorized_keys. This blocks new connections with that key. Running agents, other keys and open sessions are unaffected. Closing this page does not revoke access."));
  }
  ctx.pages.register({ id: "main", title: "Remote agents", primary: true, component: Page });
}
