// Replace Tailscale and the WebView only. Keep the actual plugin wire codec,
// approval CLI, grant checks, manager protocol and revision checks on both hosts.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createConnection } from "node:net";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { readFileSync } from "node:fs";
import { webcrypto } from "node:crypto";
import { installStorage } from "./desktop-storage.mjs";

globalThis.crypto ??= webcrypto;
const source = readFileSync(new URL("../desktop/plugin.js", import.meta.url));
const { discover, resolvePeer, requestAccess, savedHosts, exchange, cancelAccess } =
  await import("data:text/javascript;base64," + source.toString("base64"));

const children = [];
async function open(name, ip) {
  const process = spawn(globalThis.process.argv[2], ["-IB",
    fileURLToPath(new URL("../scripts/acceptance_desktop.py", import.meta.url)), "--disposable", "--fixture", name],
    { stdio: ["pipe", "pipe", "inherit"] });
  children.push(process);
  const lines = createInterface({ input: process.stdout })[Symbol.asyncIterator]();
  const next = async () => JSON.parse((await lines.next()).value);
  return { port: await next(), async cli(...args) {
    process.stdin.write(JSON.stringify(args) + "\n");
    return next();
  }, peer: { ID: "n" + name, DNSName: name + ".test.", TailscaleIPs: [ip], Online: true } };
}

async function trial() {
  const studio = await open("studio", "100.64.0.1");
  const spare = await open("spare", "100.64.0.2");
  studio.peer.Tags = ["tag:buzz-server"];
  const host = { async spawn(id, { args, onStdout }) {
    assert.equal(id, "tailscale");
    if (args[0] === "status") {
      onStdout(JSON.stringify({ BackendState: "Running", Self: { DNSName: "desktop.test." },
        Peer: { studio: studio.peer, spare: spare.peer } }));
      return { exited: Promise.resolve(0) };
    }
    const target = [studio, spare].find(h => h.peer.TailscaleIPs[0] === args[1]);
    assert.deepEqual(args, ["nc", target.peer.TailscaleIPs[0], "47638"]);
    const socket = createConnection(target.port, "127.0.0.1").setEncoding("utf8").on("data", onStdout);
    const exited = new Promise(done => socket.once("close", () => done(0)));
    return { exited, async write(line) { socket.write(line); }, async kill() { socket.destroy(); } };
  } };
  const call = (connection, action, fields) => exchange(host, connection, action, fields);
  const first = installStorage();
  const [a] = await discover(host);
  const b = await resolvePeer(host, "spare");
  async function pair(peer, server) {
    const connection = await requestAccess(host, peer);
    await assert.rejects(call(connection, "probe"), { code: "desktop_pending" });
    const { approved } = await server.cli("approve", connection.code);
    assert.equal(approved.client, connection.client);
    assert.deepEqual((await call(connection, "probe")).grants, { assistant: "fixture" });
    assert.deepEqual((await call(connection, "list")).agents, (await server.cli("list")).agents);
    return connection;
  }
  const cancelled = await requestAccess(host, a);
  await cancelAccess(host, cancelled);
  assert.deepEqual(await savedHosts(), []);
  const x = await pair(a, studio);
  const y = await pair(b, spare);
  const definition = { relay_url: "wss://relay.example.test", owner: "ef".repeat(32),
    profile: { name: "First", about: "", avatar: "" }, prompt: "SYNTHETIC-PRIVATE · café" };
  const create = (c, id) => call(c, "create", { id, definition });
  await assert.rejects(create(x, "other"), { code: "desktop_denied" });
  const left = await create(x, "assistant");
  const right = await create(y, "assistant");
  assert.notEqual(left.identity, right.identity);
  const ref = { id: left.id, identity: left.identity, revision: left.revision };
  await assert.rejects(call(y, "delete", ref), { code: "desktop_stale" });
  const second = installStorage();
  const z = await pair(a, studio);
  await pair(b, spare);
  const changed = await call(z, "profile-set", { ...ref, profile: { ...definition.profile, name: "Renamed" } });
  assert.equal(changed.identity, left.identity);
  installStorage(first);
  const restored = await savedHosts();
  assert.equal(restored.length, 2);
  await assert.rejects(call(x, "delete", ref), { code: "desktop_stale" });
  await studio.cli("revoke", x.client);
  await assert.rejects(call(x, "list"), { code: "desktop_denied" });
  assert.deepEqual((await call(y, "list")).agents, (await spare.cli("list")).agents);
  installStorage(second);
  assert.deepEqual((await call(z, "list")).agents, (await studio.cli("list")).agents);
  assert.equal((await call(z, "list")).agents[0].revision, changed.revision);
  console.log("PASS two hosts, same agent ID, two Desktop stores on one device, independent revocation and CLI parity");
}

try { await trial(); }
catch (error) { console.error("Desktop trial failed:", error.code || error.name); process.exitCode = 1; }
finally { for (const child of children) child.stdin.end(); }
