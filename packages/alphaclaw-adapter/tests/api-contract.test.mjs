/** The adapter against AlphaClaw's real payload shapes, session rules and secrets. */
import "./clean-env.mjs";
import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";
import { REDACTED, createAdapter, redact } from "../src/index.ts";
import { PASSWORD, startFakeAlphaClaw } from "./fake-alphaclaw.mjs";

let fake;
afterEach(() => fake?.close());

async function connect(routes, { login = true } = {}) {
  fake = await startFakeAlphaClaw(routes);
  const adapter = createAdapter();
  adapter.configure({ port: fake.port });
  if (login) assert.equal((await adapter.login(PASSWORD)).ok, true);
  return adapter;
}
const countOf = (route) => fake.requests.filter((request) => request.route === route).length;

describe("secrets", () => {
  it("getEnv() maps names to values and hides every secret that is set", async () => {
    const vars = [
      { key: "OPENAI_API_KEY", value: "secret-one", label: "OpenAI" },
      { key: "GITHUB_TOKEN", value: "secret-two" },
      { key: "SLACK_BOT_TOKEN", value: "" },
      { key: "TZ", value: "UTC" },
    ];
    const adapter = await connect({ "GET /api/env": { vars, reservedKeys: ["PORT"], restartRequired: false } });
    const result = await adapter.getEnv();
    assert.deepEqual(result.env, {
      OPENAI_API_KEY: REDACTED,
      GITHUB_TOKEN: REDACTED,
      SLACK_BOT_TOKEN: "",
      TZ: "UTC",
    });
    assert.doesNotMatch(JSON.stringify(result), /secret-/);
  });

  it("getModelsConfig() hides stored provider credentials", async () => {
    const config = {
      ok: true,
      primary: "openai/some-model",
      authProfiles: [{ id: "openai:default", key: "secret-one" }],
    };
    const adapter = await connect({ "GET /api/models/config": config });
    const result = await adapter.getModelsConfig();
    assert.equal(result.config.primary, "openai/some-model");
    assert.doesNotMatch(JSON.stringify(result), /secret-one/);
  });

  it("redact() works at any depth and keeps arrays as arrays", () => {
    const value = redact({ list: [{ name: "a", apiKey: "x" }], nested: { password: "y", port: 1 } });
    assert.deepEqual(value, {
      list: [{ name: "a", apiKey: REDACTED }],
      nested: { password: REDACTED, port: 1 },
    });
  });
});

describe("putEnv()", () => {
  const vars = [{ key: "TZ", value: "UTC" }];

  it("sends the list AlphaClaw expects, from either accepted form", async () => {
    const adapter = await connect({ "PUT /api/env": { ok: true } });
    assert.equal((await adapter.putEnv(vars)).ok, true);
    assert.equal((await adapter.putEnv({ vars })).ok, true);
    const bodies = fake.requests.filter(({ route }) => route === "PUT /api/env").map(({ body }) => body);
    assert.deepEqual(bodies, [{ vars }, { vars }]);
  });

  it("refuses a name-to-value map and redacted values without sending anything", async () => {
    const adapter = await connect({ "PUT /api/env": { ok: true } });
    assert.equal((await adapter.putEnv({ TZ: "UTC" })).ok, false);
    const redacted = await adapter.putEnv([...vars, { key: "API_KEY", value: REDACTED }]);
    assert.equal(redacted.ok, false);
    assert.match(redacted.error, /API_KEY/);
    assert.equal(countOf("PUT /api/env"), 0);
  });
});

