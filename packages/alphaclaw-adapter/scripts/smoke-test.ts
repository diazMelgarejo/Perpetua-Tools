#!/usr/bin/env node
/**
 * Gate 1 smoke test: calls the adapter against a running AlphaClaw and prints PASS or FAIL.
 *
 *   node packages/alphaclaw-adapter/scripts/smoke-test.ts
 *
 * The password comes from SETUP_PASSWORD or AlphaClaw's .env file. It is never printed, and is
 * sent only where loginInstalled() allows. Without one, only the public calls are checked.
 * SMOKE_DESTRUCTIVE=1 also restarts the gateway and runs a watchdog repair. Exits with 1 if
 * anything failed.
 */
import adapter, { findSetupPassword, type ApiResult } from "../src/index.ts";

type Outcome = "PASS" | "FAIL" | "SKIP";
const counts: Record<Outcome, number> = { PASS: 0, FAIL: 0, SKIP: 0 };

function report(outcome: Outcome, name: string, detail = ""): void {
  counts[outcome]++;
  console.log(`  ${outcome}  ${name.padEnd(28)} ${detail}`);
}

/** Run one call. Only its status or error is printed, never what it returned. */
async function check(name: string, call: () => Promise<ApiResult>): Promise<boolean> {
  const { ok, status, error } = await call().catch((reason) => ({ ok: false, status: undefined, error: String(reason) }));
  report(ok ? "PASS" : "FAIL", name, ok ? "" : (error ?? `HTTP ${status}`));
  return ok;
}

const { found, port } = await adapter.discoverPort();
if (!found) {
  console.error("AlphaClaw was not found. Start it first: node bin/alphaclaw.js start (in the AlphaClaw repo)");
  process.exit(1);
}
console.log(`AlphaClaw found on port ${port}\n`);

await check("health()", adapter.health);
await check("authStatus()", adapter.authStatus);

if (!findSetupPassword()) {
  report("SKIP", "calls that need a login", "SETUP_PASSWORD is not configured");
} else if (await check("loginInstalled()", adapter.loginInstalled)) {
  await check("onboardStatus()", adapter.onboardStatus);
  await check("status()", adapter.status);
  await check("gatewayStatus()", adapter.gatewayStatus);
  await check("gatewayDashboard()", adapter.gatewayDashboard);
  await check("restartStatus()", adapter.restartStatus);
  await check("version()", async () => {
    const result = await adapter.version();
    return result.version ? result : { ok: false, error: "no currentVersion in the answer" };
  });
  await check("getModels()", adapter.getModels);
  await check("getModelsConfig()", adapter.getModelsConfig);
  await check("getEnv()", adapter.getEnv);
  await check("watchdogStatus()", adapter.watchdogStatus);
  await check("watchdogLogs()", () => adapter.watchdogLogs(10));
  await check("watchdogEvents()", adapter.watchdogEvents);

  if (process.env.SMOKE_DESTRUCTIVE === "1") {
    await check("restartGateway()", adapter.restartGateway);
    await check("watchdogRepair()", adapter.watchdogRepair);
  } else {
    report("SKIP", "restart and repair", "set SMOKE_DESTRUCTIVE=1 to run them");
  }
  await check("logout()", adapter.logout);
}

console.log(`\n${counts.PASS} passed, ${counts.FAIL} failed, ${counts.SKIP} skipped`);
process.exit(counts.FAIL > 0 ? 1 : 0);
