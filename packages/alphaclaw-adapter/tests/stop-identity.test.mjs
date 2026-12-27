/** stopServer() signals only a process that is shown to be the server on that port. */
import "./clean-env.mjs";
import assert from "node:assert/strict";
import childProcess from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, it, mock } from "node:test";
import { createAdapter } from "../src/index.ts";
import { LOOPBACK_ADDRESS } from "./fake-alphaclaw.mjs";

/**
 * A stand-in AlphaClaw. MODE is empty (writes its record and signs, as today's versions do), "old"
 * (neither), or "deaf" (answers one proof, then stops listening but keeps running).
 */
const SERVE = `
const crypto = require("node:crypto"), fs = require("node:fs"), http = require("node:http"), path = require("node:path");
const { MODE = "", PORT, ALPHACLAW_ROOT_DIR } = process.env;
const key = crypto.randomBytes(32).toString("hex");
setInterval(() => {}, 1000);
const server = http.createServer((req, res) => {
  const { pathname, searchParams } = new URL(req.url, "http://localhost");
  if (pathname === "/health") return res.end('{"gateway":"running"}');
  if (pathname !== "/instance-proof" || MODE === "old") return res.writeHead(404).end("{}");
  const { localAddress, localPort } = req.socket;
  const signed = JSON.stringify(["alphaclaw-instance-v1", searchParams.get("nonce"), localAddress, localPort]);
  res.end(JSON.stringify({ proof: crypto.createHmac("sha256", Buffer.from(key, "hex")).update(signed).digest("hex") }));
  if (MODE === "deaf") res.on("finish", () => { server.close(); setImmediate(() => server.closeAllConnections()); });
});
server.listen(Number(PORT), "${LOOPBACK_ADDRESS}", () => {
  if (MODE === "old") return;
  const record = { key, pid: process.pid, address: "${LOOPBACK_ADDRESS}", port: Number(PORT), version: "1.0.0", appDir: process.cwd() };
  fs.writeFileSync(path.join(ALPHACLAW_ROOT_DIR, "alphaclaw-instance.json"), JSON.stringify(record));
});
`;
const NAMES = ["ALPHACLAW_PID_FILE", "ALPHACLAW_ROOT", "ALPHACLAW_ROOT_DIR", "ALPHACLAW_INSTALL_DIR", "MODE"];
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const alive = (pid) => {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
};

let dir;
let root;
let pidFile;
let children;
let saved;
beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "ac-stop-"));
  root = path.join(dir, "checkout");
  pidFile = path.join(dir, "server.pid");
  // Whoever starts a process, the adapter included: ended through its handle, never by its number.
  children = [];
  const { spawn } = childProcess;
  mock.method(childProcess, "spawn", (...args) => {
    const child = spawn(...args);
    children.push(child);
    return child;
  });
  fs.mkdirSync(path.join(root, "bin"), { recursive: true });
  fs.mkdirSync(path.join(dir, "data"));
  fs.writeFileSync(path.join(root, "bin", "alphaclaw.js"), SERVE);
  fs.writeFileSync(path.join(root, "package.json"), '{"version":"1.0.0"}');
  saved = NAMES.map((name) => [name, process.env[name]]);
  for (const name of NAMES) delete process.env[name];
  process.env.ALPHACLAW_ROOT = root;
  process.env.ALPHACLAW_ROOT_DIR = path.join(dir, "data");
});
afterEach(async () => {
  mock.restoreAll();
  for (const child of children) {
    if (child.pid === undefined || child.exitCode !== null || child.signalCode !== null) continue;
    const gone = new Promise((resolve) => child.once("exit", resolve));
    child.ref();
    child.kill("SIGKILL");
    await Promise.race([gone, sleep(5000)]);
  }
  for (const [name, value] of saved) {
    if (value === undefined) delete process.env[name];
    else process.env[name] = value;
  }
  // Windows lets go of a dead child's working folder a moment after the process is gone.
  fs.rmSync(dir, { recursive: true, force: true, maxRetries: 50, retryDelay: 50 });
});

