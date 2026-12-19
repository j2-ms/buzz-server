import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createHmac, webcrypto, randomBytes } from "node:crypto";
import { installStorage } from "./desktop-storage.mjs";
globalThis.crypto ??= webcrypto;

// Load the exact self-contained Buzz module without a bundler or package.json.
const source = readFileSync(new URL("../desktop/plugin.js", import.meta.url));
const { apply, exchange, signFull, discover, resolvePeer, savedHosts, requestAccess, cancelAccess, forgetHost } =
  await import("data:text/javascript;base64," + source.toString("base64"));

test("registers a Remote agents page needing only Tailscale process access", () => {
  const manifest = JSON.parse(readFileSync(new URL("../desktop/manifest.json", import.meta.url)));
  assert.equal(manifest.id, "j2ms.buzz-server");
  assert.equal(manifest.discovery?.category, "agents");
  assert.deepEqual(manifest.host, { processes: [{ id: "tailscale", program: "tailscale" }] });
  let page;
  apply({ react: { createElement() {} }, pages: { register(value) { page = value; } } });
  assert.equal(page.title, "Remote agents");
  assert.equal(typeof page.component, "function");
});

function fixture() {
  const lab = { ID: "n1", DNSName: "lab.team.ts.net.", TailscaleIPs: ["100.64.0.1"],
    Tags: ["tag:buzz-server"], Online: true };
  const spare = { ID: "n2", DNSName: "spare.team.ts.net.", TailscaleIPs: ["100.64.0.2"], Online: false };
  const status = { BackendState: "Running", Self: { DNSName: "desk.team.ts.net." }, Peer: { lab, spare } };
  const clients = new Map(), calls = [], requests = [];
  const host = {
    lab, spare, clients, calls, requests, status,
    probe: { protocol: 1, version: "fixture", grants: { assistant: "buzz-assistant" }, buzz_response_verified: false },
    async spawn(id, { args, onStdout, onStderr }) {
      calls.push([id, ...args]);
      if (args[0] === "status") {
        onStdout(JSON.stringify(status));
        return { exited: Promise.resolve(0) };
      }
      let finish, hello, challenge;
      const exited = new Promise(resolve => { finish = resolve; });
      function send(frame) {
        const value = JSON.stringify(frame) + "\n";
        onStdout(value.slice(0, 5));
        onStdout(value.slice(5));
      }
      return { exited, async kill() { finish(-1); },
        async write(line) {
          const frame = JSON.parse(line);
          if (host.diagnostic) {
            onStderr(host.diagnostic);
            finish(1);
            return;
          }
          if (host.failure) {
            send({ error: host.failure });
            finish(0);
            return;
          }
          if (frame.key) {
            clients.set(frame.client, frame);
            send({ code: "a123456789ab", expires: 2000000000 });
            finish(0);
            return;
          }
          const client = clients.get(hello?.client ?? frame.client);
          if (!client) {
            send({ error: "desktop_denied" });
            finish(0);
            return;
          }
          const sign = input => createHmac("sha256", Buffer.from(client.key, "hex")).update(input).digest("hex");
          if (!hello) {
            hello = frame;
            challenge = randomBytes(32).toString("hex");
            send({ challenge, mac: sign("hello:" + (host.replay ? client.nonce : hello.nonce) + ":" + challenge) });
            return;
          }
          if (sign("request:" + challenge + ":" + frame.body) !== frame.mac) throw Error("Request MAC");
          const request = JSON.parse(frame.body);
          requests.push(request);
          if (request.action === "cancel") clients.delete(hello.client);
          const data = request.action === "probe" ? { peer: hello.host, ...host.probe } : { id: request.id };
          const body = JSON.stringify({ schema_version: 1, operation: "desktop",
            ok: !host.error, error: { code: host.error }, data });
          if (host.pause) await host.pause();
          send({ body, mac: sign("response:" + challenge + ":" + body + (host.tamper ? "!" : "")) });
          finish(0);
        },
      };
    },
  };
  return host;
}

const pair = async host => requestAccess(host, (await discover(host))[0]);

test("discovery is local, tagged and distinct from manual peer selection and verification", async () => {
  const host = fixture();
  const expected = { id: "n1", name: "lab.team.ts.net", online: true };
  assert.deepEqual(await discover(host), [expected]);
  for (const input of ["LAB", "lab.team.ts.net", "lab.team.ts.net.", "100.64.0.1"])
    assert.deepEqual(await resolvePeer(host, input), expected);
  assert.equal((await resolvePeer(host, "spare")).online, false);
  host.spare.DNSName = "lab.guest.ts.net.";
  await assert.rejects(resolvePeer(host, "lab"), /Several devices/);
  for (const input of ["lab;id", "127.0.0.1", "lab:22", "https://lab.team.ts.net", "-", "desk"])
    await assert.rejects(resolvePeer(host, input), /No visible peer/);
  for (const address of ["127.0.0.1", "100.64.0.1:1", "-h", "100.128.0.1", "100.64.01.1", "100.64.1.256"]) {
    host.lab.TailscaleIPs = [address];
    assert.deepEqual(await discover(host), []);
  }
  for (const command of host.calls) assert.deepEqual(command, ["tailscale", "status", "--json"]);
});

