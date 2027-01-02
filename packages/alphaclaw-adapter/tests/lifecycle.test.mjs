/** Starting and stopping real child processes, several at a time. */
import "./clean-env.mjs";
import assert from "node:assert/strict";
import childProcess from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, it } from "node:test";
import { createAdapter } from "../src/index.ts";
import { LOOPBACK_ADDRESS, startFakeAlphaClaw } from "./fake-alphaclaw.mjs";

const SERVE = `require("node:http")
  .createServer((req, res) => res.end('{"gateway":"running"}'))
  .listen(Number(process.env.PORT), "${LOOPBACK_ADDRESS}");\n`;
/** Runs, but never listens. */
const HANG = "setInterval(() => {}, 1000);\n";

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const alive = (pid) => {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
};
async function end(pid) {
  if (!alive(pid)) return;
  process.kill(pid, "SIGKILL");
  while (alive(pid)) await sleep(20);
}

let dir;
let pids;
let savedPidFile;
beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "ac-life-"));
  pids = new Set();
  savedPidFile = process.env.ALPHACLAW_PID_FILE;
  delete process.env.ALPHACLAW_PID_FILE;
});
afterEach(async () => {
  for (const pid of pids) await end(pid);
  if (savedPidFile === undefined) delete process.env.ALPHACLAW_PID_FILE;
  else process.env.ALPHACLAW_PID_FILE = savedPidFile;
  // Windows lets go of a dead child's working folder a moment after the process is gone.
  for (let tries = 0; ; tries++) {
    try {
      fs.rmSync(dir, { recursive: true, force: true });
      break;
    } catch (error) {
      if (tries === 100) throw error;
      await sleep(50);
    }
  }
});

function checkout(name, script) {
  const root = path.join(dir, name);
  fs.mkdirSync(path.join(root, "bin"), { recursive: true });
  fs.writeFileSync(path.join(root, "bin", "alphaclaw.js"), script);
  return root;
}
async function freePort() {
  const server = http.createServer();
  await new Promise((resolve) => server.listen(0, LOOPBACK_ADDRESS, resolve));
  const { port } = server.address();
  await new Promise((resolve) => server.close(resolve));
  return port;
}
function newAdapter(port) {
  const adapter = createAdapter();
  adapter.configure({ host: "localhost", ...(port ? { port } : {}) });
  return adapter;
}
async function start(adapter, options) {
  const result = await adapter.startServer(options);
  if (result.pid) pids.add(result.pid);
  assert.equal(result.ok, true, result.error);
  return result;
}
/** A real server, started by its own adapter and answering. */
async function serving(pidFile) {
  const port = await freePort();
  const adapter = newAdapter(port);
  const alphaclawRoot = checkout("serve", SERVE);
  const { pid } = await start(adapter, { port, pidFile, alphaclawRoot });
  assert.equal((await adapter.waitForReady({ intervalMs: 20 })).ready, true);
  return { adapter, port, pid, alphaclawRoot };
}
/** A process that is nobody's AlphaClaw. */
function bystander() {
  const child = childProcess.spawn(process.execPath, ["-e", HANG], { stdio: "ignore" });
  pids.add(child.pid);
  return child.pid;
}
const record = (pid, port) => `${pid}\n${port}\n`;
const read = (file) => fs.readFileSync(file, "utf8");