async function freePort() {
  const server = http.createServer();
  await new Promise((resolve) => server.listen(0, LOOPBACK_ADDRESS, resolve));
  const { port } = server.address();
  await new Promise((resolve) => server.close(resolve));
  return port;
}
function run(args, env = {}) {
  return childProcess.spawn(process.execPath, args, { cwd: root, stdio: "ignore", env: { ...process.env, ...env } });
}
/** A process that is nobody's AlphaClaw, but has the number in the PID file. */
const bystander = () => run(["-e", "setInterval(() => {}, 1000)"]).pid;
function newAdapter(port) {
  const adapter = createAdapter();
  adapter.configure({ host: "localhost", port });
  return adapter;
}
/** An AlphaClaw that an earlier process started, or that nobody here did. */
async function serving(mode = "", { port, env } = {}) {
  port ??= await freePort();
  const { pid } = run(["bin/alphaclaw.js", "start"], { MODE: mode, PORT: String(port), ...env });
  assert.equal((await newAdapter(port).waitForReady({ intervalMs: 20 })).ready, true);
  return { pid, port };
}
const note = (pid, port) => fs.writeFileSync(pidFile, port ? `${pid}\n${port}\n` : `${pid}\n`);
const stop = (port, options) => newAdapter(port).stopServer({ pidFile, graceMs: 5000, ...options });

describe("a reused PID", { timeout: 30_000 }, () => {
  for (const [name, withPort] of [["with a port", true], ["without a port", false]]) {
    it(`in a PID file ${name} is not signalled when an old AlphaClaw answers`, async () => {
      const { pid, port } = await serving("old");
      const other = bystander();
      note(other, withPort && port);
      const result = await stop(port);
      assert.equal(result.ok, false);
      assert.match(result.error, new RegExp(`PID ${other}\\b`));
      assert.deepEqual([alive(other), alive(pid)], [true, true]);
    });

    it(`in a PID file ${name} gives way to the PID that AlphaClaw proves`, async () => {
      const { pid, port } = await serving();
      const other = bystander();
      note(other, withPort && port);
      const result = await stop(port);
      assert.deepEqual([result.ok, result.stopped, result.pid], [true, true, pid], result.error);
      assert.deepEqual([alive(other), alive(pid)], [true, false]);
      assert.equal(fs.existsSync(pidFile), false);
    });
  }

  it("without a port is not signalled when nothing answers", async () => {
    const other = bystander();
    note(other);
    const result = await stop(await freePort());
    assert.equal(result.ok, false);
    assert.equal(alive(other), true);
  });

  it("is not signalled when another install answers", async () => {
    const elsewhere = path.join(dir, "other-data");
    fs.mkdirSync(elsewhere);
    const { pid, port } = await serving("", { env: { ALPHACLAW_ROOT_DIR: elsewhere } });
    const other = bystander();
    // The number may also have gone to that other install itself.
    for (const recorded of [other, pid]) {
      note(recorded, port);
      const result = await stop(port);
      assert.equal(result.ok, false);
      assert.match(result.error, /ALPHACLAW_ROOT_DIR/);
      assert.deepEqual([alive(other), alive(pid)], [true, true]);
    }
  });
});

