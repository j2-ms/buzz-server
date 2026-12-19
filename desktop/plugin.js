// Buzz API v1. One process permission, no shell or credential-bearing arguments.
export const inject = ["react", "pages", "host"];

const harnessNames = { goose: "Goose", codex: "Codex", pi: "Pi", "claude-code": "Claude Code" };
const uncertain = "The host did not confirm the result. Refresh before retrying.";
const messages = {
  desktop_missing: "Cannot start Tailscale. Check the CLI on your PATH and approve the plugin’s process permission.",
  desktop_offline: "Tailscale is disconnected. Sign in and connect on this computer, then retry.",
  desktop_unreachable: "Cannot reach Buzz Server. Run buzz-server desktop status on the host and check tailnet access to TCP 47638.",
  desktop_policy: "Access blocked by Tailscale. Check tailnet policy for TCP 47638.",
  desktop_host: "The saved Tailscale identity no longer matches. Verify the host with its operator before pairing again.",
  desktop_unverified: "Cannot verify Buzz Server. Check the host and this Desktop’s approval with the operator.",
  desktop_incompatible: "Missing or incompatible Buzz Server. Check the host’s Desktop service and plugin versions.",
  desktop_storage: "Cannot access saved connections. Check Web Crypto and IndexedDB availability on this Desktop.",
  desktop_denied: "Access denied. Check approval and agent permissions with the host operator.",
  desktop_pending: "Still waiting for approval on the host.",
  desktop_busy: "The host is busy. Wait a moment, then retry.",
  desktop_request: "Check the form and plugin version.",
  desktop_stale: "Another client changed the agent. Refresh first.",
  desktop_restart: "The host CLI changed. Run buzz-server desktop restart on the host, then retry.",
  account_command_failed: "Host action failed. Check existing sudo authorization in an operator terminal. " + uncertain,
  account_binding: "The dedicated account is unavailable or changed. Run buzz-server doctor --account ACCOUNT on the host.",
  account_incomplete: "Complete the interrupted operation from the operator terminal, then refresh.",
  configuration_incomplete: "Finish the interrupted configuration in the operator terminal using the original inputs, then refresh.",
  deployment_incomplete: "Finish the interrupted deployment in the operator terminal, then refresh.",
  already_exists: "This ID has managed or retained data. Choose a different ID.",
  local_failure: "Check the agent in the operator terminal. " + uncertain,
  prerequisite_missing: "Ask the host operator to check the selected harness and ACP adapter in docs/harnesses.md.",
  stop_required: "Stop and refresh the agent before changing ownership.",
  owner_scope: "Grant scope mismatch. Request a new signature for the selected option.",
  invalid_attestation: "Check both keys, signature and requested lifetime. Temporary grants must still be current.",
  worker_upgrade_required: "Upgrade this agent’s worker before using this feature.",
};

class DesktopError extends Error {
  constructor(code, message = messages[code]) {
    super(message);
    this.code = code;
  }
}

function parseJSON(text) {
  try { return JSON.parse(text); }
  catch { throw new DesktopError("desktop_incompatible"); }
}

// Keep stdin open. tailscale nc stops as soon as EITHER direction reaches EOF.
// One request per process, with a short deadline until the host is verified.
async function tailscale(host, args, conversation) {
  let process, timer, closed = false, exited = false;
  let output = "", diagnostic = "", size = 0, wake;
  const unreachable = () => new DesktopError(/access denied|policy denied|permission denied/i.test(diagnostic)
    ? "desktop_policy" : "desktop_unreachable");
  const result = new Promise((resolve, reject) => {
    const deadline = ms => {
      if (closed) throw unreachable();
      clearTimeout(timer);
      timer = setTimeout(() => reject(unreachable()), ms);
    };
    deadline(15000);
    const receive = async () => {
      while (!output.includes("\n")) {
        if (exited || closed) throw output ? new DesktopError("desktop_incompatible") : unreachable();
        await new Promise(next => { wake = next; });
      }
      const end = output.indexOf("\n");
      const frame = parseJSON(output.slice(0, end));
      output = output.slice(end + 1);
      if (!frame || typeof frame !== "object") throw new DesktopError("desktop_incompatible");
      if (frame.error) {
        const code = frame.error;
        throw new DesktopError(typeof code === "string" && code.startsWith("desktop_") &&
          Object.hasOwn(messages, code) ? code : "desktop_incompatible");
      }
      return frame;
    };
    const send = async frame => {
      if (closed || exited) throw unreachable();
      await process.write(JSON.stringify(frame) + "\n");
      return receive();
    };
    const start = async () => {
      try {
        process = await host.spawn("tailscale", { args,
          onStdout(data) {
            if (closed) return;
            size += data.length;
            if (size > (conversation ? 2097152 : 8388608)) {
              reject(new DesktopError("desktop_incompatible"));
              return;
            }
            output += data;
            wake?.();
          },
          onStderr(data) { diagnostic = (diagnostic + data).slice(-4096); },
        });
      } catch { throw new DesktopError("desktop_missing"); }
      if (closed) return process.kill();
      process.exited.then(code => {
        exited = true;
        if (!conversation) {
          if (code === 0) resolve(output);
          else reject(new DesktopError("desktop_offline"));
        }
        wake?.();
      }, () => reject(unreachable()));
      if (conversation) resolve(await conversation(send, deadline));
    };
    start().catch(err => reject(err instanceof DesktopError ? err : unreachable()));
  });
  try { return await result; }
  finally {
    clearTimeout(timer);
    closed = true;
    wake?.();
    if (process && !exited) process.kill().catch(() => {});
  }
}

