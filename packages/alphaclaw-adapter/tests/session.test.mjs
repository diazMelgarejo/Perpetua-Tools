/** Answers that arrive late, and logins that overlap. Gates fix the order of events. */
import "./clean-env.mjs";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import http from "node:http";
import { afterEach, describe, it } from "node:test";
import { createAdapter } from "../src/index.ts";
import { LOOPBACK_ADDRESS, PASSWORD, proofFor, startFakeAlphaClaw, writeInstall } from "./fake-alphaclaw.mjs";

const LOGIN = "POST /api/auth/login";
const STATUS = "GET /api/status";
const routes = { [STATUS]: { gateway: "running" } };

let fakes = [];
afterEach(async () => {
  await Promise.all(fakes.map((fake) => fake.close()));
  fakes = [];
});
async function server(port) {
  const fake = await startFakeAlphaClaw(routes, LOOPBACK_ADDRESS, port);
  fakes.push(fake);
  return fake;
}
async function connect({ login = true, proves = true } = {}) {
  const fake = await server();
  if (proves) fake.prove();
  const adapter = createAdapter();
  adapter.configure({ host: "localhost", port: fake.port });
  if (login) assert.equal((await adapter.login(PASSWORD)).ok, true);
  return { fake, adapter };
}
const countOf = (fake, route) => fake.requests.filter((request) => request.route === route).length;
const assertSuperseded = (result) => {
  assert.equal(result.ok, false);
  assert.equal(result.authenticated, false);
  assert.match(result.error, /superseded/);
};

describe("a login that was overtaken", { timeout: 20_000 }, () => {
  for (const [name, overtake] of [
    ["logout()", (adapter) => adapter.logout()],
    ["another login()", (adapter) => adapter.login(PASSWORD)],
  ]) {
    it(`by ${name} authenticates nothing`, async () => {
      const { fake, adapter } = await connect({ login: false });
      const gate = fake.hold(LOGIN);
      const late = adapter.login(PASSWORD);
      await gate.arrived;
      await overtake(adapter);
      gate.release();
      assertSuperseded(await late);
    });
  }

  it("by logout() leaves no cookie behind, also for a call that was waiting", async () => {
    const { fake, adapter } = await connect({ login: false });
    const gate = fake.hold(LOGIN);
    const late = adapter.login(PASSWORD);
    const waiting = adapter.status();
    await gate.arrived;
    await adapter.logout();
    gate.release();
    await late;
    assert.equal((await waiting).status, 401);
    assert.equal((await adapter.status()).status, 401);
    assert.ok(fake.requests.filter(({ route }) => route === STATUS).every(({ cookie }) => !cookie));
  });

  it("by configure() sends nothing of the old server to the new one", async () => {
    const { fake, adapter } = await connect({ login: false });
    const other = await server();
    const gate = fake.hold(LOGIN);
    const late = adapter.login(PASSWORD);
    await gate.arrived;
    adapter.configure({ port: other.port });
    gate.release();
    assertSuperseded(await late);
    assert.equal((await adapter.status()).status, 401);
    assert.deepEqual(other.requests.map(({ route, cookie }) => [route, cookie]), [[STATUS, undefined]]);
  });
});