describe("a server from an earlier process", { timeout: 30_000 }, () => {
  it("is stopped after it replaced itself in an update", async () => {
    const first = await serving();
    note(first.pid, first.port);
    children[0].kill("SIGKILL");
    while (alive(first.pid)) await sleep(20);
    const { pid } = await serving("", { port: first.port });
    const result = await stop(first.port);
    assert.deepEqual([result.stopped, result.pid, alive(pid)], [true, pid, false], result.error);
  });

  it("is stopped when its checkout has a newer version, though it gets no stored password", async () => {
    const { pid, port } = await serving();
    note(pid, port);
    fs.writeFileSync(path.join(root, "package.json"), '{"version":"2.0.0"}');
    const result = await stop(port);
    assert.deepEqual([result.stopped, alive(pid)], [true, false], result.error);
  });

  it("too old to prove itself is stopped when the system shows it on the port", async () => {
    const { pid, port } = await serving("old");
    note(pid, port);
    const result = await stop(port);
    assert.deepEqual([result.stopped, result.pid, alive(pid)], [true, pid, false], result.error);
  });

  it("too old, and replaced by one that is not ours, is left alone", async () => {
    const { pid, port } = await serving("old");
    note(999999999, port);
    const result = await stop(port);
    assert.deepEqual([result.ok, alive(pid)], [false, true]);
  });

  for (const mode of ["", "old"]) {
    it(`is forced only after a second check (${mode || "current"} version)`, async () => {
      const { pid, port } = await serving(mode);
      note(pid, port);
      // Signal 0 does nothing, so the server outlives its grace period.
      const result = await stop(port, { signal: 0, graceMs: 300 });
      assert.deepEqual([result.forced, alive(pid)], [true, false], result.error);
    });
  }

  it("is not forced when it can no longer be identified", async () => {
    const { pid, port } = await serving("deaf");
    note(pid, port);
    const result = await stop(port, { signal: 0, graceMs: 300 });
    assert.deepEqual([result.ok, result.forced, result.pid], [false, undefined, pid]);
    assert.equal(alive(pid), true);
    assert.equal(fs.existsSync(pidFile), true);
  });
});

it("our own child is stopped without any proof", { timeout: 30_000 }, async () => {
  const port = await freePort();
  const adapter = newAdapter(port);
  fs.writeFileSync(path.join(root, "bin", "alphaclaw.js"), "setInterval(() => {}, 1000);");
  const { pid } = await adapter.startServer({ port, pidFile, alphaclawRoot: root });
  const result = await adapter.stopServer({ signal: 0, graceMs: 100 });
  assert.deepEqual([result.forced, result.pid, alive(pid)], [true, pid, false], result.error);
});