function tailIP(value) {
  if (typeof value !== "string" || !/^100\.\d{2,3}\.\d{1,3}\.\d{1,3}$/.test(value)) return false;
  const parts = value.split(".").map(Number);
  return parts[1] >= 64 && parts[1] <= 127 && parts[2] <= 255 && parts[3] <= 255 && parts.join(".") === value;
}

function dnsName(value) {
  if (typeof value !== "string") return "";
  const name = value.replace(/\.$/, "").toLowerCase();
  if (!name || name.length > 253 || name.split(".").some(part => !/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(part)))
    return "";
  return name;
}

const nodeId = value => typeof value === "string" && /^[a-zA-Z0-9_-]{1,128}$/.test(value);

async function network(host) {
  const status = parseJSON(await tailscale(host, ["status", "--json"]));
  if (status?.BackendState !== "Running") throw new DesktopError("desktop_offline");
  const peers = [];
  for (const peer of Object.values(status.Peer || {})) {
    const ip = Array.isArray(peer?.TailscaleIPs) && peer.TailscaleIPs.find(tailIP);
    const name = dnsName(peer?.DNSName);
    if (!ip || !name || !nodeId(peer.ID)) continue;
    peers.push({ id: peer.ID, name, ip, online: !!peer.Online,
      tagged: Array.isArray(peer.Tags) && peer.Tags.includes("tag:buzz-server") });
  }
  return { peers, desktop: dnsName(status.Self?.DNSName), desktopId: status.Self?.ID };
}

const candidate = ({ id, name, online }) => ({ id, name, online });

export async function discover(host) {
  return (await network(host)).peers.filter(p => p.tagged).map(candidate)
    .sort((a, b) => a.name.localeCompare(b.name));
}

export async function resolvePeer(host, input) {
  const target = input.trim().toLowerCase().replace(/\.$/, "");
  const matches = (await network(host)).peers.filter(p =>
    [p.name, p.name.split(".")[0], p.ip].includes(target));
  if (matches.length !== 1)
    throw new DesktopError("desktop_unknown", matches.length
      ? "Several devices match. Enter the full MagicDNS name or Tailscale IPv4 address."
      : "No visible peer matches. Check the MagicDNS name or Tailscale IPv4 address and tailnet policy.");
  return candidate(matches[0]);
}

async function locate(host, id) {
  const { peers, desktop, desktopId } = await network(host);
  const peer = peers.find(p => p.id === id);
  if (!peer || peers.some(p => p !== peer && (p.id === id || p.ip === peer.ip)))
    throw new DesktopError("desktop_host");
  return { ...peer, desktop, desktopId };
}

// Store each non-extractable CryptoKey alongside its host pin. No plaintext
// tokens in settings. Commit conditional changes in a single transaction so a
// late probe cannot resurrect a forgotten connection or overwrite its successor.
async function storage(mode, work) {
  try {
    return await new Promise((resolve, reject) => {
      const open = indexedDB.open("j2ms.buzz-server.tailscale", 1);
      open.onupgradeneeded = () => open.result.createObjectStore("hosts", { keyPath: "id" });
      open.onerror = reject;
      open.onsuccess = () => {
        const db = open.result;
        try {
          const tx = db.transaction("hosts", mode);
          tx.onabort = reject;
          const request = work(tx.objectStore("hosts"));
          tx.oncomplete = () => resolve(request.result);
        } catch { reject(); }
        finally { db.close(); }
      };
    });
  } catch { throw new DesktopError("desktop_storage"); }
}

function update(connection, name) {
  return storage("readwrite", hosts => {
    const read = hosts.get(connection.id);
    read.onsuccess = () => {
      const record = read.result;
      if (!record || record.client !== connection.client) return;
      if (!name) hosts.delete(connection.id);
      else {
        delete record.code;
        delete record.expires;
        hosts.put({ ...record, name });
      }
    };
    return read;
  });
}

