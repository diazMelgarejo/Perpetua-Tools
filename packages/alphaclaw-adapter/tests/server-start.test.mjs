/** Finding, starting and stopping AlphaClaw when something is in the way. */
import "./clean-env.mjs";
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { after, afterEach, before, beforeEach, describe, it } from "node:test";
import { alphaclawDataDir, createAdapter, findSetupPassword } from "../src/index.ts";
import { LOOPBACK_ADDRESS, startFakeAlphaClaw } from "./fake-alphaclaw.mjs";

let dir;
beforeEach(() => (dir = fs.mkdtempSync(path.join(os.tmpdir(), "ac-start-"))));
afterEach(() => fs.rmSync(dir, { recursive: true, force: true }));

async function freePort() {
  const server = http.createServer();
  await new Promise((resolve) => server.listen(0, LOOPBACK_ADDRESS, resolve));
  const { port } = server.address();
  await new Promise((resolve) => server.close(resolve));
  return port;
}

describe("another program on the port", () => {
  let other;
  let port;
  before(async () => {
    other = http.createServer((_req, res) => res.end('{"ok":true}'));
    await new Promise((resolve) => other.listen(0, LOOPBACK_ADDRESS, resolve));
    ({ port } = other.address());
  });
  after(() => other.close());

  it("is not mistaken for AlphaClaw", async () => {
    const alphaclaw = await startFakeAlphaClaw();
    try {
      const adapter = createAdapter();
      assert.equal((await adapter.discoverPort("localhost", [port])).found, false);
      const found = await adapter.discoverPort("localhost", [port, alphaclaw.port]);
      assert.equal(found.port, alphaclaw.port);
    } finally {
      await alphaclaw.close();
    }
  });

  it("startServer() names the conflict instead of reusing it", async () => {
    const result = await createAdapter().startServer({ port, alphaclawRoot: dir });
    assert.equal(result.ok, false);
    assert.match(result.error, /in use by another program/);
  });

  it("stopServer() has nothing to stop", async () => {
    const adapter = createAdapter();
    adapter.configure({ port });
    const result = await adapter.stopServer({ pidFile: path.join(dir, "none.pid") });
    assert.deepEqual([result.ok, result.already], [true, true]);
  });
});

describe("startServer()", () => {
  it("refuses the OpenClaw gateway's port", async () => {
    const result = await createAdapter().startServer({ port: 18789, alphaclawRoot: dir });
    assert.equal(result.ok, false);
    assert.match(result.error, /reserved/);
  });

  it("returns an error when the checkout does not exist", async () => {
    const result = await createAdapter().startServer({
      port: await freePort(),
      alphaclawRoot: path.join(dir, "missing"),
      pidFile: path.join(dir, "server.pid"),
    });
    assert.equal(result.ok, false);
    assert.match(result.error, /ENOENT/);
  });

  it("waitForReady() reports a server that stops at once, without waiting for the timeout", async () => {
    fs.mkdirSync(path.join(dir, "bin"));
    fs.writeFileSync(path.join(dir, "bin", "alphaclaw.js"), "process.exit(1);\n");
    const adapter = createAdapter();
    const started = await adapter.startServer({ port: await freePort(), alphaclawRoot: dir });
    assert.equal(started.ok, true);
    const { ready, elapsed, error } = await adapter.waitForReady({ timeoutMs: 20_000, intervalMs: 50 });
    assert.equal(ready, false);
    assert.match(error, /exit code 1.*SETUP_PASSWORD/);
    assert.ok(elapsed < 15_000, `took ${elapsed} ms`);
  });

  it("waitForReady() does not blame a stopped server for another host on the same port", async () => {
    fs.mkdirSync(path.join(dir, "bin"));
    fs.writeFileSync(path.join(dir, "bin", "alphaclaw.js"), "process.exit(1);\n");
    const adapter = createAdapter();
    const port = await freePort();
    await adapter.startServer({ port, alphaclawRoot: dir });
    assert.match((await adapter.waitForReady({ timeoutMs: 20_000, intervalMs: 50 })).error, /exit code 1/);
    adapter.configure({ host: "alphaclaw.invalid", port });
    assert.equal((await adapter.waitForReady({ timeoutMs: 300, intervalMs: 50 })).error, "timeout");
  });
});

it("stopServer() ignores a PID file written before the last boot", async () => {
  const pidFile = path.join(dir, "server.pid");
  fs.writeFileSync(pidFile, String(process.pid));
  const beforeBoot = new Date(Date.now() - os.uptime() * 1000 - 60_000);
  fs.utimesSync(pidFile, beforeBoot, beforeBoot);
  const adapter = createAdapter();
  adapter.configure({ port: await freePort() });
  // Signal 0 only asks whether the process exists, so a regression cannot stop the test run.
  const result = await adapter.stopServer({ pidFile, signal: 0, graceMs: 0 });
  assert.deepEqual([result.already, result.pid], [true, undefined]);
});

describe("AlphaClaw's folders and password", () => {
  const NAMES = ["SETUP_PASSWORD", "ALPHACLAW_ROOT", "ALPHACLAW_ROOT_DIR", "ALPHACLAW_INSTALL_DIR"];
  let saved;
  beforeEach(() => {
    saved = NAMES.map((name) => [name, process.env[name]]);
    for (const name of NAMES) delete process.env[name];
    for (const name of ["checkout", "data"]) fs.mkdirSync(path.join(dir, name));
    process.env.ALPHACLAW_ROOT = path.join(dir, "checkout");
    process.env.ALPHACLAW_ROOT_DIR = path.join(dir, "data");
  });
  afterEach(() => {
    for (const [name, value] of saved) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
  });
  const writeEnv = (folder, text) => fs.writeFileSync(path.join(dir, folder, ".env"), text);

  it("the password comes from the environment, then the data folder, and never from the checkout", () => {
    writeEnv("checkout", "SETUP_PASSWORD=from-checkout\n");
    assert.equal(findSetupPassword(), undefined);
    writeEnv("data", "OTHER=1\r\nSETUP_PASSWORD=from-data\r\n");
    assert.equal(findSetupPassword(), "from-data");
    process.env.SETUP_PASSWORD = "from-environment";
    assert.equal(findSetupPassword(), "from-environment");
  });

  it("an empty password does not borrow the next line", () => {
    writeEnv("data", "SETUP_PASSWORD=\nOTHER=1\n");
    assert.equal(findSetupPassword(), undefined);
  });

  it("the data folder follows AlphaClaw's own order", () => {
    process.env.ALPHACLAW_INSTALL_DIR = path.join(dir, "install");
    assert.equal(alphaclawDataDir(), path.join(dir, "data"));
    delete process.env.ALPHACLAW_ROOT_DIR;
    assert.equal(alphaclawDataDir(), path.join(dir, "install"));
    delete process.env.ALPHACLAW_INSTALL_DIR;
    assert.equal(alphaclawDataDir(), path.join(os.homedir(), ".alphaclaw"));
  });
});
