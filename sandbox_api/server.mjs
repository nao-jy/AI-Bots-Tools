import { randomUUID, timingSafeEqual } from "node:crypto";
import { createServer } from "node:http";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import express from "express";
import WebSocket, { WebSocketServer } from "ws";
import { OPEN_SANDBOX } from "./opensandbox.ts";

const SESSION_TTL_MS = 60 * 60 * 1000;
const MAX_FILE_BYTES = 10 * 1024 * 1024;

export function createSandboxApi({
  providers = [OPEN_SANDBOX],
  token,
  now = Date.now,
}) {
  if (!token) throw new Error("SANDBOX_API_TOKEN is required");
  const sessions = new Map();
  const pendingTerminalOperations = new Set();
  const track = (promise) => {
    pendingTerminalOperations.add(promise);
    void promise.then(
      () => pendingTerminalOperations.delete(promise),
      () => pendingTerminalOperations.delete(promise),
    );
    return promise;
  };
  const app = express();
  const server = createServer(app);
  const wss = new WebSocketServer({ noServer: true, maxPayload: 1024 * 1024 });
  const validToken = (header) => {
    if (typeof header !== "string" || !header.startsWith("Bearer "))
      return false;
    const given = Buffer.from(header.slice(7));
    const expected = Buffer.from(token);
    return given.length === expected.length && timingSafeEqual(given, expected);
  };
  app.use((req, res, next) =>
    validToken(req.headers.authorization)
      ? next()
      : res.status(401).json({ error: "Unauthorized" }),
  );
  const json = express.json({ limit: "1mb" });
  const raw = express.raw({
    type: "application/octet-stream",
    limit: MAX_FILE_BYTES,
  });
  const provider = async (name) => {
    const value = providers.find((p) => p.sandboxType === name);
    if (!value || !(await value.isAvailable()))
      throw new Error("Unsupported sandbox provider");
    return value;
  };
  const validStrings = (v) =>
    v &&
    typeof v === "object" &&
    !Array.isArray(v) &&
    Object.values(v).every((item) => typeof item === "string");
  const validList = (v) =>
    Array.isArray(v) && v.every((item) => typeof item === "string");
  const validateOptions = (body) => {
    if (
      !body ||
      typeof body.provider !== "string" ||
      !validStrings(body.envs) ||
      !validList(body.allowedDomains)
    )
      throw new Error("Invalid sandbox options");
  };
  const cleanExpired = () => {
    const cutoff = now() - SESSION_TTL_MS;
    for (const [key, session] of sessions)
      if (session.lastUsed < cutoff) sessions.delete(key);
  };
  const sessionFor = (id) => {
    cleanExpired();
    const session = sessions.get(id);
    if (!session) throw new Error("Sandbox session not found or expired");
    session.lastUsed = now();
    return session;
  };
  app.get("/v1/providers", async (_req, res) => {
    const available = await Promise.all(
      providers.map(async (p) =>
        (await p.isAvailable()) ? p.sandboxType : null,
      ),
    );
    res.json({ providers: available.filter(Boolean) });
  });
  app.post("/v1/sessions", json, async (req, res) => {
    validateOptions(req.body);
    const {
      provider: name,
      instanceId,
      envs,
      allowedDomains,
      initCommands,
    } = req.body;
    if (
      (instanceId !== null && typeof instanceId !== "string") ||
      !validList(initCommands)
    )
      throw new Error("Invalid sandbox session");
    const backend = await provider(name);
    const opened = await backend.getBashSandbox(
      instanceId,
      envs,
      allowedDomains,
      initCommands,
    );
    if (req.aborted || res.destroyed) {
      if (opened.createdInstanceId)
        await backend.destroySandbox(opened.createdInstanceId);
      return;
    }
    const id = randomUUID();
    cleanExpired();
    sessions.set(id, { sandbox: opened.sandbox, lastUsed: now() });
    res
      .status(201)
      .json({ sessionId: id, createdInstanceId: opened.createdInstanceId });
  });
  app.delete("/v1/sessions/:sessionId", (req, res) => {
    sessions.delete(req.params.sessionId);
    res.status(204).end();
  });
  app.post("/v1/sessions/:sessionId/commands", json, async (req, res) => {
    if (typeof req.body?.command !== "string")
      throw new Error("Invalid command");
    res.json(
      await sessionFor(req.params.sessionId).sandbox.executeCommand(
        req.body.command,
      ),
    );
  });
  app.get("/v1/sessions/:sessionId/file", async (req, res, next) => {
    try {
      const path = req.query.path;
      if (typeof path !== "string" || !path) throw new Error("Invalid path");
      const source = sessionFor(
        req.params.sessionId,
      ).sandbox.readFileBinaryStream(path);
      res.type("application/octet-stream");
      await pipeline(Readable.from(source), res);
    } catch (error) {
      next(error);
    }
  });
  app.put("/v1/sessions/:sessionId/file", raw, async (req, res) => {
    const path = req.query.path;
    if (typeof path !== "string" || !path || !Buffer.isBuffer(req.body))
      throw new Error("Invalid file");
    await sessionFor(req.params.sessionId).sandbox.writeFiles([
      { path, content: req.body },
    ]);
    res.status(204).end();
  });
  app.post(
    "/v1/instances/:instanceId/commands/open-network",
    json,
    async (req, res) => {
      validateOptions(req.body);
      if (typeof req.body.command !== "string")
        throw new Error("Invalid command");
      const backend = await provider(req.body.provider);
      res.json(
        await backend.executeCommandWithOpenNetwork(
          req.params.instanceId,
          req.body.envs,
          req.body.allowedDomains,
          req.body.command,
        ),
      );
    },
  );
  app.delete("/v1/instances/:instanceId", json, async (req, res) => {
    if (typeof req.body?.provider !== "string")
      throw new Error("Invalid provider");
    const backend = await provider(req.body.provider);
    await backend.destroySandbox(req.params.instanceId);
    res.status(204).end();
  });
  server.on("upgrade", (req, socket, head) => {
    if (req.url !== "/v1/terminals" || !validToken(req.headers.authorization)) {
      socket.write("HTTP/1.1 401 Unauthorized\r\nConnection: close\r\n\r\n");
      socket.destroy();
      return;
    }
    wss.handleUpgrade(req, socket, head, (ws) =>
      wss.emit("connection", ws, req),
    );
  });
  wss.on("connection", (ws) => {
    let terminal = null;
    let starting = false;
    let closed = false;
    let closing = false;
    let closePromise;
    let operationQueue = Promise.resolve();
    const safeClose = () => {
      if (!closePromise && terminal) closePromise = track(terminal.close());
      return closePromise;
    };
    const timer = setTimeout(
      () => ws.close(1008, "Initialization timeout"),
      15000,
    );
    ws.on("message", async (data, isBinary) => {
      try {
        if (isBinary) throw new Error("Unexpected binary message");
        const msg = JSON.parse(data.toString());
        if (closing) return;
        if (!terminal) {
          if (starting || msg.type !== "open")
            throw new Error("Invalid terminal initialization");
          starting = true;
          validateOptions(msg);
          if (
            typeof msg.instanceId !== "string" ||
            !Number.isInteger(msg.size?.cols) ||
            !Number.isInteger(msg.size?.rows) ||
            msg.size.cols < 1 ||
            msg.size.rows < 1 ||
            msg.size.cols > 1000 ||
            msg.size.rows > 1000
          )
            throw new Error("Invalid terminal options");
          const backend = await provider(msg.provider);
          terminal = await track(
            backend.createTerminalSession(
              msg.instanceId,
              msg.envs,
              msg.allowedDomains,
              msg.size,
              (bytes) => {
                if (ws.readyState === WebSocket.OPEN)
                  ws.send(bytes, { binary: true });
              },
              (exitCode) => {
              if (!closing && ws.readyState === WebSocket.OPEN) {
                  ws.send(JSON.stringify({ type: "exit", exitCode }));
                  ws.close();
                }
              },
            ),
          );
          clearTimeout(timer);
          if (closed || ws.readyState !== WebSocket.OPEN) {
            await safeClose();
            return;
          }
          ws.send(JSON.stringify({ type: "ready" }));
        } else if (msg.type === "input" && typeof msg.data === "string") {
          operationQueue = operationQueue.then(() =>
            terminal.sendInput(msg.data),
          );
          await operationQueue;
        } else if (
          msg.type === "resize" &&
          Number.isInteger(msg.cols) &&
          Number.isInteger(msg.rows) &&
          msg.cols > 0 &&
          msg.rows > 0 &&
          msg.cols <= 1000 &&
          msg.rows <= 1000
        ) {
          operationQueue = operationQueue.then(() =>
            terminal.resize({ cols: msg.cols, rows: msg.rows }),
          );
          await operationQueue;
        } else if (msg.type === "close") {
          closing = true;
          await operationQueue;
          await safeClose();
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: "closed" }));
            ws.close();
          }
        } else throw new Error("Invalid terminal message");
      } catch {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(
            JSON.stringify({
              type: "error",
              message: "Terminal operation failed",
            }),
          );
          ws.close(1011);
        }
      }
    });
    const finish = () => {
      closed = true;
      clearTimeout(timer);
      void safeClose()?.catch(() =>
        console.error(
          "Failed to close sandbox terminal and restore its network policy",
        ),
      );
    };
    ws.on("close", finish);
    ws.on("error", finish);
  });
  app.use((err, _req, res, _next) => {
    if (!res.headersSent)
      res
        .status(err?.status === 413 ? 413 : 400)
        .json({ error: "Sandbox API operation failed" });
    else res.destroy();
  });
  return {
    app,
    server,
    close: async () => {
      const serverClosed = server.listening
        ? new Promise((resolve) => server.close(resolve))
        : Promise.resolve();
      for (const ws of wss.clients) ws.close();
      const forceClose = setTimeout(() => {
        for (const ws of wss.clients) ws.terminate();
      }, 5000);
      forceClose.unref();
      await new Promise((resolve) => wss.close(resolve));
      clearTimeout(forceClose);
      while (pendingTerminalOperations.size)
        await Promise.allSettled([...pendingTerminalOperations]);
      await serverClosed;
    },
  };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const api = createSandboxApi({ token: process.env.SANDBOX_API_TOKEN });
  api.server.listen(Number(process.env.SANDBOX_API_PORT || 8090), "0.0.0.0");
  let shuttingDown = false;
  const shutdown = async () => {
    if (shuttingDown) return;
    shuttingDown = true;
    try {
      await api.close();
      process.exitCode = 0;
    } catch {
      console.error("Sandbox API shutdown failed");
      process.exitCode = 1;
    }
  };
  process.once("SIGTERM", shutdown);
  process.once("SIGINT", shutdown);
}
