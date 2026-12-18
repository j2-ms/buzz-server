import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, mkdtempSync, rmSync, writeFileSync, symlinkSync, unlinkSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { webcrypto } from "node:crypto";
globalThis.crypto ??= webcrypto;
import { spawn, execFileSync } from "node:child_process";

// Load the exact self-contained Buzz module without a bundler or package.json.
const source = readFileSync(new URL("../desktop/plugin.js", import.meta.url));
const { apply, exchange, signFull, generateConnection, instructions } =
  await import("data:text/javascript;base64," + source.toString("base64"));

test("registers a Desktop page with a fixed OpenSSH program", () => {
  const manifest = JSON.parse(readFileSync(new URL("../desktop/manifest.json", import.meta.url)));
  assert.equal(manifest.id, "j2ms.buzz-server");
  assert.equal(manifest.discovery?.category, "agents");
  assert.deepEqual(manifest.host, { processes: [{id: "ssh", program: "ssh"}, {id: "ssh-keygen", program: "ssh-keygen"}] });
  let page;
  apply({ react: {}, pages: { register(value) { page = value; } } });
  assert.equal(page.title, "Remote agents");
  assert.equal(typeof page.component, "function");
});

const setup = {
  address: "lab.example.org", port: "2222", login: "operator", launcher: "/home/operator/.local/bin/buzz-server",
  pairs: [{ id: "assistant", account: "buzz-assistant" }, { id: "writer", account: "buzz-writer" }],
};

function localHost(directory, sshArgs) {
  return { async spawn(id, options) {
    const keygen = id === "ssh-keygen";
    assert.equal(keygen ? options.cwd : id, keygen ? "~/.ssh" : "ssh");
    const child = spawn(id, keygen ? options.args : sshArgs(options.args), { cwd: directory, timeout: 10000 });
    child.stdout.on("data", value => options.onStdout(value.toString()));
    child.stderr.on("data", value => options.onStderr(value.toString()));
    child.stdin.on("error", () => {});
    return { exited: new Promise((resolve, reject) => child.once("close", resolve).once("error", reject)),
      async end(payload) { child.stdin.end(payload); }, async kill() { child.kill(); } };
  }};
}

