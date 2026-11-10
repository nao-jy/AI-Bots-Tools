import { test } from "node:test";
import assert from "node:assert/strict";
import { once } from "node:events";
import WebSocket from "ws";
import { createSandboxApi } from "../server.mjs";

test("sandbox API supports discovery, lifecycle, files, commands and terminal", async (t) => {
  const files = new Map();
  const events = [];
  let output;
  const provider = {
    sandboxType: "Fake",
    isAvailable: async () => true,
    getBashSandbox: async (instanceId, envs, allowedDomains, initCommands) => {
      events.push(["open", instanceId, envs, allowedDomains, initCommands]);
      return {
        createdInstanceId: instanceId ? null : "instance-1",
        sandbox: {
          executeCommand: async (command) => ({
            stdout: command,
            stderr: "",
            exitCode: 0,
          }),
          readFileBinaryStream: async function* (path) {
            yield files.get(path);
          },
          writeFiles: async (items) => {
            for (const item of items) files.set(item.path, item.content);
          },
        },
      };
    },
    executeCommandWithOpenNetwork: async (
      instanceId,
      envs,
      allowedDomains,
      command,
    ) => {
      events.push(["open-network", instanceId, envs, allowedDomains, command]);
      return { stdout: "ok", stderr: "", exitCode: 0 };
    },
    createTerminalSession: async (
      instanceId,
      _envs,
      _domains,
      _size,
      onData,
      onExit,
    ) => {
      output = onData;
      events.push(["terminal-open", instanceId]);
      return {
        sendInput: async (data) => events.push(["input", data]),
        resize: async (size) => events.push(["resize", size]),
        close: async () => {
          onExit(0);
          events.push(["terminal-closed"]);
        },
      };
    },
    destroySandbox: async (instanceId) => events.push(["destroy", instanceId]),
  };
  const api = createSandboxApi({ providers: [provider], token: "secret" });
  api.server.listen(0, "127.0.0.1");
  await once(api.server, "listening");
  t.after(async () => api.close());
  const root = `http://127.0.0.1:${api.server.address().port}`;
  const headers = { Authorization: "Bearer secret" };
  const json = (body) => ({
    method: "POST",
    headers: { ...headers, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  assert.equal((await fetch(`${root}/v1/providers`)).status, 401);
  assert.deepEqual(
    await (await fetch(`${root}/v1/providers`, { headers })).json(),
    { providers: ["Fake"] },
  );
  const options = {
    provider: "Fake",
    instanceId: null,
    envs: { A: "B" },
    allowedDomains: ["example.com"],
    initCommands: ["setup"],
  };
  const created = await (
    await fetch(`${root}/v1/sessions`, json(options))
  ).json();
  assert.equal(created.createdInstanceId, "instance-1");
  const sid = created.sessionId;
  assert.deepEqual(
    await (
      await fetch(
        `${root}/v1/sessions/${sid}/commands`,
        json({ command: "echo ok" }),
      )
    ).json(),
    { stdout: "echo ok", stderr: "", exitCode: 0 },
  );
  const fileUrl = `${root}/v1/sessions/${sid}/file?path=${encodeURIComponent("folder/file.bin")}`;
  assert.equal(
    (
      await fetch(fileUrl, {
        method: "PUT",
        headers: { ...headers, "Content-Type": "application/octet-stream" },
        body: Buffer.from([0, 1, 255]),
      })
    ).status,
    204,
  );
  assert.deepEqual(
    Buffer.from(await (await fetch(fileUrl, { headers })).arrayBuffer()),
    Buffer.from([0, 1, 255]),
  );
  assert.equal(
    (
      await fetch(
        `${root}/v1/instances/instance-1/commands/open-network`,
        json({ ...options, command: "setup" }),
      )
    ).status,
    200,
  );
  const ws = new WebSocket(root.replace("http:", "ws:") + "/v1/terminals", {
    headers,
  });
  await once(ws, "open");
  ws.send(
    JSON.stringify({
      type: "open",
      ...options,
      instanceId: "instance-1",
      size: { cols: 80, rows: 24 },
    }),
  );
  let [frame] = await once(ws, "message");
  assert.equal(JSON.parse(frame.toString()).type, "ready");
  ws.send(JSON.stringify({ type: "input", data: "hello" }));
  ws.send(JSON.stringify({ type: "resize", cols: 100, rows: 30 }));
  const received = once(ws, "message");
  output(Buffer.from("output"));
  [frame] = await received;
  assert.equal(frame.toString(), "output");
  ws.send(JSON.stringify({ type: "close" }));
  [frame] = await once(ws, "message");
  assert.equal(JSON.parse(frame.toString()).type, "closed");
  await once(ws, "close");
  assert.deepEqual(
    events.filter((e) => ["input", "resize", "terminal-closed"].includes(e[0])),
    [
      ["input", "hello"],
      ["resize", { cols: 100, rows: 30 }],
      ["terminal-closed"],
    ],
  );
  assert.equal(
    (await fetch(`${root}/v1/sessions/${sid}`, { method: "DELETE", headers }))
      .status,
    204,
  );
  assert.equal(
    (await fetch(`${root}/v1/sessions/${sid}/commands`, json({ command: "x" })))
      .status,
    400,
  );
  assert.equal(
    (
      await fetch(`${root}/v1/instances/instance-1`, {
        ...json({ provider: "Fake" }),
        method: "DELETE",
      })
    ).status,
    204,
  );
  assert.ok(events.some((e) => e[0] === "destroy"));
});

test("shutdown waits for terminal cleanup", async () => {
  let cleaned = false;
  const provider = {
    sandboxType: "Fake",
    isAvailable: async () => true,
    createTerminalSession: async () => ({
      sendInput: async () => {},
      resize: async () => {},
      close: async () => {
        await new Promise((resolve) => setTimeout(resolve, 30));
        cleaned = true;
      },
    }),
  };
  const api = createSandboxApi({ providers: [provider], token: "secret" });
  api.server.listen(0, "127.0.0.1");
  await once(api.server, "listening");
  const ws = new WebSocket(
    `ws://127.0.0.1:${api.server.address().port}/v1/terminals`,
    { headers: { Authorization: "Bearer secret" } },
  );
  await once(ws, "open");
  ws.send(
    JSON.stringify({
      type: "open",
      provider: "Fake",
      instanceId: "id",
      envs: {},
      allowedDomains: [],
      size: { cols: 80, rows: 24 },
    }),
  );
  const [ready] = await once(ws, "message");
  assert.equal(JSON.parse(ready.toString()).type, "ready");
  await api.close();
  assert.equal(cleaned, true);
});
