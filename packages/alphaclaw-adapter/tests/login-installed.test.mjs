/** loginInstalled(): where a password stored on this machine may be sent. */
import "./clean-env.mjs";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, it } from "node:test";
import { createAdapter } from "../src/index.ts";
import { LOOPBACK_ADDRESS, PASSWORD, startFakeAlphaClaw } from "./fake-alphaclaw.mjs";

const NAMES = [
  "SETUP_PASSWORD",
  "ALPHACLAW_ROOT",
  "ALPHACLAW_ROOT_DIR",
  "ALPHACLAW_INSTALL_DIR",
  "ALPHACLAW_HOST",
  "ALPHACLAW_PORT",
];
const NOT_CONFIGURED = "SETUP_PASSWORD is not configured; password required";
const routes = { "GET /api/status": { gateway: "running" } };

let dir;
let saved;
let fakes = [];
beforeEach(() => {
  saved = NAMES.map((name) => [name, process.env[name]]);
  for (const name of NAMES) delete process.env[name];
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "ac-installed-"));
  process.env.ALPHACLAW_ROOT = path.join(dir, "checkout");
  process.env.ALPHACLAW_ROOT_DIR = path.join(dir, "data");
  fs.mkdirSync(path.join(dir, "checkout"));
  fs.mkdirSync(path.join(dir, "data"));
});
afterEach(async () => {
  for (const [name, value] of saved) {
    if (value === undefined) delete process.env[name];
    else process.env[name] = value;
  }
  await Promise.all(fakes.map((fake) => fake.close()));
  fakes = [];
  fs.rmSync(dir, { recursive: true, force: true });
});

async function server(host) {
  const fake = await startFakeAlphaClaw(routes, host);
  fakes.push(fake);
  return fake;
}
function adapterFor(port, host = "localhost") {
  const adapter = createAdapter();
  adapter.configure({ host, port });
  return adapter;
}
const writeEnv = (folder, port) =>
  fs.writeFileSync(
    path.join(dir, folder, ".env"),
    `SETUP_PASSWORD=${PASSWORD}\n${port === undefined ? "" : `PORT=${port}\n`}`
  );

/** Which addresses loginInstalled() tried, with the network cut off. */
async function attempt(adapter) {
  const tried = [];
  const request = http.request;
  http.request = ({ hostname, port, path: urlPath }) => {
    tried.push(`${hostname} ${port} ${urlPath}`);
    throw new Error("network is off in this test");
  };
  try {
    return { result: await adapter.loginInstalled(), tried };
  } finally {
    http.request = request;
  }
}
async function assertRefused(adapter) {
  const { result, tried } = await attempt(adapter);
  assert.equal(result.ok, false);
  assert.equal(result.authenticated, false);
  assert.match(result.error, /explicit password/);
  assert.ok(!result.error.includes(PASSWORD));
  assert.deepEqual(tried, []);
}

const VERSION = "1.2.3";
const newKey = () => crypto.randomBytes(32).toString("hex");
const routesOf = (fake) => fake.requests.map(({ route }) => route);
const LOGIN = "POST /api/auth/login";
const PROOF = "GET /instance-proof";

const writeRecord = (record) =>
  fs.writeFileSync(path.join(dir, "data", "alphaclaw-instance.json"), JSON.stringify(record));
const writeVersion = (version) =>
  fs.writeFileSync(path.join(dir, "checkout", "package.json"), JSON.stringify({ version }));

const ipv6Loopback = () =>
  Object.values(os.networkInterfaces())
    .flat()
    .find(({ internal, family }) => internal && family === "IPv6")?.address;