test("OpenSSH generates distinct local keys and only the forced public entry leaves Desktop", async t => {
  const dir = mkdtempSync(join(tmpdir(), "buzz-desktop-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const local = localHost(dir);
  const first = await generateConnection(local, setup);
  const second = await generateConnection(local, setup);
  assert.notEqual(first.key, second.key);
  assert.notEqual(first.blob, second.blob);
  const pub = readFileSync(join(dir, first.key + ".pub"), "utf8").trim();
  assert.equal(pub, "ssh-ed25519 " + first.blob + " " + first.key);
  const { login, entry, install } = instructions(first);
  assert.equal(login, "ssh -F none -oStrictHostKeyChecking=ask -p 2222 operator@lab.example.org");
  assert.equal(entry, 'restrict,command="/home/operator/.local/bin/buzz-server --json desktop --grant assistant=buzz-assistant --grant writer=buzz-writer" ' + pub);
  assert.ok(install.includes("'" + entry + "' >> authorized_keys"));
  assert.deepEqual(Object.keys(first).sort(), [...Object.keys(setup), "key", "blob"].sort());

  let grants = { assistant: "buzz-assistant", writer: "buzz-writer" };
  const remote = { async spawn(id, options) {
    const { args } = options;
    assert.equal(id, "ssh");
    assert.deepEqual(args.slice(-7), ["-p", "2222", "-l", "operator", "--", setup.address, "buzz-server-desktop-v1"]);
    for (const arg of ["-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oIdentitiesOnly=yes",
      "-oIdentityFile=~/.ssh/" + first.key, "-oIdentityAgent=none", "-oCertificateFile=none",
      "-oPreferredAuthentications=publickey", "-oClearAllForwardings=yes"]) assert.ok(args.includes(arg));
    assert.equal(args[args.indexOf("-F") + 1], "none");
    options.onStdout(JSON.stringify({ schema_version: 1, operation: "desktop", ok: true,
      data: { protocol: 1, version: "fixture", grants, buzz_response_verified: false } }));
    return { async end() {}, exited: Promise.resolve(0) };
  }};
  assert.deepEqual((await exchange(remote, first, "probe")).grants, grants);
  grants.writer = "other";
  await assert.rejects(exchange(remote, first, "probe"), /different permissions/);
  grants = { assistant: "buzz-assistant", writer: "buzz-writer", extra: "extra" };
  await assert.rejects(exchange(remote, first, "probe"), /different permissions/);
  for (const changes of [{ key: "../id_rsa" }, { blob: first.blob + "\n" }, { port: "-F" }])
    assert.throws(() => instructions({ ...first, ...changes }));
});

test("refuses unsafe setup inputs before spawning and sanitizes keygen errors", async () => {
  let calls = 0;
  const local = { async spawn() { calls++; throw Error("SYNTHETIC-PRIVATE"); } };
  for (const bad of [{ address: "-F" }, { address: "bad\nhost" }, { address: "user@host" },
    { login: "root" }, { login: "a;id" }, { port: "0" }, { port: "65536" }, { port: "22 " },
    { launcher: "/tmp/../buzz-server" }, { launcher: "/tmp/$(id)/buzz-server" }, { launcher: '"/buzz-server' },
    { pairs: [] }, { pairs: [setup.pairs[0], setup.pairs[0]] },
    { pairs: [{ id: "a", account: "operator" }] }, { pairs: [{ id: "a", account: "root" }] },
    { pairs: [{ id: "a", account: "user;id" }] }, { pairs: [{ id: "a --grant", account: "user" }] }])
    await assert.rejects(generateConnection(local, { ...setup, ...bad }));
  assert.equal(calls, 0);
  await assert.rejects(generateConnection(local, setup), e => /ssh-keygen/.test(e.message) && !/PRIVATE/.test(e.message));
  assert.equal(calls, 1);
});

function host(code, message, check = () => {}) {
  return { async spawn(id, options) {
    assert.equal(id, "ssh");
    const { args, onStdout, onStderr } = options;
    assert.ok(args.includes("-oStrictHostKeyChecking=yes"));
    assert.ok(args.includes("-oBatchMode=yes"));
    assert.ok(args.includes("-oForwardAgent=no"));
    assert.deepEqual(args.slice(-3), ["--", "fixture", "buzz-server-desktop-v1"]);
    let finish;
    return { exited: new Promise(resolve => { finish = resolve; }), async kill() {},
      async end(payload) {
        check(payload, args);
        (code ? onStderr : onStdout)(message);
        finish(code);
      }
    };
  }};
}

test("separates host trust, access, incompatible version and connectivity", async () => {
  for (const [code, message, expected] of [
    [255, "Host key verification failed.", /identity.*fingerprint/i],
    [255, "Permission denied (publickey).", /access denied.*public key/i],
    [255, "ssh: Could not resolve hostname fixture: Name or service not known", /SSH config.*server address/],
    [255, "Connection timed out", /connection failed/],
    [127, "command not found", /missing or incompatible/],
    [0, '{"schema_version":2}', /incompatible/],
    [0, JSON.stringify({ schema_version: 1, operation: "desktop", ok: true,
      data: { protocol: 1, version: "0.9.0", grants: { assistant: {} }, buzz_response_verified: false } }), /incompatible/],
    [1, '{"operation":"desktop","schema_version":1,"ok":false,"error":{"code":"desktop_denied"}}', /access denied/],
  ]) await assert.rejects(exchange(host(code, message), "fixture", "probe"), expected);
  for (const alias of ["-oBadOption", "host;id", "host user", "user@host", "fixture\n", "a".repeat(129)])
    await assert.rejects(exchange(null, alias, "probe"), /Host.*buzz-lab.*user@host/);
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

test("definition is sent only on stdin", async () => {
  const remote = host(0, '{"schema_version":1,"operation":"desktop","ok":true,"data":{"id":"agent"}}',
    (input, args) => {
      assert.equal(JSON.parse(input).definition.prompt, "private fixture");
      assert.ok(!args.join(" ").includes("private fixture"));
    });
  assert.equal((await exchange(remote, "fixture", "create", { definition: { prompt: "private fixture" } })).id, "agent");
});

if (process.env.BUZZ_SSH_FIXTURE_CONFIG) test("disposable loopback sshd and actual CLI", async () => {
  const config = process.env.BUZZ_SSH_FIXTURE_CONFIG;
  const { root, port, login } = JSON.parse(process.env.BUZZ_SSH_FIXTURE);
  const remote = localHost(root, args => ["-F", config, ...args]);
  await assert.rejects(exchange(remote, "mismatch", "probe"), /identity/);
  await assert.rejects(exchange(remote, "denied", "probe"), /access denied/);
  await assert.rejects(exchange(remote, "missing", "probe"), /missing or incompatible/);
  const success = await exchange(remote, "fixture", "probe");
  assert.equal(success.buzz_response_verified, false);
  assert.deepEqual(success.grants, { assistant: "fixture" });

  // Only substitute the disposable key directory and host trust database.
  const directory = join(root, ".ssh");
  const keys = join(directory, "authorized_keys");
  const direct = localHost(directory, args => [
    "-oUserKnownHostsFile=" + join(root, "fixture.known"), "-oGlobalKnownHostsFile=none",
    ...args.map(arg => arg.replace("~/.ssh/", directory + "/")),
  ]);
  const connection = await generateConnection(direct, { ...setup, login, port,
    address: "127.0.0.1", launcher: join(root, "buzz-server") });
  const { install, entry } = instructions(connection);
  const installKey = () => execFileSync("/bin/bash", ["-c", install], {
    env: { HOME: root, PATH: "/usr/bin:/bin" }, encoding: "utf8", timeout: 5000,
  });
  await assert.rejects(exchange(direct, connection, "probe"), /access denied/);
  symlinkSync(join(root, "keys"), keys);
  assert.match(installKey(), /Check the login/);
  unlinkSync(keys);
  writeFileSync(keys, "# existing entry");
  assert.match(installKey(), /Key added/);
  assert.match(installKey(), /Check the login/);
  assert.equal(readFileSync(keys, "utf8"), "# existing entry\n" + entry + "\n");
  const result = await exchange(direct, connection, "probe");
  assert.deepEqual(result.grants, { assistant: "buzz-assistant", writer: "buzz-writer" });
  unlinkSync(keys);
  await assert.rejects(exchange(direct, connection, "probe"), /access denied/);
});