export async function forgetHost(connection) {
  await update(connection);
}

export async function cancelAccess(host, connection) {
  try { await exchange(host, connection, "cancel"); }
  catch { /* Best effort. Pending requests expire on the host. */ }
  await forgetHost(connection);
}

// The displayed approve and revoke commands use these fields. Validate them
// again on reload, and never pass a key or arbitrary stored data to the page.
function validApproval(code, expires) {
  return typeof code === "string" && /^[0-9a-f]{12}$/.test(code) &&
    Number.isSafeInteger(expires) && expires >= 1 && expires <= 9999999999;
}

function metadata({ id, name, desktop, desktopId, client, code, expires }) {
  if (!nodeId(id) || (desktopId !== undefined && !nodeId(desktopId)) ||
      !dnsName(name) || !dnsName(desktop) || typeof client !== "string" || !/^[0-9a-f]{16}$/.test(client))
    throw new DesktopError("desktop_storage");
  const connection = { id, name, desktop, client };
  if (desktopId !== undefined) connection.desktopId = desktopId;
  if (code === undefined && expires === undefined) return connection;
  if (!validApproval(code, expires)) throw new DesktopError("desktop_storage");
  return { ...connection, code, expires };
}

export async function savedHosts() {
  return (await storage("readonly", hosts => hosts.getAll())).map(metadata);
}

const hex = bytes => Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
const random = length => crypto.getRandomValues(new Uint8Array(length));
const utf8 = text => new TextEncoder().encode(text);
const digest = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);

async function verify(key, message, mac) {
  if (!digest(mac) || !await crypto.subtle.verify("HMAC", key,
      Uint8Array.from(mac.match(/../g), b => parseInt(b, 16)), utf8(message)))
    throw new DesktopError("desktop_unverified");
}

export async function requestAccess(host, peer) {
  const { id, name, ip, desktop, desktopId } = await locate(host, peer.id);
  if (peer.name !== name) throw new DesktopError("desktop_host");
  if (!desktop) throw new DesktopError("desktop_offline");
  if (await storage("readonly", hosts => hosts.get(id)))
    throw new DesktopError("desktop_exists", "This host is already saved. Check its approval or forget it first.");
  if (!globalThis.crypto?.subtle) throw new DesktopError("desktop_storage");
  const client = hex(random(8));
  const secret = random(32);
  const key = await crypto.subtle.importKey("raw", secret, { name: "HMAC", hash: "SHA-256" }, false, ["sign", "verify"]);
  try {
    const { code, expires } = await tailscale(host, ["nc", ip, "47638"], send =>
      send({ v: 1, host: id, client, nonce: hex(random(16)), key: hex(secret) }));
    if (!validApproval(code, expires)) throw new DesktopError("desktop_incompatible");
    const connection = metadata({ id, name, desktop, desktopId, client, code, expires });
    await storage("readwrite", hosts => hosts.add({ ...connection, key }));
    return connection;
  } finally { secret.fill(0); }
}

function decode(result, action, peer) {
  if (result?.schema_version !== 1 || result.operation !== "desktop")
    throw new DesktopError("desktop_incompatible");
  if (result.ok !== true) {
    const code = result.error?.code;
    if (typeof code === "string" && Object.hasOwn(messages, code)) throw new DesktopError(code);
    const label = typeof code === "string" && /^[a-z_]{1,48}$/.test(code) ? code : "unknown";
    throw new DesktopError(label, "Buzz Server refused this operation (" + label + "). Check status with the operator.");
  }
  const data = result.data;
  if (action === "probe") {
    if (data?.protocol !== 1 || !data.grants || typeof data.grants !== "object" || Array.isArray(data.grants) ||
        Object.entries(data.grants).some(([id, account]) => !/^[a-z][a-z0-9-]{0,39}$/.test(id) ||
          typeof account !== "string" || !/^[a-z_][a-z0-9_-]{0,31}$/.test(account)) ||
        typeof data.version !== "string" || data.buzz_response_verified !== false)
      throw new DesktopError("desktop_incompatible");
    if (data.peer !== peer.id) throw new DesktopError("desktop_host");
    data.name = peer.name;
  }
  return data;
}

