// Copy into the pinned Desktop test tree only. See docs/hosted-trial.md.
import * as react from "react";
import { expect, it, vi } from "vitest";
import { setup } from "./service-setup";
import { viewer } from "./service-testing";
import { memoryStorage } from "./test-fakes";
import { apply } from "./trial-provider.js";

// Keep Desktop's archive logic and synthetic community. Capture listing writes.
const publish = vi.hoisted(() => vi.fn(async () => {}));
const unlist = vi.hoisted(() => vi.fn(async () => {}));
vi.mock("./relay-removal", async (original) => ({
  ...(await original<typeof import("./relay-removal")>()),
  publishAgentRecord: publish,
  removeRelayAgent: unlist,
}));

it("uses one hosted key across activation failure, restart, rename and removal retry", async () => {
  const key = "e".repeat(64);
  const owner = { id: "sagmans.tailscale-host", revision: "trial" };
  const type = owner.id + "/tailscale-host";
  const config = { host: "lab", harness: "goose" };
  const community = "wss://relay.example.test";
  const path = "/agents/" + key;
  const storage = memoryStorage();
  const changes: string[] = [];
  const bodies: unknown[] = [];

  // Emulate the helper's line protocol. No helper, socket, key or model.
  const host = {
    async spawn(id: string, { onStdout }: { onStdout: (line: string) => void }) {
      expect(id).toBe("hosts");
      return {
        exited: new Promise(() => {}),
        async write(line: string) {
          const req = JSON.parse(line);
          const answer = (value: object) =>
            onStdout(JSON.stringify({ id: req.id, ok: true, ...value }) + "\n");
          const reply = (status: number, body: object = {}) =>
            answer({ status, body: JSON.stringify(body) });
          if (req.op === "read")
            return answer({ hosts: [{ id: "lab", label: "Lab", origin: "https://lab.example.ts.net" }] });
          if (req.op !== "request" || req.host !== "lab") throw new Error("Unexpected operation");
          const route = req.method + " " + req.path;
          if (route === "GET /harnesses")
            return reply(200, { harnesses: [{ id: "goose", ready: true }] });
          changes.push(route);
          bodies.push(req.body && JSON.parse(req.body));
          switch (route) {
            case "POST /agents":
              return reply(201, { pubkey: key });
            case "POST " + path + "/activate":
            case "DELETE " + path:
              return changes.indexOf(route) === changes.length - 1
                ? reply(503, { message: "trial interrupted" })
                : reply(204);
            case "PUT " + path + "/profile":
              return reply(204);
            default:
              throw new Error("Unexpected route");
          }
        },
      };
    },
  };

  async function desktop() {
    const fixture = await setup({ storage });
    fixture.owners.set(owner.id, owner);
    const { agents } = fixture.plugin.extend({ pluginOwner: owner });
    await apply({ agents, host, react });
    return fixture;
  }

  vi.stubGlobal("localStorage", memoryStorage());
  try {
    const first = await desktop();
    await expect(first.service.create({ type, name: "Sky", config })).rejects.toThrow("trial interrupted");
    expect(first.service.find(key)?.unfinished).toBe(true);
    expect(publish).not.toHaveBeenCalled();
    expect(first.native.create).not.toHaveBeenCalled();

    const { service, native, archives } = await desktop();
    await vi.waitFor(() => expect(service.find(key)?.unfinished).toBe(true));
    const agent = await service.finish(key);
    expect(agent).toMatchObject({ pubkey: key, place: "hosted" });
    expect(agent.unfinished).toBeUndefined();
    expect(native.create).not.toHaveBeenCalled();
    expect(bodies[0]).toEqual({ name: "Sky", community });
    expect(bodies[1]).toMatchObject({
      name: "Sky", community, auth: ["auth", viewer, "", "f".repeat(128)],
      config: { harness: "goose" },
    });
    expect(bodies[2]).toEqual(bodies[1]);
    expect(publish).toHaveBeenCalledTimes(1);
    await service.save(key, { name: "Sea" });
    expect(bodies[3]).toMatchObject({ name: "Sea" });
    expect(publish).toHaveBeenLastCalledWith(
      expect.anything(), { pubkey: key, name: "Sea", runtime: type }, expect.any(AbortSignal),
    );
    await expect(service.remove(key)).rejects.toThrow("may still be running");
    expect(archives.request).toHaveBeenCalled();
    expect(unlist).not.toHaveBeenCalled();
    expect(service.find(key)?.place).toBe("hosted");
    await service.remove(key);
    expect(unlist).toHaveBeenCalledTimes(1);
    expect(service.find(key)).toBeUndefined();
    expect(changes).toEqual([
      "POST /agents", "POST " + path + "/activate", "POST " + path + "/activate",
      "PUT " + path + "/profile", "DELETE " + path, "DELETE " + path,
    ]);
  } finally {
    vi.unstubAllGlobals();
  }
});