test("pair and verify, then reconnect with a nonextractable key and no stored inventory", async () => {
  const storage = installStorage(), host = fixture();
  host.status.Self.ID = "n3";
  const first = await pair(host);
  assert.deepEqual(await savedHosts(), [first]);
  assert.equal(first.desktop, "desk.team.ts.net");
  assert.equal(first.desktopId, "n3");
  assert.equal(first.code, "a123456789ab");
  assert.equal(first.expires, 2000000000);
  assert.match(first.client, /^[a-f0-9]{16}$/);
  const hello = host.clients.get(first.client);
  assert.equal(hello.host, first.id);
  assert.equal(hello.v, 1);
  assert.match(hello.key, /^[0-9a-f]{64}$/);
  assert.equal(storage.get(first.id).key.extractable, false);
  await assert.rejects(crypto.subtle.exportKey("raw", storage.get(first.id).key));
  assert.ok(!JSON.stringify(await savedHosts()).includes(hello.key));
  await assert.rejects(pair(host), /already saved/);
  host.failure = "desktop_pending";
  await assert.rejects(exchange(host, first, "probe"), { code: "desktop_pending" });
  assert.deepEqual(await savedHosts(), [first]);
  delete host.failure;
  assert.equal((await exchange(host, first, "probe")).buzz_response_verified, false);
  installStorage(storage);
  const [connection] = await savedHosts();
  assert.deepEqual(Object.keys(connection).sort(), ["client", "desktop", "desktopId", "id", "name"]);
  const definition = { prompt: "☕ private fixture\n第二行" };
  assert.equal((await exchange(host, connection, "create", { id: "agent", definition })).id, "agent");
  assert.deepEqual(host.requests.at(-1), { protocol: 1, action: "create", id: "agent", definition });
  for (const cmd of host.calls.filter(([, action]) => action !== "status"))
    assert.deepEqual(cmd, ["tailscale", "nc", "100.64.0.1", "47638"]);
  await assert.rejects(exchange(host, connection, "create", { prompt: "☕".repeat(45000) }), /128 KiB/);
  assert.equal(host.requests.length, 2);
});

test("recheck node ID every time, accept renames on verified probe and withhold prompts until authenticated", async () => {
  installStorage();
  const host = fixture(), connection = await pair(host);
  await exchange(host, connection, "probe");
  host.lab.DNSName = "studio.team.ts.net.";
  host.lab.TailscaleIPs = ["100.100.0.88"];
  const name = "studio.team.ts.net";
  await assert.rejects(exchange(host, connection, "delete"), { code: "desktop_host" });
  assert.equal((await exchange(host, connection, "probe")).name, name);
  assert.equal((await savedHosts())[0].name, name);
  assert.deepEqual(host.calls.at(-1), ["tailscale", "nc", "100.100.0.88", "47638"]);
  host.replay = true;
  await assert.rejects(exchange(host, { ...connection, name }, "configure", { prompt: "fixture" }),
    { code: "desktop_unverified" });
  assert.deepEqual(host.requests.map(r => r.action), ["probe", "probe"]);
  host.replay = false;
  host.tamper = true;
  await assert.rejects(exchange(host, connection, "probe"), { code: "desktop_unverified" });
  await assert.rejects(exchange(host, { ...connection, name }, "stop"), /Refresh before retrying/);
  host.tamper = false;
  host.probe.peer = "n2";
  await assert.rejects(exchange(host, connection, "probe"), { code: "desktop_host" });
  host.lab.ID = "newNode";
  await assert.rejects(exchange(host, connection, "probe"), { code: "desktop_host" });
  assert.deepEqual(host.calls.at(-1), ["tailscale", "status", "--json"]);
});

test("two clients on the same node have separate approvals, cancellation and revocation", async () => {
  const storeA = installStorage(), host = fixture();
  const a = await pair(host);
  await exchange(host, a, "probe");
  const storeB = installStorage();
  const b = await pair(host);
  assert.notEqual(a.client, b.client);
  await cancelAccess(host, b);
  assert.equal(host.clients.has(b.client), false);
  assert.deepEqual(await savedHosts(), []);
  const c = await pair(host);
  await exchange(host, c, "probe");
  host.clients.delete(a.client);
  installStorage(storeA);
  await assert.rejects(exchange(host, a, "probe"), { code: "desktop_denied" });
  installStorage(storeB);
  await exchange(host, c, "probe");
  await forgetHost(c);
  assert.deepEqual(await savedHosts(), []);
  assert.equal(host.clients.has(c.client), true);
});

