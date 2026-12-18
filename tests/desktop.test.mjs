import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { spawn } from "node:child_process";

// Load the exact self-contained Buzz module without a bundler or package.json.
const source = readFileSync(new URL("../desktop/plugin.js", import.meta.url));
const { apply, exchange, signFull } = await import("data:text/javascript;base64," + source.toString("base64"));

test("registers a Desktop page with a fixed OpenSSH program", () => {
  const manifest = JSON.parse(readFileSync(new URL("../desktop/manifest.json", import.meta.url)));
  assert.equal(manifest.id, "j2ms.buzz-server");
  assert.equal(manifest.discovery?.category, "agents");
  assert.deepEqual(manifest.host, { processes: [{id: "ssh", program: "ssh"}] });
  let page;
  apply({ react: {}, pages: { register(value) { page = value; } } });
  assert.equal(page.title, "Remote agents");
  assert.equal(typeof page.component, "function");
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
  const remote = { async spawn(id, options) {
    const child = spawn("/usr/bin/ssh", ["-F", process.env.BUZZ_SSH_FIXTURE_CONFIG, ...options.args]);
    child.stdout.on("data", value => options.onStdout(value.toString()));
    child.stderr.on("data", value => options.onStderr(value.toString()));
    child.stdin.on("error", () => {});
    return { exited: new Promise(resolve => child.once("close", resolve)),
      async end(payload) { child.stdin.end(payload); }, async kill() { child.kill(); } };
  }};
  await assert.rejects(exchange(remote, "mismatch", "probe"), /identity/);
  await assert.rejects(exchange(remote, "denied", "probe"), /access denied/);
  await assert.rejects(exchange(remote, "missing", "probe"), /missing or incompatible/);
  const success = await exchange(remote, "fixture", "probe");
  assert.equal(success.buzz_response_verified, false);
  assert.deepEqual(success.grants, { assistant: "fixture" });
});