/** A running install, with the record it would have written. */
async function install(change = {}, host = LOOPBACK_ADDRESS) {
  const fake = await server(host);
  fake.key = newKey();
  writeEnv("data", fake.port);
  writeVersion(VERSION);
  writeRecord({
    key: fake.key,
    port: fake.port,
    version: VERSION,
    appDir: path.join(dir, "checkout"),
    ...change,
  });
  return fake;
}
async function assertNotSent(adapter, fake, reason, routes) {
  const result = await adapter.loginInstalled();
  assert.equal(result.ok, false);
  assert.match(result.error, reason);
  assert.match(result.error, /^The stored password is not for .*explicit password$/);
  assert.deepEqual(routesOf(fake), routes);
}

describe("loginInstalled() before the proof", { timeout: 20_000 }, () => {
  it("says so when no password is configured", async () => {
    await install();
    fs.rmSync(path.join(dir, "data", ".env"));
    const { result, tried } = await attempt(adapterFor(3000));
    assert.deepEqual(result, { ok: false, authenticated: false, error: NOT_CONFIGURED });
    assert.deepEqual(tried, []);
  });

  it("ignores a password in the checkout, which AlphaClaw does not read", async () => {
    writeEnv("checkout", 3000);
    assert.equal((await attempt(adapterFor(3000))).result.error, NOT_CONFIGURED);
  });

  it("asks nothing when no running AlphaClaw has left a record", async () => {
    const fake = await server();
    writeEnv("data", fake.port);
    await assertNotSent(adapterFor(fake.port), fake, /update or restart it/, []);
  });

  it("does not send it to another local AlphaClaw named by ALPHACLAW_PORT", async () => {
    const own = await install();
    const other = await server();
    process.env.ALPHACLAW_PORT = String(other.port);
    await assertRefused(adapterFor(other.port));
    process.env.SETUP_PASSWORD = PASSWORD;
    await assertRefused(adapterFor(other.port));
    assert.deepEqual([...own.requests, ...other.requests], []);
  });

  it("never sends a password from a file off this machine", async () => {
    const { port } = await install();
    process.env.ALPHACLAW_PORT = String(port);
    for (const host of ["alphaclaw.invalid", "127.example.invalid"]) {
      delete process.env.ALPHACLAW_HOST;
      await assertRefused(adapterFor(port, host));
      process.env.ALPHACLAW_HOST = host;
      await assertRefused(adapterFor(port, host));
    }
  });

  it("never sends one from the environment off this machine, also when that names the server", async () => {
    process.env.SETUP_PASSWORD = PASSWORD;
    process.env.ALPHACLAW_HOST = "alphaclaw.invalid";
    process.env.ALPHACLAW_PORT = "4100";
    await assertRefused(adapterFor(4100, "alphaclaw.invalid"));
  });

  it("asks for a proof on every address of this machine, whatever the record says", async (t) => {
    const lan = "192.0.2.7"; // an address for documentation: no real interface has it
    t.mock.method(os, "networkInterfaces", () => ({ lan: [{ address: lan, family: "IPv4", internal: false }] }));
    process.env.SETUP_PASSWORD = PASSWORD;
    process.env.ALPHACLAW_HOST = lan;
    process.env.ALPHACLAW_PORT = "4100";
    const { result, tried } = await attempt(adapterFor(4100, lan));
    assert.match(result.error, /update or restart it.*explicit password/);
    assert.deepEqual(tried, []);
  });
});