test("late probe cannot undo forgetting or overwrite a replacement pairing", async () => {
  installStorage();
  const host = fixture(), initial = await pair(host);
  let replacement;
  host.pause = async () => {
    await forgetHost(initial);
    replacement = await pair(host);
  };
  await exchange(host, initial, "probe");
  await forgetHost(initial);
  assert.deepEqual(await savedHosts(), [replacement]);
  await assert.rejects(exchange(host, initial, "list"), { code: "desktop_denied" });
});

test("pending credentials cannot send changes and command fields are revalidated after reload", async () => {
  const records = installStorage(), host = fixture(), pending = await pair(host);
  await assert.rejects(exchange(host, pending, "delete"), { code: "desktop_pending" });
  assert.deepEqual(host.requests, []);
  const record = records.get(pending.id);
  for (const change of [{ client: "unsafe;id" }, { code: "a123456789ab;id" }, { name: "host\ncommand" }, { desktopId: "bad id" }]) {
    records.set(pending.id, { ...record, ...change });
    await assert.rejects(savedHosts(), { code: "desktop_storage" });
  }
});

test("aborts oversized process output without reading or exposing diagnostics", async () => {
  let killed = false;
  const host = { async spawn(id, { onStdout }) {
    onStdout("PRIVATE".repeat(1300000));
    return { exited: new Promise(() => {}), async kill() { killed = true; } };
  } };
  await assert.rejects(discover(host), e => e.code === "desktop_incompatible" && !e.message.includes("PRIVATE"));
  assert.ok(killed);
});

test("distinguishes missing, offline, policy denial, interrupted, incompatible and operator-only responses", async () => {
  installStorage();
  const host = fixture(), connection = await pair(host);
  const unavailable = { async spawn() { throw Error("PRIVATE-value"); } };
  await assert.rejects(discover(unavailable), e => e.code === "desktop_missing" && !e.message.includes("PRIVATE"));
  host.status.BackendState = "Stopped";
  await assert.rejects(discover(host), { code: "desktop_offline" });
  host.status.BackendState = "Running";
  host.diagnostic = "access denied PRIVATE";
  await assert.rejects(exchange(host, connection, "probe"), e => e.code === "desktop_policy" && !e.message.includes("PRIVATE"));
  host.diagnostic = "timeout PRIVATE";
  await assert.rejects(exchange(host, connection, "probe"), { code: "desktop_unreachable" });
  delete host.diagnostic;
  host.failure = "desktop_busy";
  await assert.rejects(exchange(host, connection, "probe"), { code: "desktop_busy" });
  delete host.failure;
  host.error = "desktop_busy";
  await assert.rejects(exchange(host, connection, "probe"), /host is busy/);
  host.error = "account_command_failed";
  await assert.rejects(exchange(host, connection, "probe"), /sudo/);
  host.error = "desktop_stale";
  await assert.rejects(exchange(host, connection, "probe"), /Refresh/);
  delete host.error;
  host.probe.protocol = 2;
  await assert.rejects(exchange(host, connection, "probe"), { code: "desktop_incompatible" });
  host.probe.protocol = 1;
  host.probe.grants = { assistant: {} };
  await assert.rejects(exchange(host, connection, "probe"), { code: "desktop_incompatible" });
  delete globalThis.indexedDB;
  await assert.rejects(savedHosts(), { code: "desktop_storage" });
});

test("native signing validates the displayed binding and refuses canceled or unexpected proofs", async () => {
  const agent = { identity: "ab".repeat(32) };
  const owner = "cd".repeat(32);
  const request = { identity: agent.identity, owner, conditions: "" };
  const proof = ["auth", owner, "", "ef".repeat(64)];
  const controller = new AbortController();
  const sign = (host, data = request) => signFull(host, agent, data, controller.signal);
  let calls = 0;
  const signer = { async prepareRemoteAgentAuthorization(key, signal) {
    calls++;
    assert.equal(key, agent.identity);
    assert.equal(signal, controller.signal);
    return proof;
  } };
  for (const bad of [{ identity: owner }, { owner: agent.identity }, { owner: "invalid" }, { conditions: "kind=0" }])
    await assert.rejects(sign(signer, { ...request, ...bad }), /Unexpected/);
  assert.equal(calls, 0);
  await assert.rejects(sign({}), /Profile-only/);
  assert.deepEqual(await sign(signer), proof);
  for (const tag of [null, ["auth", agent.identity, "", proof[3]], ["auth", owner, "kind=0", proof[3]],
                     ["auth", owner, "", "bad"], [...proof, "extra"]])
    await assert.rejects(sign({ async prepareRemoteAgentAuthorization() { return tag; } }), /No grant was sent/);
  await assert.rejects(sign({ async prepareRemoteAgentAuthorization() { throw Error("SYNTHETIC-PRIVATE"); } }),
    err => !err.message.includes("SYNTHETIC-PRIVATE") && err.message.includes("canceled"));
  await assert.rejects(sign({ async prepareRemoteAgentAuthorization() { controller.abort(); return proof; } }), /canceled/);
});