describe("stopping", { timeout: 30_000 }, () => {
  it("records the PID and the port", async () => {
    const pidFile = path.join(dir, "server.pid");
    const { pid, port } = await serving(pidFile);
    assert.equal(read(pidFile), record(pid, port));
  });

  it("two adapters sharing a PID file each stop their own server", async () => {
    const pidFile = path.join(dir, "shared.pid");
    const a = await serving(pidFile);
    const b = await serving(pidFile);
    const result = await a.adapter.stopServer({ pidFile });
    assert.deepEqual([result.ok, result.stopped, result.pid], [true, true, a.pid]);
    assert.equal(alive(b.pid), true);
    assert.equal(read(pidFile), record(b.pid, b.port));
  });

  it("an explicitly named PID file of another server wins over the adapter's own", async () => {
    const a = await serving(path.join(dir, "a.pid"));
    const b = await serving(path.join(dir, "b.pid"));
    const result = await a.adapter.stopServer({ pidFile: path.join(dir, "b.pid") });
    assert.equal(result.pid, b.pid);
    assert.equal(alive(a.pid), true);
  });

  it("each server of one adapter can be stopped by its port", async () => {
    const alphaclawRoot = checkout("hang", HANG);
    const adapter = newAdapter();
    const ports = [await freePort(), await freePort()];
    const first = await start(adapter, { port: ports[0], alphaclawRoot });
    const second = await start(adapter, { port: ports[1], alphaclawRoot });
    assert.equal((await adapter.stopServer()).pid, second.pid);
    adapter.configure({ port: ports[0] });
    assert.equal((await adapter.stopServer()).pid, first.pid);
    assert.deepEqual([alive(first.pid), alive(second.pid)], [false, false]);
  });

  it("a new adapter stops a server through its PID file", async () => {
    const pidFile = path.join(dir, "server.pid");
    const { pid, port } = await serving(pidFile);
    const result = await newAdapter(port).stopServer({ pidFile });
    assert.deepEqual([result.stopped, result.pid], [true, pid]);
    assert.equal(fs.existsSync(pidFile), false);
  });

  it("leaves a server on another port alone", async () => {
    const pidFile = path.join(dir, "server.pid");
    process.env.ALPHACLAW_PID_FILE = pidFile;
    const { adapter, pid } = await serving(pidFile);
    const elsewhere = await freePort();
    adapter.configure({ port: elsewhere });
    for (const caller of [adapter, newAdapter(elsewhere)]) {
      const result = await caller.stopServer({ graceMs: 100 });
      assert.deepEqual([result.stopped, result.already], [undefined, true]);
    }
    assert.equal(alive(pid), true);
    assert.equal(fs.existsSync(pidFile), true);
  });

  it("refuses to signal a recorded PID when no AlphaClaw answers on its port", async () => {
    const pidFile = path.join(dir, "server.pid");
    const pid = bystander();
    const port = await freePort();
    fs.writeFileSync(pidFile, record(pid, port));
    const result = await newAdapter(port).stopServer({ pidFile, graceMs: 100 });
    assert.equal(result.ok, false);
    assert.ok(result.error.includes(String(pid)) && result.error.includes(String(port)), result.error);
    assert.equal(alive(pid), true);
  });

  it("removes the record of a server that is gone", async () => {
    const pidFile = path.join(dir, "server.pid");
    fs.writeFileSync(pidFile, record(999999999, await freePort()));
    const result = await newAdapter().stopServer({ pidFile });
    assert.deepEqual([result.ok, result.already], [true, true]);
    assert.equal(fs.existsSync(pidFile), false);
  });

  /**
   * Stop a server that is gone, while other processes write the shared file: one as it is first
   * moved or removed, and with `newest`, one more just after it has been moved away.
   */
  async function overtaken(t, { newest, noLinks } = {}) {
    const folder = path.join(dir, "shared");
    fs.mkdirSync(folder);
    const pidFile = path.join(folder, "server.pid");
    const port = await freePort();
    fs.writeFileSync(pidFile, record(999999999, port));
    let written = false;
    for (const name of ["rmSync", "renameSync"]) {
      const real = fs[name];
      t.mock.method(fs, name, (file, ...rest) => {
        if (file !== pidFile || written) return real(file, ...rest);
        written = true;
        fs.writeFileSync(pidFile, record(888888888, port));
        const done = real(file, ...rest);
        if (newest) fs.writeFileSync(pidFile, record(777777777, port));
        return done;
      });
    }
    if (noLinks) {
      t.mock.method(fs, "linkSync", () => {
        throw Object.assign(new Error("links are not supported"), { code: "ENOTSUP" });
      });
    }
    const result = await newAdapter().stopServer({ pidFile });
    assert.deepEqual([result.ok, written], [true, true]);
    assert.deepEqual(fs.readdirSync(folder), ["server.pid"]);
    assert.equal(read(pidFile), record(newest ? 777777777 : 888888888, port));
  }

  it("keeps the record that a successor writes while the old one is being removed", (t) => overtaken(t));

  it("puts that record back where links are not supported", (t) => overtaken(t, { noLinks: true }));

  for (const noLinks of [false, true]) {
    it(`does not replace a newer record with it (${noLinks ? "without" : "with"} links)`, (t) =>
      overtaken(t, { newest: true, noLinks }));
  }
});

describe("waiting and starting", { timeout: 30_000 }, () => {
  it("the exit of an old child is not blamed on a new one", async () => {
    const root = checkout("hang", HANG);
    const adapter = newAdapter();
    const first = await start(adapter, { port: await freePort(), alphaclawRoot: root });
    await start(adapter, { port: await freePort(), alphaclawRoot: root });
    await end(first.pid);
    await sleep(100);
    const result = await adapter.waitForReady({ timeoutMs: 300, intervalMs: 20 });
    assert.deepEqual([result.ready, result.error], [false, "timeout"]);
  });

  it("configure() does not redirect a wait that is under way", async () => {
    const other = await startFakeAlphaClaw();
    try {
      const adapter = newAdapter();
      const { pid } = await start(adapter, { port: await freePort(), alphaclawRoot: checkout("hang", HANG) });
      const waiting = adapter.waitForReady({ timeoutMs: 20_000, intervalMs: 20 });
      adapter.configure({ port: other.port });
      assert.equal(await Promise.race([waiting, sleep(300).then(() => "waiting")]), "waiting");
      await end(pid);
      const result = await waiting;
      assert.equal(result.ready, false);
      assert.match(result.error, /AlphaClaw stopped/);
    } finally {
      await other.close();
    }
  });

  it("concurrent starts on one port spawn once", async () => {
    const port = await freePort();
    const adapter = newAdapter();
    const options = { port, alphaclawRoot: checkout("hang", HANG) };
    const both = await Promise.all([start(adapter, options), start(adapter, options)]);
    assert.equal(both[1].pid, both[0].pid);
    assert.deepEqual(both.map(({ already }) => already), [undefined, true]);
  });

  it("a start during a stop waits for it, then starts again", async () => {
    const { adapter, port, pid, alphaclawRoot } = await serving(path.join(dir, "server.pid"));
    // Signal 0 does nothing, so the stop sits out its grace period before it forces the end.
    const stopping = adapter.stopServer({ pidFile: path.join(dir, "server.pid"), signal: 0, graceMs: 300 });
    const again = await start(adapter, { port, alphaclawRoot });
    assert.equal((await stopping).pid, pid);
    assert.equal(again.already, undefined);
    assert.notEqual(again.pid, pid);
  });

  it("a failed start does not block the next one, and configure() does not redirect a queued one", async () => {
    const other = await startFakeAlphaClaw();
    try {
      const adapter = newAdapter();
      const port = await freePort();
      const failed = adapter.startServer({ port: await freePort(), alphaclawRoot: path.join(dir, "missing") });
      const next = start(adapter, { port, alphaclawRoot: checkout("hang", HANG) });
      adapter.configure({ port: other.port });
      assert.equal((await failed).ok, false);
      const result = await next;
      assert.deepEqual([result.port, result.already], [port, undefined]);
    } finally {
      await other.close();
    }
  });
});