describe("putModelsConfig()", () => {
  const ROUTE = "PUT /api/models/config";

  it("sends a configuration without redacted values as it is", async () => {
    const adapter = await connect({ [ROUTE]: { ok: true } });
    const profiles = [{ id: "openai:default", type: "api_key", provider: "openai", key: "new" }];
    const config = { primary: "openai/some-model", profiles };
    assert.equal((await adapter.putModelsConfig(config)).ok, true);
    assert.deepEqual(fake.requests.at(-1).body, config);
  });

  it("refuses what getModelsConfig() redacted, at any depth, without sending anything", async () => {
    const config = { primary: "openai/some-model", authProfiles: [{ key: "secret-one" }] };
    const adapter = await connect({ "GET /api/models/config": config, [ROUTE]: { ok: true } });
    const read = (await adapter.getModelsConfig()).config;
    for (const changed of [{ ...read, primary: "other" }, { profiles: [{ key: REDACTED }] }]) {
      const result = await adapter.putModelsConfig(changed);
      assert.equal(result.ok, false);
      assert.match(result.error, /redacted values for: (authProfiles|profiles\.0\.key)$/);
    }
    assert.equal(countOf(ROUTE), 0);
  });
});

describe("payload fields", () => {
  it("version() reports AlphaClaw's currentVersion", async () => {
    const adapter = await connect({ "GET /api/alphaclaw/version": { ok: true, currentVersion: "1.2.3" } });
    assert.equal((await adapter.version()).version, "1.2.3");
  });

  it("authStatus() reports authEnabled", async () => {
    const adapter = await connect({}, { login: false });
    assert.deepEqual(await adapter.authStatus(), { ok: true, authEnabled: true });
  });

  it("onboardStatus() sends the session cookie", async () => {
    const adapter = await connect({ "GET /api/onboard/status": { onboarded: true } });
    assert.equal((await adapter.onboardStatus()).onboarded, true);
  });

  it("watchdogEvents() returns the list, not its wrapper", async () => {
    const adapter = await connect({ "GET /api/watchdog/events": { ok: true, events: [{ id: 1 }] } });
    assert.deepEqual((await adapter.watchdogEvents()).events, [{ id: 1 }]);
  });

  it("watchdogLogs() returns no more lines than asked for", async () => {
    const log = Array.from({ length: 30 }, (_, index) => `line ${index}`).join("\n");
    const adapter = await connect({ "GET /api/watchdog/logs": `${log}\n` });
    assert.equal((await adapter.watchdogLogs(2)).logs, "line 28\nline 29");
  });
});

describe("sessions", () => {
  const routes = { "GET /api/status": { gateway: "running" } };

  it("an expired session is renewed once and the call retried", async () => {
    const adapter = await connect(routes);
    fake.prove();
    fake.session = "setup_token=expired";
    assert.equal((await adapter.status()).ok, true);
    assert.equal(countOf("POST /api/auth/login"), 2);
  });

  it("a change is not repeated after the renewal: another server may have taken over the address", async () => {
    const route = "PUT /api/env";
    const adapter = await connect({ [route]: { ok: true } });
    fake.prove();
    fake.session = "setup_token=expired";
    const vars = [{ key: "TZ", value: "UTC" }];
    const result = await adapter.putEnv(vars);
    assert.deepEqual([result.ok, result.status], [false, 401]);
    assert.match(result.error, /session was renewed/);
    assert.equal(countOf(route), 1);
    assert.equal((await adapter.putEnv(vars)).ok, true); // the session is ready for the caller's decision
    assert.equal(countOf("POST /api/auth/login"), 2);
  });

  it("a password that no longer works is tried only once", async () => {
    const adapter = await connect(routes);
    fake.prove();
    fake.session = null;
    fake.password = "changed";
    assert.equal((await adapter.status()).status, 401);
    assert.equal((await adapter.status()).status, 401);
    assert.equal(countOf("POST /api/auth/login"), 2);
  });

  it("logout() ends the session for good", async () => {
    const adapter = await connect(routes);
    await adapter.logout();
    assert.equal((await adapter.status()).status, 401);
    assert.equal(countOf("POST /api/auth/login"), 1);
  });

  it("a session is never sent to another server", async () => {
    const adapter = await connect(routes);
    const other = await startFakeAlphaClaw(routes);
    try {
      adapter.configure({ port: other.port });
      assert.equal((await adapter.status()).status, 401);
      assert.deepEqual(other.requests.map(({ route }) => route), ["GET /api/status"]);
    } finally {
      await other.close();
    }
  });
});