export async function exchange(host, connection, action, fields = {}) {
  const body = JSON.stringify({ ...fields, protocol: 1, action });
  if (utf8(body).length > 131072) throw new DesktopError("desktop_request", "The request exceeds 128 KiB.");
  const record = await storage("readonly", hosts => hosts.get(connection.id));
  if (!record || record.client !== connection.client) throw new DesktopError("desktop_denied");
  if (record.code && !["probe", "cancel"].includes(action)) throw new DesktopError("desktop_pending");
  const { id, client, key } = record;
  const peer = await locate(host, id);
  // Only a probe adopts a rename. Never mutate under a stale confirmation.
  if (!["probe", "list", "cancel"].includes(action) && peer.name !== connection.name)
    throw new DesktopError("desktop_host");
  const nonce = hex(random(16));
  let submitted = false;
  try {
    const result = await tailscale(host, ["nc", peer.ip, "47638"], async (send, deadline) => {
      const hello = await send({ v: 1, host: id, client, nonce });
      if (!digest(hello.challenge)) throw new DesktopError("desktop_incompatible");
      const challenge = hello.challenge;
      await verify(key, "hello:" + nonce + ":" + challenge, hello.mac);
      const mac = hex(new Uint8Array(await crypto.subtle.sign("HMAC", key, utf8("request:" + challenge + ":" + body))));
      if (action !== "probe" && action !== "cancel") deadline(300000);
      submitted = true;
      const response = await send({ body, mac });
      if (typeof response.body !== "string") throw new DesktopError("desktop_incompatible");
      await verify(key, "response:" + challenge + ":" + response.body, response.mac);
      return parseJSON(response.body);
    });
    const data = decode(result, action, peer);
    if (action === "probe" && (record.code || record.name !== peer.name)) await update(connection, peer.name);
    return data;
  } catch (error) {
    if (submitted && !["probe", "list", "profile-show", "owner-request", "cancel"].includes(action) &&
        ["desktop_unreachable", "desktop_incompatible", "desktop_unverified"].includes(error.code))
      throw new DesktopError(error.code, error.message + " " + uncertain);
    throw error;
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
  registerPage(ctx, { discover, resolvePeer, savedHosts, requestAccess, cancelAccess, forgetHost, exchange });
}

function registerPage(ctx, remote) {
  const { createElement: h, useState, useEffect, useRef } = ctx.react;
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
    .buzz-remote .tile { display: flex; flex-direction: column; border: ${line}; border-radius: 12px; }
    .buzz-remote .tile.selected { outline: 2px solid var(--border-focus, currentColor); outline-offset: -2px; background: ${subtle}; }
    .buzz-remote .tile button { font: inherit; color: inherit; background: none; border: none; text-align: start; }
    .buzz-remote .tile button:focus-visible { outline-offset: -4px; }
    .buzz-remote .tile button:hover { background: ${subtle}; }
    .buzz-remote .tile button:first-child { flex: 1; padding: 14px; border-radius: 12px 12px 0 0; align-content: start; }
    .buzz-remote .tile button:last-child { padding: 9px 14px; border-top: ${line}; border-radius: 0 0 12px 12px; font-size: 14px; font-weight: 550; }
    .buzz-remote .tile button:hover:first-child { text-decoration: none; }
    .buzz-remote .tile button:hover strong { text-decoration: underline; }
    .buzz-remote pre { white-space: pre-wrap; margin: 0; }
    .buzz-remote .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  `;

  const control = (text, click, disabled = false, style = field) =>
    h("button", { type: "button", style, disabled, onClick: click }, text);
  const guide = h("a", { href: "https://github.com/j2-ms/buzz-server/blob/main/docs/desktop.md",
    target: "_blank", rel: "noopener noreferrer", style: { ...muted, textDecoration: "underline" } }, "Setup guide");

  function Command({ value, title }) {
    const [message, report] = useState("");
    async function copy() {
      try { await ctx.host.writeClipboardText(value); report("Copied"); }
      catch { report("Copy failed. Select and copy the command manually."); }
    }
    return h("div", { style: { ...row, background: subtle, borderRadius: 8, padding: 10 } },
      h("pre", { tabIndex: 0, style: { flex: "1 1 250px", userSelect: "all" } }, value),
      ctx.host.writeClipboardText && h("button", { type: "button", style: field, "aria-label": "Copy " + title, onClick: copy }, "Copy"),
      message && h("span", { role: "status", style: muted }, message));
  }

  function AddHost({ saved, add, close }) {
    const [peers, show] = useState(null);
    const [manual, choose] = useState(null);
    const [busy, working] = useState(false);
    const [error, report] = useState("");
    const input = useRef(null);
    useEffect(() => {
      let active = true;
      remote.discover(ctx.host).then(results => {
        if (active) show(results);
      }, failure => {
        if (active) { show([]); report(failure.message); }
      });
      return () => { active = false; };
    }, []);
    const known = peer => saved.some(c => c.id === peer.id);
    const tagged = peers?.filter(peer => !known(peer));
    async function run(action) {
      if (busy) return;
      working(true); report("");
      try { await action(); } catch (failure) { report(failure.message); }
      finally { working(false); }
    }
    const option = peer => h("div", { key: peer.id, style: spread },
      h("div", null, h("strong", null, peer.name), h("p", { style: muted },
        "Tailscale ID " + peer.id + (peer.online === false ? " · Last seen offline" : "") + " · Unverified")),
      control("Request access", () => run(async () => add(await remote.requestAccess(ctx.host, peer))), busy, primary));
    return h("section", { style: card },
      h("div", { style: spread }, h("h2", { style: heading }, "Add a host"), guide),
      h("p", null, "Connect both devices to Tailscale. On the Linux host, run this once as the operator."),
      h(Command, { value: "buzz-server desktop enable", title: "enable command" }),
      h("form", { style: { ...row, alignItems: "end" }, autoComplete: "off", onSubmit: event => {
        event.preventDefault();
        choose(null);
        run(async () => {
          const peer = await remote.resolvePeer(ctx.host, input.current.value.trim());
          if (known(peer)) throw Error(peer.name + " is already saved. Open its card instead.");
          choose(peer);
        });
      } },
      h("label", { style: { ...stack, flex: "1 1 200px", gap: 6 } }, "Tailscale name or IPv4 address",
        h("input", { ref: input, style: field, placeholder: "e.g. studio", required: true, disabled: busy,
          spellCheck: false, onChange: () => { choose(null); report(""); } })),
      h("button", { type: "submit", style: field, disabled: busy }, "Find host")),
      manual && option(manual),
      error && h("p", { role: "alert" }, error),
      !manual && (tagged?.length ? h("div", { style: { ...stack, paddingTop: 12, borderTop: line } },
        h("h3", null, "Tagged hosts"),
        h("p", { style: muted }, "Your tailnet marks these devices with tag:buzz-server. Confirm access on the host before managing agents."),
        ...tagged.map(option)) :
        h("p", { style: muted }, peers ? "No other hosts with tag:buzz-server. You can use the host name without a tag." : "Looking for tagged hosts…")),
      h("div", { style: row }, busy && h("span", { role: "status" }, "Contacting Tailscale…"),
        !!close && control("Cancel", close, busy)));
  }

  function Approval({ connection, check, cancel, busy }) {
    const { name, desktop, client, code, expires } = connection;
    const [now, tick] = useState(Date.now);
    useEffect(() => {
      const timer = setInterval(() => tick(Date.now()), 1000);
      return () => clearInterval(timer);
    }, []);
    const left = Math.max(0, Math.ceil(expires - now / 1000));
    const title = useRef(null);
    ctx.react.useLayoutEffect(() => { title.current.focus(); }, []);
    return h("div", { style: card },
      h("h2", { style: heading, ref: title, tabIndex: -1 }, "Approve this Desktop on " + name),
      h("div", { style: spread },
        h("code", { style: { fontSize: 24, letterSpacing: "0.08em", fontWeight: 650 } }, code),
        badge(left ? Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0") + " left" : "Approval window ended")),
      left ? h(ctx.react.Fragment, null,
        h("p", null, "Run this in a trusted operator terminal on ", h("strong", null, name), "."),
        h(Command, { value: "buzz-server desktop approve " + code, title: "approval command" }),
        h("div", { style: { ...stack, gap: 4 } },
          h("p", null, "Tailscale device · ", h("strong", null, desktop), connection.desktopId && " (" + connection.desktopId + ")"),
          h("p", null, "Desktop ID · ", h("code", null, client))),
        h("p", null, "Match the host, device, Desktop ID and code before choosing accounts. Approval includes running and deleting agents.")) :
        h("p", null, "If you haven’t approved this request yet, cancel it and request access again."),
      h("p", null, h("strong", null, "Check approval only after the terminal says “Approved”."), " Cancel if anything differs."),
      h("div", { style: row }, control("Check approval", check, busy, primary), control("Cancel request", cancel, busy)));
  }

  // Keep each host's requests, drafts and inventory inside its keyed component.
  // A delayed response can update only its own tile. Switching closes the editor.
  function Host({ connection, selected, select, remove }) {
    const [pending, waiting] = useState(!!connection.code);
    const [problem, classify] = useState("");
    const [stale, markStale] = useState(false);
    const [forgetting, askForget] = useState(false);
    const [checked, stamp] = useState("");
    const running = useRef(false);
    const view = useRef(0);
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
    const creationResult = useRef(null);
    useEffect(() => {
      if (!busy && notice) creationResult.current?.scrollIntoView?.({ block: "nearest" });
    }, [busy, notice]);
    const signing = useRef(null);

    const canSign = agent => agent.configuration.full_ownership_supported === true &&
      typeof ctx.host.prepareRemoteAgentAuthorization === "function";
    const button = (name, click, disabled = false) => h("button", {
      type: "button", style: field, disabled: busy || disabled, onClick: click,
    }, name);

    const alias = target?.name || connection.name;
    const send = (action, fields) => remote.exchange(ctx.host, { ...connection, name: alias }, action, fields);
    function clearEditors() {
      setEdit(null); setGrant(null); setProfile(null); confirm(null); askForget(false);
    }
    ctx.react.useLayoutEffect(() => {
      if (!selected) {
        clearEditors(); setCreateOpen(false); setNoticeFor(null);
      }
      return () => {
        view.current++;
        signing.current?.abort();
      };
    }, [selected]);
    async function run(work, destination = null, progress = "Contacting " + alias + "…") {
      if (running.current) return;
      running.current = true;
      setBusy(true); setNoticeFor(destination); setNotice(progress);
      try { await work(); }
      catch (error) {
        if (["desktop_denied", "desktop_host", "desktop_unverified", "desktop_offline", "desktop_unreachable",
             "desktop_stale", "desktop_policy", "desktop_incompatible", "desktop_restart", "desktop_missing"].includes(error.code)) {
          clearEditors(); markStale(true); setNoticeFor(null);
        }
        classify(error.code);
        setNotice(error.message);
      }
      finally { running.current = false; setBusy(false); }
    }
    async function refresh(info = target) {
      try {
        const result = await send("list");
        // IDs also appear in copyable operator commands. Accept only the exact
        // bindings validated on probe, including for the recovery instructions.
        if (!Array.isArray(result?.agents) || !result.unavailable || typeof result.unavailable !== "object" ||
            Array.isArray(result.unavailable) || Object.keys(result.unavailable).some(id => !Object.hasOwn(info.grants, id)) ||
            result.agents.some(agent => typeof agent?.id !== "string" || !Object.hasOwn(info.grants, agent.id) ||
              info.grants[agent.id] !== agent.service_account?.name))
          throw new DesktopError("desktop_incompatible");
        setAgents(result.agents); setUnavailable(result.unavailable);
        stamp(new Date().toLocaleTimeString());
        markStale(false);
      } catch (error) {
        markStale(true);
        throw error;
      } finally { clearEditors(); }
    }
    const probe = () => run(async () => {
      try {
        const info = await send("probe");
        setTarget(info);
        waiting(false);
        await refresh(info);
        setNotice(refreshed);
      } catch (error) {
        markStale(true);
        throw error;
      }
    });
    useEffect(() => {
      // Pending requests require explicit local confirmation, even after a restart.
      if (!connection.code) probe();
    }, []);
    function ref({ id, identity, revision }) { return { id, identity, revision }; }
    function act(action, agent, fields = {}, consent = null) {
      // Creation belongs to this draft, not to the new (initially collapsed) row.
      const destination = action === "create" ? agent : agent.id;
      const opened = view.current;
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
        if ((action === "profile-show" || action === "owner-request") && opened !== view.current) {
          setNotice("");
          return;
        }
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
        try { await refresh(); } catch { throw Error("Change confirmed on " + alias + ". Refresh to see the new state."); }
        setNotice(action === "create" ? "Created and stopped. On " + alias + ", run buzz-server inference configure " + agent.id + " before starting." :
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
      h("h3", null, "Edit public profile for " + agent.id + " on " + alias),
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
        h("strong", null, "Activate on " + alias + " · " + agent.id),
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
      h("h3", null, (agent.identity ? "Replace configuration for " : "Create ") + agent.id + " on " + alias),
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
      h("strong", null, "Target · " + alias + " / " + agent.id + " · " + target.grants[agent.id]),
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
      h("strong", null, "Profile-only ownership · " + agent.id + " on " + alias),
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
    const actions = { start: "Start", stop: "Stop", "prompt-clear": "Use configured prompt",
      "prompt-rollback": "Restore previous prompt", "worker-upgrade": "Upgrade worker", "worker-rollback": "Roll back worker" };
    const promptRef = useRef(null);
    ctx.react.useLayoutEffect(() => { promptRef.current?.focus(); }, [confirmation]);
    const agentCard = agent => h("details", { key: agent.id, className: "agent",
      onToggle: event => {
        if (!event.currentTarget.open) {
          if (noticeFor === agent.id) setNoticeFor(null);
          if (confirmation?.agent === agent) confirm(null);
        }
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
          h("div", { style: row }, button("Start", () => confirm({ agent, action: "start" }), agent.desired === "running" && agent.runtime_started),
            button("Stop", () => confirm({ agent, action: "stop" }), agent.desired === "stopped" && agent.service_state === "inactive")),
          h("div", { style: row },
            button("Edit profile", () => act("profile-show", agent), !!agent.configuration.profile_change_pending),
            button("Configure", () => { setProfile(null); setEdit(agent); }),
            button("Owner signing", () => act("owner-request", agent, canSign(agent) ? { full: true } : {}), agent.desired !== "stopped"))),
        h("p", { style: muted }, "If authorization is needed, use the operator terminal on " + alias + ", then refresh."),
        confirmation?.agent === agent && h("div", { tabIndex: -1, ref: promptRef,
          style: { ...row, padding: 12, borderRadius: 8, background: subtle } },
          h("strong", null, confirmation.action === "delete" ?
            "Stop and remove " + agent.id + " from " + alias + "? Its private state and account will be retained." :
            confirmation.action === "owner-clear" ? "Clear the local grant for " + agent.id + " on " + alias + "? Copies remain usable." :
            actions[confirmation.action] + " · " + agent.id + " on " + alias + "?"),
          control("Confirm", () => {
            const { action } = confirmation;
            confirm(null); act(action, agent);
          }, busy, primary), button("Cancel", () => confirm(null))),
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
          h(Command, { value: "buzz-server inference configure " + agent.id, title: "setup command for " + agent.id }),
          ["codex", "claude-code"].includes(agent.configuration.harness) &&
            h("p", null, "Review buzz_thread reply permissions in docs/harnesses.md before starting. Recheck the tool path after switching workers."),
          h("p", null, "Selected worker " + (agent.deployment.selected_worker?.version ?? "version unrecorded")),
          h("div", { style: row },
            button("Upgrade worker", () => confirm({ agent, action: "worker-upgrade" })),
            button("Roll back worker", () => confirm({ agent, action: "worker-rollback" }), !agent.deployment.worker_rollback_available),
            button("Clear owner grant", () => confirm({ agent, action: "owner-clear" }), agent.desired !== "stopped"))),
        h("div", { style: { ...row, borderTop: line, paddingTop: 12 } },
          h("button", { type: "button", disabled: busy, style: { ...field, color: "var(--text-danger, inherit)" },
            onClick: () => confirm({ agent, action: "delete" }) }, "Remove " + agent.id))));

    const count = agents.length + (agents.length === 1 ? " agent" : " agents");
    const state = pending ? "Awaiting approval" : busy ? "Checking…" : stale ? ({
      desktop_offline: "Offline", desktop_denied: "Access denied", desktop_host: "Host changed",
      desktop_busy: "Host busy", desktop_missing: "Check Tailscale", desktop_policy: "Policy denied", desktop_incompatible: "Update needed",
      desktop_unverified: "Unverified", desktop_unreachable: "Unreachable", desktop_restart: "Restart required",
    }[problem] || "Check access") : target ? "Verified" : "Connecting…";
    const shortName = alias.split(".")[0];
    const tile = h("div", { className: selected ? "tile selected" : "tile" },
      h("button", { type: "button", "aria-label": alias, "aria-expanded": selected, onClick: select,
        "aria-describedby": "remote-" + connection.client, style: { ...stack, gap: 8 } },
        h("span", { style: spread },
          h("svg", { width: 20, height: 20, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
            strokeWidth: 1.8, "aria-hidden": true },
            h("rect", { x: 2, y: 3, width: 20, height: 7, rx: 2 }),
            h("rect", { x: 2, y: 14, width: 20, height: 7, rx: 2 }),
            h("path", { d: "M6 6.5h2M6 17.5h2" })),
          badge(state, pending || busy ? null : stale ? "warning" : target && "success")),
        h("span", null, h("strong", { style: { fontSize: 19 } }, shortName),
          h("span", { style: muted }, alias.slice(shortName.length))),
        h("span", { id: "remote-" + connection.client, style: { ...muted, ...spread, gap: 4 } },
          h("span", { className: "sr-only" }, state),
          checked ? h(ctx.react.Fragment, null,
            h("span", null, (stale || busy ? "Last seen · " : "") + count),
            h("span", null, "Updated " + checked)) :
          pending ? "Waiting for the operator" : "No inventory yet")),
      h("button", { type: "button", disabled: busy, onClick: pending ? select : probe, style: spread,
        "aria-label": (pending ? "Finish pairing " : stale ? "Retry " : "Refresh ") + alias },
        pending ? "Finish pairing" : stale ? "Retry" : "Refresh", h("span", { "aria-hidden": true }, pending ? "→" : "↻")));
    if (!selected) return tile;

    const access = h("details", { style: { ...card, gap: 0, padding: "6px 14px", background: subtle } },
      h("summary", null, "Access details"),
      h("div", { style: stack },
        h("div", null, "Tailscale host · ", h("code", null, alias + " / " + connection.id)),
        h("div", null, "This Desktop · ", h("code", null, connection.desktop + " / " + connection.client)),
        target && !stale && h("div", { style: stack },
          "Buzz Server " + target.version + " · Verified access includes creation, changes and deletion.",
          h("ul", { style: { margin: 0, paddingLeft: 20 } }, ...Object.entries(target.grants).map(([id, account]) =>
            h("li", { key: id }, id + " · service account: " + account))),
          h("p", { style: muted }, "Access and service status don’t show whether an agent can reply. Send a mention in Buzz to check.")),
        h("strong", null, "Revoke this Desktop on " + alias),
        h(Command, { value: "buzz-server desktop revoke " + connection.client, title: "revocation command" }),
        h("p", null, "Forgetting here removes the local connection only. The host grant and running agents stay in place."),
        h("div", { style: row }, forgetting ?
          h(ctx.react.Fragment, null, "Forget " + alias + " on this Desktop?",
            button("Confirm", () => run(async () => { await remote.forgetHost(connection); remove(); })),
            button("Cancel", () => askForget(false))) : button("Forget host", () => askForget(true)))));
    const panel = (...children) => h(ctx.react.Fragment, null, tile,
      h("section", { style: { ...stack, gridColumn: "1 / -1", order: 1, gap: 16 }, "aria-label": "Manage " + alias },
        h("div", { role: "status", className: "sr-only" }, notice), ...children));

    if (pending) return panel(
      h(Approval, { connection, check: probe, busy, cancel: () => run(async () => {
        await remote.cancelAccess(ctx.host, connection);
        remove();
      }) }), feedback, access);
    if (stale || !target || !unavailable) return panel(
      h("h2", { style: heading }, alias), feedback,
      stale && !busy && problem !== "desktop_busy" && h("div", { style: stack },
        h("p", null, "Check management in the host terminal, then choose Retry. Running agents can continue independently."),
        h(Command, { value: "buzz-server desktop status", title: "status command" })), access);
    const grants = Object.entries(target.grants);
    const available = grants.filter(([id]) => !Object.hasOwn(unavailable, id) && !agents.some(agent => agent.id === id));
    return panel(access,
      h("section", { style: stack },
        h("h2", { style: heading }, "Agents on " + alias),
        !creating && !agents.some(agent => agent.id === noticeFor) && feedback,
        !agents.length && !Object.keys(unavailable).length && h("div", { style: card },
          h("strong", null, "No existing agents are visible to this computer."),
          h("p", { style: muted }, "Expecting an agent? Refresh the host or ask the operator to check this computer’s access.")),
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

  function Page() {
    const [{ saved, current }, update] = useState({ saved: null, current: null });
    const open = client => update(state => ({ ...state, current: client }));
    const [failure, report] = useState("");
    const [attempt, retry] = useState(0);
    useEffect(() => {
      let active = true;
      remote.savedHosts().then(hosts => {
        if (active) { update({ saved: hosts, current: hosts[0]?.client }); }
      }, error => { if (active) report(error.message); });
      return () => { active = false; };
    }, [attempt]);
    const adding = saved && !current;
    return h("main", { className: "buzz-remote", style: { ...stack, gap: 20, alignContent: "start",
      padding: "clamp(16px, 4%, 32px)", width: "100%", maxWidth: 900, margin: "0 auto", boxSizing: "border-box",
      overflowY: "auto", overflowWrap: "anywhere", maxHeight: "100%", fontSize: 15, lineHeight: 1.45 } },
      h("style", null, pageStyles),
      h("div", { style: spread },
        h("h1", { style: { ...heading, fontSize: 26 } }, "Remote agents"),
        saved && !adding && control("Add host", () => open(null), false, primary)),
      failure ? h("div", { role: "alert", style: row }, failure,
        control("Retry", () => { report(""); retry(attempt + 1); })) :
      !saved ? h("p", { role: "status" }, "Opening saved hosts…") :
      h("div", { style: { display: "grid", gap: 14,
        gridTemplateColumns: "repeat(auto-fit,minmax(min(100%,215px),1fr))" } },
        ...saved.map(connection => h(Host, { key: connection.client, connection, selected: current === connection.client,
          select: () => open(connection.client),
          remove: () => update(state => {
            const next = state.saved.filter(host => host.client !== connection.client);
            return { saved: next, current: state.current === connection.client ? next[0]?.client : state.current };
          }) })),
        adding && h("div", { style: { gridColumn: "1 / -1" } },
          h(AddHost, { saved, close: saved.length && (() => open(saved[0].client)),
            add: connection => update(state => ({ saved: [...state.saved, connection], current: state.current || connection.client })) }))));
  }
  ctx.pages.register({ id: "main", title: "Remote agents", primary: true, component: Page });
}