describe("renewing a session", { timeout: 20_000 }, () => {
  const PROOF = "GET /instance-proof";
  const routesOf = (fake) => fake.requests.map(({ route }) => route);

  for (const [name, route, send] of [
    ["a read", STATUS, (adapter) => adapter.status()],
    ["a change", "POST /api/gateway/restart", (adapter) => adapter.restartGateway()],
  ]) {
    it(`gives a server that took over the port no password on ${name}`, async () => {
      const { fake, adapter } = await connect();
      await fake.close();
      await new Promise((resolve) => setTimeout(resolve, 50)); // the pooled connection ends
      const other = await server(fake.port);
      assert.equal((await send(adapter)).status, 401);
      assert.ok(!routesOf(other).includes(LOGIN));
      assert.equal(routesOf(other)[0], route);
    });
  }

  it("asks a server for its proof first, then retries the read", async () => {
    const { fake, adapter } = await connect();
    fake.session = "setup_token=expired";
    assert.equal((await adapter.status()).ok, true);
    assert.deepEqual(routesOf(fake), [LOGIN, STATUS, PROOF, LOGIN, STATUS]);
  });

  it("does not renew with a server that cannot prove itself", async () => {
    const { fake, adapter } = await connect({ proves: false });
    fake.session = "setup_token=expired";
    assert.equal((await adapter.status()).status, 401);
    assert.equal(countOf(fake, LOGIN), 1);
    assert.equal(countOf(fake, STATUS), 1);
  });

  it("takes no cookie from a proof that it refuses", async () => {
    const { fake, adapter } = await connect();
    const cookie = fake.session;
    fake.session = "setup_token=expired";
    fake.key = crypto.randomBytes(32).toString("hex");
    fake.cookieWithProof = "setup_token=planted";
    await adapter.status();
    await adapter.status();
    assert.deepEqual(
      fake.requests.filter(({ route }) => route === STATUS).map((request) => request.cookie),
      [cookie, cookie]
    );
  });

  it("a late 401 is not replayed on the server the caller moved to", async () => {
    const { fake, adapter } = await connect();
    const other = await server();
    fake.session = "setup_token=expired";
    const gate = fake.hold(STATUS);
    const late = adapter.status();
    await gate.arrived;
    adapter.configure({ port: other.port });
    await adapter.login(PASSWORD);
    gate.release();
    assert.equal((await late).status, 401);
    assert.equal(countOf(other, STATUS), 0);
    assert.equal(countOf(other, LOGIN), 1);
    assert.equal(countOf(fake, LOGIN), 1);
  });

  it("a renewal that outlives a server switch replays nothing", async () => {
    const { fake, adapter } = await connect();
    const other = await server();
    fake.session = "setup_token=expired";
    const gate = fake.hold(LOGIN);
    const late = adapter.status();
    await gate.arrived;
    adapter.configure({ port: other.port });
    gate.release();
    assert.equal((await late).status, 401);
    assert.equal(other.requests.length, 0);
    assert.equal(countOf(fake, STATUS), 1);
  });

  it("logout() during a renewal ends the session for good", async () => {
    const { fake, adapter } = await connect();
    fake.session = "setup_token=expired";
    const gate = fake.hold(LOGIN);
    const late = adapter.status();
    await gate.arrived;
    await adapter.logout();
    gate.release();
    assert.equal((await late).status, 401);
    assert.equal((await adapter.status()).status, 401);
    assert.equal(fake.requests.at(-1).cookie, undefined);
    assert.equal(countOf(fake, LOGIN), 2);
  });

  it("parallel 401s share one login", async () => {
    const { fake, adapter } = await connect();
    fake.session = "setup_token=expired";
    const gate = fake.hold(LOGIN);
    const calls = [adapter.status(), adapter.status(), adapter.status()];
    await gate.arrived;
    gate.release();
    assert.deepEqual((await Promise.all(calls)).map(({ ok }) => ok), [true, true, true]);
    assert.equal(countOf(fake, LOGIN), 2);
  });

  it("a call made during a login waits for it", async () => {
    const { fake, adapter } = await connect({ login: false });
    const gate = fake.hold(LOGIN);
    const login = adapter.login(PASSWORD);
    const status = adapter.status();
    await gate.arrived;
    gate.release();
    assert.equal((await login).ok, true);
    assert.equal((await status).ok, true);
    assert.equal(countOf(fake, STATUS), 1);
  });

  it("a dropped connection keeps the password", async () => {
    const { fake, adapter } = await connect();
    fake.session = "setup_token=expired";
    const gate = fake.hold(LOGIN);
    const first = adapter.status();
    await gate.arrived;
    gate.release("drop");
    assert.equal((await first).status, 401);
    assert.equal((await adapter.status()).ok, true);
    assert.equal(countOf(fake, LOGIN), 3);
  });
});

it("a cookie sent with a 401 does not stand in for a new login", async () => {
  let logins = 0;
  const key = crypto.randomBytes(32).toString("hex");
  const server = http.createServer((req, res) => {
    if (req.url.startsWith("/instance-proof")) {
      res.writeHead(200, { "Content-Type": "application/json" });
      return res.end(JSON.stringify({ proof: proofFor(key, req.url, req.socket) }));
    }
    if (req.url === "/api/auth/login") {
      res.writeHead(200, { "Content-Type": "application/json", "Set-Cookie": `sid=${++logins}` });
    } else if (req.headers.cookie === "sid=2") {
      res.writeHead(200, { "Content-Type": "application/json" });
    } else {
      res.writeHead(401, { "Content-Type": "application/json", "Set-Cookie": "sid=" });
    }
    res.end("{}");
  });
  await new Promise((resolve) => server.listen(0, LOOPBACK_ADDRESS, resolve));
  const forget = writeInstall(key, server.address().port);
  try {
    const adapter = createAdapter();
    adapter.configure({ host: "localhost", port: server.address().port });
    await adapter.login("test-password");
    assert.equal((await adapter.status()).status, 200);
    assert.equal(logins, 2);
  } finally {
    forget();
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
  }
});