describe("loginInstalled() with a running AlphaClaw", { timeout: 20_000 }, () => {
  it("logs in after the proof, over the same connection", async () => {
    const fake = await install();
    const sockets = new Set();
    fake.onSocket = (socket) => sockets.add(socket);
    const adapter = adapterFor(fake.port);
    assert.deepEqual(await adapter.loginInstalled(), { ok: true, authenticated: true });
    assert.deepEqual(routesOf(fake), [PROOF, LOGIN]);
    assert.equal(sockets.size, 1);
    assert.equal((await adapter.status()).ok, true);
  });

  it("follows the running server when it was started on another port than the file says", async () => {
    const fake = await install();
    writeEnv("data", 3000);
    assert.equal((await adapterFor(fake.port).loginInstalled()).ok, true);
  });

  it("proves it for a password from the environment as well", async () => {
    const fake = await install();
    process.env.SETUP_PASSWORD = PASSWORD;
    assert.equal((await adapterFor(fake.port).loginInstalled()).ok, true);
    fake.key = newKey();
    fake.requests.length = 0;
    await assertNotSent(adapterFor(fake.port), fake, /another program or AlphaClaw install/, [PROOF]);
  });

  it("sends nothing to a second install on the recorded port", async () => {
    const fake = await install();
    fake.key = newKey();
    await assertNotSent(adapterFor(fake.port), fake, /another program or AlphaClaw install/, [PROOF]);
  });

  it("sends nothing to an older install that cannot prove itself", async () => {
    const fake = await install();
    fake.key = undefined;
    await assertNotSent(adapterFor(fake.port), fake, /another program or AlphaClaw install/, [PROOF]);
  });

  it("sends nothing to a program that passes the question on to the real server", async () => {
    const real = await install();
    const seen = [];
    const relay = http.createServer((req, res) => {
      seen.push(req.url.split("?")[0]);
      http.get({ host: LOOPBACK_ADDRESS, port: real.port, path: req.url }, (answer) => answer.pipe(res));
    });
    await new Promise((resolve) => relay.listen(0, LOOPBACK_ADDRESS, resolve));
    try {
      const { port } = relay.address();
      writeRecord({ key: real.key, port, version: VERSION, appDir: path.join(dir, "checkout") });
      const result = await adapterFor(port).loginInstalled();
      assert.match(result.error, /another program or AlphaClaw install/);
      assert.deepEqual(seen, ["/instance-proof"]);
    } finally {
      relay.close();
      relay.closeAllConnections();
    }
  });

  it("sends nothing over a new connection when the proved one is closed", async () => {
    const fake = await install();
    fake.closeAfterProof = true;
    const result = await adapterFor(fake.port).loginInstalled();
    assert.equal(result.ok, false);
    assert.ok(!routesOf(fake).includes(LOGIN));
  });

  it("asks nothing on another port than the recorded one", async () => {
    await install();
    const other = await server();
    await assertRefused(adapterFor(other.port));
  });

  it("refuses an install that runs from another folder", async () => {
    const other = path.join(dir, "other");
    fs.mkdirSync(other);
    const fake = await install({ appDir: other });
    await assertNotSent(adapterFor(fake.port), fake, /from another folder than ALPHACLAW_ROOT/, []);
  });

  it("finds the same folder through a link", async () => {
    const link = path.join(dir, "link");
    fs.symlinkSync(path.join(dir, "checkout"), link, "junction");
    const fake = await install({ appDir: link });
    assert.equal((await adapterFor(fake.port).loginInstalled()).ok, true);
  });

  it("asks for a restart when the version on disk is another one", async () => {
    const fake = await install();
    writeVersion("1.2.4");
    await assertNotSent(adapterFor(fake.port), fake, /updated after it started; restart it/, []);
  });

  it("refuses a damaged record", async () => {
    for (const change of [{ key: "short" }, { port: "3000" }, { appDir: undefined }]) {
      const fake = await install(change);
      await assertNotSent(adapterFor(fake.port), fake, /damaged/, []);
    }
  });

  it("proves it again before a renewal, and keeps a working login when a check refuses", async () => {
    const fake = await install();
    const adapter = adapterFor(fake.port);
    await adapter.loginInstalled();
    const { key } = fake;
    fake.key = newKey();
    assert.equal((await adapter.loginInstalled()).ok, false);
    assert.equal((await adapter.status()).ok, true);

    fake.session = "expired";
    fake.requests.length = 0;
    assert.equal((await adapter.status()).status, 401);
    assert.deepEqual(routesOf(fake), ["GET /api/status", PROOF]);
    fake.key = key;
    assert.equal((await adapter.status()).ok, true);
  });

  it("an explicit password needs no proof", async () => {
    const fake = await install();
    fake.key = newKey();
    assert.equal((await adapterFor(fake.port).login(PASSWORD)).ok, true);
    assert.deepEqual(routesOf(fake), [LOGIN]);
  });

  it("accepts a loopback address as well as the name", async () => {
    const fake = await install();
    assert.equal((await adapterFor(fake.port, LOOPBACK_ADDRESS).loginInstalled()).ok, true);
  });

  it("does not confuse a program on the same port of the IPv6 loopback address", async (t) => {
    const ipv6 = ipv6Loopback();
    if (!ipv6) return t.skip("no IPv6 loopback address here");
    const own = await install();
    const other = http.createServer((_req, res) => res.end('{"status":"healthy","gateway":"running"}'));
    const seen = [];
    other.on("request", ({ url }) => seen.push(url));
    await new Promise((resolve, reject) => {
      other.once("error", reject);
      other.listen(own.port, ipv6, resolve);
    });
    try {
      assert.equal((await adapterFor(own.port).loginInstalled()).ok, true);
      assert.deepEqual(seen, []);
    } finally {
      other.close();
      other.closeAllConnections();
    }
  });

  it("sends no password when the target changes during the check", async () => {
    const fake = await install();
    const other = await server();
    const adapter = adapterFor(fake.port);
    const gate = fake.hold(PROOF);
    const pending = adapter.loginInstalled();
    await gate.arrived;
    adapter.configure({ port: other.port });
    gate.release();
    const result = await pending;
    assert.equal(result.ok, false);
    assert.match(result.error, /superseded/);
    assert.deepEqual(routesOf(fake), [PROOF]);
    assert.equal(other.requests.length, 0);
  });

  it("makes a call that arrives meanwhile wait for the session", async () => {
    const fake = await install();
    const adapter = adapterFor(fake.port);
    const gate = fake.hold(PROOF);
    const login = adapter.loginInstalled();
    const status = adapter.status();
    await gate.arrived;
    gate.release();
    assert.equal((await login).ok, true);
    assert.equal((await status).ok, true);
  });

  it("ends when the server cuts its answer short", async () => {
    const { port, close } = await install();
    await close();
    const broken = http.createServer((_req, res) => {
      res.writeHead(200, { "Content-Length": 100 });
      res.write("{", () => res.destroy());
    });
    await new Promise((resolve) => broken.listen(port, LOOPBACK_ADDRESS, resolve));
    try {
      const result = await Promise.race([
        adapterFor(port).loginInstalled(),
        new Promise((resolve) => setTimeout(resolve, 3000, { error: "still waiting" })),
      ]);
      assert.match(result.error, /No AlphaClaw answers/);
    } finally {
      broken.close();
      broken.closeAllConnections();
    }
  });

  it("does not let an older login undo a newer one", async () => {
    const fake = await install();
    fs.writeFileSync(path.join(dir, "data", ".env"), "SETUP_PASSWORD=outdated\n");
    const adapter = adapterFor(fake.port);
    const gate = fake.hold(PROOF);
    const older = adapter.loginInstalled();
    await gate.arrived;
    writeEnv("data");
    const newer = adapter.loginInstalled();
    setTimeout(gate.release, 100);
    assert.deepEqual([(await older).ok, (await newer).ok], [false, true]);
    fake.session = "expired";
    assert.equal((await adapter.status()).ok, true); // the working password is still known
  });

  it("accepts the address that the running server recorded", async (t) => {
    const ipv6 = ipv6Loopback();
    if (!ipv6) return t.skip("no IPv6 loopback address here");
    const fake = await install({ address: ipv6 }, ipv6);
    assert.equal((await adapterFor(fake.port, ipv6).loginInstalled()).ok, true);
    fake.key = newKey();
    fake.requests.length = 0;
    await assertNotSent(adapterFor(fake.port, ipv6), fake, /another program or AlphaClaw install/, [PROOF]);
  });
});