describe("commandeering", { timeout: 30_000 }, () => {
  it("tells a current version from an old one and says what can be stopped", async () => {
    const current = await serving();
    note(current.pid, current.port);
    const seen = await newAdapter(current.port).identify({ pidFile });
    assert.deepEqual([seen.identity, seen.pid, seen.stoppable], ["proven", current.pid, true]);

    const old = await serving("old");
    note(old.pid, old.port);
    const ours = await newAdapter(old.port).identify({ pidFile });
    assert.deepEqual([ours.identity, ours.pid, ours.stoppable], ["old", old.pid, true]);

    fs.rmSync(pidFile);
    const theirs = await newAdapter(old.port).identify({ pidFile });
    assert.deepEqual([theirs.identity, theirs.pid, theirs.stoppable], ["old", undefined, false]);
    assert.match(theirs.advice, /update/i);
    assert.equal(alive(old.pid), true);
  });

  /** An adapter that found the server on `port`, as ensureRunning() does on the usual ports. */
  async function found(port) {
    const adapter = createAdapter();
    assert.equal((await adapter.discoverPort("localhost", [port])).found, true);
    return adapter;
  }
  const NAMED = {
    pidFile: () => ({ pidFile }),
    alphaclawRoot: () => {
      fs.copyFileSync(pidFile, path.join(root, "alphaclaw-server.pid"));
      return { alphaclawRoot: root };
    },
    ALPHACLAW_PID_FILE: () => {
      process.env.ALPHACLAW_PID_FILE = pidFile;
      return {};
    },
  };
  for (const [name, options] of Object.entries(NAMED)) {
    it(`a server that was found keeps its own identity when ${name} is about another one`, async () => {
      const a = await serving("old");
      const b = await serving();
      note(b.pid, b.port);
      const adapter = await found(a.port);
      const named = options();
      const seen = await adapter.identify(named);
      assert.deepEqual([seen.port, seen.identity, seen.pid, seen.stoppable], [a.port, "old", undefined, false]);
      // The variable only sets the default file, which never leads to another port.
      const reason = name === "ALPHACLAW_PID_FILE" ? /./ : new RegExp(`port ${b.port}\\b`);
      assert.match(seen.advice, reason);
      const result = await adapter.stopServer({ ...named, graceMs: 100 });
      assert.deepEqual([result.ok, result.port, result.stopped], [false, a.port, undefined]);
      assert.match(result.error, reason);
      assert.deepEqual([alive(a.pid), alive(b.pid)], [true, true]);
      assert.equal(fs.existsSync(pidFile), true);

      // Pointing the adapter at the other server says which one is meant.
      adapter.configure({ port: b.port });
      assert.equal((await adapter.stopServer(named)).pid, b.pid);
      assert.equal(alive(a.pid), true);
    });
  }

  it("a found server stays found under another loopback name, after a login and in a queued stop", async () => {
    const a = await serving("old");
    const b = await serving();
    note(b.pid, b.port);
    const adapter = await found(a.port);
    adapter.configure({ host: LOOPBACK_ADDRESS });
    await adapter.login("any-password");
    const stopping = adapter.stopServer({ pidFile, graceMs: 100 });
    // Another discovery, before that stop has had its turn.
    await adapter.discoverPort("localhost", [b.port]);
    const result = await stopping;
    assert.deepEqual([result.ok, result.port], [false, a.port]);
    assert.deepEqual([alive(a.pid), alive(b.pid)], [true, true]);
  });

  it("a server that was found is stoppable through its own PID file, with or without a port", async () => {
    for (const [mode, withPort] of [["", true], ["old", false]]) {
      const { pid, port } = await serving(mode);
      note(pid, withPort && port);
      const adapter = await found(port);
      assert.equal((await adapter.identify({ pidFile })).stoppable, true);
      assert.equal((await adapter.stopServer({ pidFile })).pid, pid);
    }
  });

  it("ensureRunning() describes the server it found, also when the adapter is pointed elsewhere meanwhile", async (t) => {
    const a = await serving("old");
    const b = await serving();
    note(b.pid, b.port);
    const adapter = createAdapter();
    // It looks at fixed ports, so the first of them leads to our server here.
    const { request } = http;
    let turned = false;
    t.mock.method(http, "request", (options, ...rest) => {
      const port = options.port === adapter.CANDIDATE_PORTS[0] ? a.port : options.port;
      if (options.path.startsWith("/instance-proof")) turned = true;
      return request({ ...options, port }, ...rest);
    });
    let ended = false;
    const running = adapter.ensureRunning({ pidFile }).finally(() => (ended = true));
    while (!turned && !ended && !t.signal.aborted) {
      adapter.configure({ port: b.port });
      await sleep(1);
    }
    const seen = await running;
    assert.equal(turned, true, "ensureRunning() never asked for a proof");
    assert.deepEqual([seen.commandeered, seen.port, seen.identity, seen.stoppable], [true, adapter.CANDIDATE_PORTS[0], "old", false]);
  });

  it("a PID file on this machine says nothing about a server on another one", async () => {
    const { pid, port } = await serving();
    process.env.ALPHACLAW_PID_FILE = pidFile;
    note(pid, port);
    const adapter = createAdapter();
    adapter.configure({ host: "alphaclaw.invalid", port });
    // Not even when the caller names the file.
    for (const options of [{}, { pidFile }]) {
      assert.equal((await adapter.stopServer({ graceMs: 100, ...options })).stopped, undefined);
      assert.equal((await adapter.identify(options)).stoppable, false);
    }
    assert.equal(alive(pid), true);
  });

  it("reports nothing where no AlphaClaw answers", async () => {
    const seen = await newAdapter(await freePort()).identify({ pidFile });
    assert.deepEqual([seen.ok, seen.stoppable], [false, false]);
  });
});
