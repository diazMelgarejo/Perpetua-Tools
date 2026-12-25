/** loginInstalled(): where a password stored on this machine may be sent. */
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, it } from "node:test";
import { createAdapter } from "../src/index.ts";
import { PASSWORD, startFakeAlphaClaw } from "./fake-alphaclaw.mjs";

const NAMES = [
  "SETUP_PASSWORD",
  "ALPHACLAW_ROOT",
  "ALPHACLAW_ROOT_DIR",
  "ALPHACLAW_INSTALL_DIR",
  "ALPHACLAW_HOST",
  "ALPHACLAW_PORT",
];
const LOOPBACK_ADDRESS = Object.values(os.networkInterfaces())
  .flat()
  .find(({ internal, family }) => internal && family === "IPv4").address;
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

describe("loginInstalled()", { timeout: 20_000 }, () => {
  it("says so when no password is configured", async () => {
    const { result, tried } = await attempt(adapterFor(3000));
    assert.deepEqual(result, { ok: false, authenticated: false, error: NOT_CONFIGURED });
    assert.deepEqual(tried, []);
  });

  it("logs in on the PORT of the .env file that holds the password", async () => {
    const fake = await server();
    writeEnv("data", fake.port);
    const adapter = adapterFor(fake.port);
    assert.deepEqual(await adapter.loginInstalled(), { ok: true, authenticated: true });
    assert.equal((await adapter.status()).ok, true);
  });

  it("accepts a loopback address as well as the name", async () => {
    const fake = await server(LOOPBACK_ADDRESS);
    writeEnv("checkout", fake.port);
    assert.equal((await adapterFor(fake.port, LOOPBACK_ADDRESS).loginInstalled()).ok, true);
  });

  it("uses port 3000 when the file names none", async () => {
    writeEnv("data");
    assert.deepEqual((await attempt(adapterFor(3000))).tried, ["localhost 3000 /health"]);
    await assertRefused(adapterFor(3001));
  });

  it("refuses another port than the file's", async () => {
    writeEnv("data", 4100);
    await assertRefused(adapterFor(3000));
    await assertRefused(adapterFor(4101));
  });

  it("never sends a password from a file off this machine", async () => {
    writeEnv("data", 4100);
    for (const host of ["alphaclaw.invalid", "127.example.invalid"]) {
      delete process.env.ALPHACLAW_HOST;
      await assertRefused(adapterFor(4100, host));
      process.env.ALPHACLAW_HOST = host;
      await assertRefused(adapterFor(4100, host));
    }
  });

  it("sends an environment password to port 3000 on loopback only, unless a target is named", async () => {
    process.env.SETUP_PASSWORD = PASSWORD;
    assert.deepEqual((await attempt(adapterFor(3000))).tried, ["localhost 3000 /health"]);
    await assertRefused(adapterFor(4100));
    await assertRefused(adapterFor(3000, "alphaclaw.invalid"));
  });

  it("sends it to the server named by ALPHACLAW_HOST and ALPHACLAW_PORT", async () => {
    process.env.SETUP_PASSWORD = PASSWORD;
    process.env.ALPHACLAW_HOST = "alphaclaw.invalid";
    const { tried } = await attempt(adapterFor(3000, "alphaclaw.invalid"));
    assert.deepEqual(tried, ["alphaclaw.invalid 3000 /health"]);
    await assertRefused(adapterFor(4100, "alphaclaw.invalid"));

    delete process.env.ALPHACLAW_HOST;
    const fake = await server();
    process.env.ALPHACLAW_PORT = String(fake.port);
    assert.equal((await adapterFor(fake.port).loginInstalled()).ok, true);
    await assertRefused(adapterFor(3000));
  });

  it("prefers ALPHACLAW_PORT to the port in the file", async () => {
    writeEnv("data", 4100);
    process.env.ALPHACLAW_PORT = "4200";
    assert.deepEqual((await attempt(adapterFor(4200))).tried, ["localhost 4200 /health"]);
    await assertRefused(adapterFor(4100));
  });

  it("sends nothing to a program whose /health is not AlphaClaw's", async () => {
    const seen = [];
    const imposter = http.createServer((req, res) => {
      seen.push(req.url);
      res.end('{"ok":true}');
    });
    await new Promise((resolve) => imposter.listen(0, "localhost", resolve));
    try {
      const { port } = imposter.address();
      writeEnv("data", port);
      const result = await adapterFor(port).loginInstalled();
      assert.equal(result.ok, false);
      assert.match(result.error, /AlphaClaw/);
      assert.deepEqual(seen, ["/health"]);
    } finally {
      imposter.close();
      imposter.closeAllConnections();
    }
  });

  it("sends no password when the target changes during the health check", async () => {
    const fake = await server();
    const other = await server();
    writeEnv("data", fake.port);
    const adapter = adapterFor(fake.port);
    const gate = fake.hold("GET /health");
    const pending = adapter.loginInstalled();
    await gate.arrived;
    adapter.configure({ port: other.port });
    gate.release();
    const result = await pending;
    assert.equal(result.ok, false);
    assert.match(result.error, /superseded/);
    assert.deepEqual(fake.requests.map(({ route }) => route), ["GET /health"]);
    assert.equal(other.requests.length, 0);
  });

  it("makes a call that arrives meanwhile wait for the session", async () => {
    const fake = await server();
    writeEnv("data", fake.port);
    const adapter = adapterFor(fake.port);
    const gate = fake.hold("GET /health");
    const login = adapter.loginInstalled();
    const status = adapter.status();
    await gate.arrived;
    gate.release();
    assert.equal((await login).ok, true);
    assert.equal((await status).ok, true);
  });
});
