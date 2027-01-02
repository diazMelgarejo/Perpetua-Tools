/** The MCP server through a real MCP client, with AlphaClaw's folders in a temporary place. */
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { after, afterEach, before, beforeEach, describe, it } from "node:test";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import adapter from "../../alphaclaw-adapter/src/index.ts";
import { PASSWORD, startFakeAlphaClaw } from "../../alphaclaw-adapter/tests/fake-alphaclaw.mjs";
import { createServer, providersIn } from "../src/index.ts";
import { runScript } from "../src/scripts.ts";

const NAMES = [
  "ALPHACLAW_ROOT",
  "ALPHACLAW_ROOT_DIR",
  "ALPHACLAW_INSTALL_DIR",
  "ALPHACLAW_MCP_PROFILE",
  "ALPHACLAW_MCP_ENABLE_PROCESS_TOOLS",
  "ALPHACLAW_MCP_ENABLE_MUTATING_TOOLS",
  "SETUP_PASSWORD",
  "MCP_APPROVED_ROOTS",
  "PERPETUA_TOOLS_ROOT",
  "ORAMA_SYSTEM_ROOT",
  "OPENCLAW_ROOT",
  "ALPHACLAW_HOST",
  "ALPHACLAW_PORT",
];
// The imports above have run, so this includes the roots that files.ts sets while loading.
const saved = NAMES.map((name) => [name, process.env[name]]);

let dir;
let checkout;
let dataDir;
let client;

beforeEach(async () => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "ac-mcp-"));
  checkout = path.join(dir, "AlphaClaw");
  dataDir = path.join(dir, "data");
  for (const root of [checkout, dataDir]) fs.mkdirSync(path.join(root, ".openclaw"), { recursive: true });
  for (const name of NAMES) delete process.env[name];
  Object.assign(process.env, {
    ALPHACLAW_ROOT: checkout,
    ALPHACLAW_ROOT_DIR: dataDir,
    ALPHACLAW_MCP_PROFILE: "elevated",
  });
  const [clientSide, serverSide] = InMemoryTransport.createLinkedPair();
  await createServer().connect(serverSide);
  client = new Client({ name: "test", version: "1.0.0" });
  await client.connect(clientSide);
});
afterEach(async () => {
  await client.close();
  fs.rmSync(dir, { recursive: true, force: true });
});
after(() => {
  for (const [name, value] of saved) {
    if (value === undefined) delete process.env[name];
    else process.env[name] = value;
  }
});

const call = (name, args = {}) => client.callTool({ name, arguments: args });
const toolNames = async () => (await client.listTools()).tools.map((tool) => tool.name);

describe("tool list", () => {
  it("shows 14 tools when elevated and 10 when read-only", async () => {
    assert.equal((await toolNames()).length, 14);
    process.env.ALPHACLAW_MCP_PROFILE = "readonly";
    const names = await toolNames();
    assert.equal(names.length, 10);
    assert.ok(!names.includes("alphaclaw_login"));
  });

  it("refuses unknown and disabled tools", async () => {
    await assert.rejects(call("no_such_tool"));
    process.env.ALPHACLAW_MCP_PROFILE = "readonly";
    await assert.rejects(call("alphaclaw_run_tests", { suite: "full" }));
  });

  it("starts over stdio straight from the TypeScript file", async () => {
    const stdio = new Client({ name: "test", version: "1.0.0" });
    await stdio.connect(
      new StdioClientTransport({
        command: process.execPath,
        args: [path.join(import.meta.dirname, "../src/index.ts")],
        stderr: "ignore",
      })
    );
    try {
      assert.equal((await stdio.listTools()).tools.length, 10);
    } finally {
      await stdio.close();
    }
  });
});

describe("AlphaClaw's files", () => {
  const writeConfig = (root, config) =>
    fs.writeFileSync(path.join(root, ".openclaw", "openclaw.json"), JSON.stringify(config));

  it("come from the data folder, with the checkout as the fallback", async () => {
    writeConfig(checkout, { source: "checkout" });
    assert.equal((await call("alphaclaw_read_config")).structuredContent.config.source, "checkout");
    writeConfig(dataDir, { source: "data" });
    assert.equal((await call("alphaclaw_read_config")).structuredContent.config.source, "data");
  });

  it("providers are read from models.providers", async () => {
    const providers = { acme: { apiKey: "secret-one", models: [{ id: "acme-1", name: "Acme One" }] } };
    writeConfig(dataDir, { models: { providers } });
    const result = await call("alphaclaw_list_providers");
    assert.deepEqual(result.structuredContent.providers, [{ name: "acme", enabled: true, models: ["acme-1"] }]);
    assert.doesNotMatch(JSON.stringify(result), /secret-one/);
    assert.equal(providersIn({ gateway: { providers: { old: { enabled: false } } } })[0].enabled, false);
  });

  it("the sync log is redacted and the empty password is not reported as set", async () => {
    fs.writeFileSync(path.join(dataDir, ".openclaw", "hourly-sync.log"), "one\nOPENAI_API_KEY=secret-one\n");
    assert.equal((await call("alphaclaw_tail_logs")).structuredContent.log, "one\nOPENAI_API_KEY=[REDACTED]");
    fs.writeFileSync(path.join(dataDir, ".env"), "SETUP_PASSWORD=\nOTHER=1\n");
    assert.equal((await call("alphaclaw_check_env")).structuredContent.setup_password, false);
  });

  it("invalid JSON is reported without any of the file's content", async () => {
    fs.writeFileSync(path.join(dataDir, ".openclaw", "openclaw.json"), '{"apiKey": zqSECRET7731}');
    for (const name of ["alphaclaw_read_config", "alphaclaw_list_providers"]) {
      const result = await call(name);
      assert.equal(result.structuredContent.error, "openclaw.json is not valid JSON");
      assert.doesNotMatch(JSON.stringify(result), /zqSECRET|apiKey|position|token/);
    }
  });

  it("a file that cannot be read is not called invalid JSON", async () => {
    fs.mkdirSync(path.join(dataDir, ".openclaw", "openclaw.json"));
    const { error } = (await call("alphaclaw_read_config")).structuredContent;
    assert.match(error, /EISDIR/);
  });

  it("the data folder is not open to the tools that take a path", async () => {
    fs.writeFileSync(path.join(dataDir, "notes.md"), "private\n");
    const result = await call("local_agent_ask_about_code", {
      filePath: path.join(dataDir, "notes.md"),
      question: "What?",
    });
    assert.match(result.structuredContent.error, /outside approved/);
  });
});

describe("arguments", () => {
  it("a missing or unknown value is an error, not a guess", async () => {
    const cases = [
      ["local_agent_ask_about_code", { filePath: "a.js" }, /question is required/],
      ["local_agent_ask_about_code", { filePath: "a.js", question: "?", backend: "other" }, /backend must be one of/],
      ["alphaclaw_run_tests", { suite: "other" }, /suite must be one of/],
      ["alphaclaw_login", {}, /SETUP_PASSWORD is not configured/],
    ];
    for (const [name, args, message] of cases) {
      const result = await call(name, args);
      assert.equal(result.isError, true, name);
      assert.match(result.content[0].text, message);
    }
  });
});

describe("a running AlphaClaw", () => {
  let fake;
  before(async () => {
    fake = await startFakeAlphaClaw({
      "GET /api/status": { gateway: "running", gatewayToken: "secret-one" },
      "GET /api/watchdog/logs": "started\nGITHUB_TOKEN=secret-two\n",
    });
    adapter.configure({ host: "localhost", port: fake.port });
  });
  after(() => fake.close());
  beforeEach(() => (fake.requests.length = 0));

  const writeEnv = (...lines) => fs.writeFileSync(path.join(dataDir, ".env"), `${lines.join("\n")}\n`);
  /** What a running AlphaClaw leaves in its data folder to prove its install. */
  const writeRecord = () => {
    fake.key = crypto.randomBytes(32).toString("hex");
    fs.writeFileSync(path.join(checkout, "package.json"), '{"version":"1.2.3"}');
    const record = { key: fake.key, port: fake.port, version: "1.2.3", appDir: checkout };
    fs.writeFileSync(path.join(dataDir, "alphaclaw-instance.json"), JSON.stringify(record));
  };
  const logins = () => fake.requests.filter(({ route }) => route === "POST /api/auth/login");

  it("login finds the configured password, and results are redacted", async () => {
    writeEnv(`SETUP_PASSWORD=${PASSWORD}`);
    writeRecord();
    assert.equal((await call("alphaclaw_login")).structuredContent.authenticated, true);
    const status = (await call("alphaclaw_status")).structuredContent;
    assert.deepEqual(status.body, { gateway: "running", gatewayToken: "[REDACTED]" });
    const { logs } = (await call("alphaclaw_watchdog_logs", { lines: 5 })).structuredContent;
    assert.equal(logs, "started\nGITHUB_TOKEN=[REDACTED]");
  });

  it("the stored password is not sent to a server it does not belong to", async () => {
    writeEnv(`SETUP_PASSWORD=${PASSWORD}`);
    writeRecord();
    fake.key = crypto.randomBytes(32).toString("hex"); // another install answers on the port
    const result = await call("alphaclaw_login");
    assert.equal(result.isError, true);
    assert.match(result.content[0].text, /stored password is not for/);
    assert.deepEqual(logins(), []);
  });

  it("an explicit password still logs in there", async () => {
    writeEnv(`SETUP_PASSWORD=${PASSWORD}`);
    const result = await call("alphaclaw_login", { password: PASSWORD });
    assert.equal(result.structuredContent.authenticated, true);
  });

  it("a password the server refuses is a result, not a tool error", async () => {
    writeEnv("SETUP_PASSWORD=outdated");
    writeRecord();
    const result = await call("alphaclaw_login");
    assert.equal(result.isError, undefined);
    assert.deepEqual([result.structuredContent.authenticated, result.structuredContent.status], [false, 401]);
  });
});

describe("AlphaClaw's scripts", () => {
  beforeEach(() =>
    fs.writeFileSync(
      path.join(checkout, "package.json"),
      JSON.stringify({
        scripts: {
          "build:ui": "node -e \"console.log('built')\"",
          test: "node -e \"console.log('Tests  3 passed (3)'); process.exit(1)\"",
          slow: 'node -e "setTimeout(() => {}, 60000)"',
        },
      })
    )
  );

  it("run without npm and report their exit code", async () => {
    const built = (await call("alphaclaw_build_ui")).structuredContent;
    assert.deepEqual([built.success, built.exit_code], [true, 0]);
    assert.match(built.stdout, /built/);
    const tested = (await call("alphaclaw_run_tests", { suite: "full" })).structuredContent;
    assert.deepEqual([tested.success, tested.exit_code, tested.summary], [false, 1, "Tests  3 passed (3)"]);
  });

  it("leave the server free to answer meanwhile", async () => {
    const finished = [];
    const slow = runScript("slow", 3000, checkout).then((result) => finished.push("script") && result);
    await toolNames();
    finished.push("list");
    const result = await slow;
    assert.deepEqual(finished, ["list", "script"]);
    assert.equal(result.success, false);
    assert.match(result.error, /timed out after 3s/);
  });

  it("report a checkout that does not exist", async () => {
    const result = await runScript("test", 5000, path.join(dir, "missing"));
    assert.equal(result.success, false);
    assert.match(result.error, /ENOENT/);
  });

  const script = (name, body) => {
    const file = `${name.replace(":", "-")}.cjs`;
    fs.writeFileSync(path.join(checkout, file), body);
    const manifest = path.join(checkout, "package.json");
    const { scripts } = JSON.parse(fs.readFileSync(manifest, "utf8"));
    fs.writeFileSync(manifest, JSON.stringify({ scripts: { ...scripts, [name]: `node ${file}` } }));
  };
  const appears = async (file) => {
    for (const until = Date.now() + 10_000; !fs.existsSync(file); ) {
      assert.ok(Date.now() < until, `${file} was not written`);
      await new Promise((resolve) => setTimeout(resolve, 20));
    }
  };

  const NOISY = `
    const noise = ("x".repeat(99) + "\\n").repeat(12000);
    console.log("test 1 starting");
    process.stdout.write(noise);
    process.stderr.write(noise + "stderr end\\n");
    console.log("retrying test 2");
    console.log(" Test Files  1 passed (1)");
    console.log("      Tests  7 passed (7)");
    console.error("slow test 3");
  `;

  it("keep only the end of a long output", async () => {
    script("test", NOISY);
    const { stdout, stderr } = await runScript("test", 30_000, checkout);
    assert.deepEqual([stdout.length, stderr.length], [256 * 1024, 256 * 1024]);
    assert.match(stdout, /Tests  7 passed \(7\)\s*$/);
    assert.match(stderr, /stderr end\s+slow test 3\s*$/);
  });

  it("take the summary from the last matching line", async () => {
    script("test", NOISY);
    const tested = (await call("alphaclaw_run_tests", { suite: "full" })).structuredContent;
    assert.equal(tested.summary, "Tests  7 passed (7)");
    assert.ok(tested.output.length <= 4000);
  });

  it("keep the summary when more output follows than is kept", async () => {
    script(
      "test",
      `process.stdout.write(" Test Files  1 passed (1)\\n      Tests  2 failed | 7 pas");
       setTimeout(() => {
         process.stdout.write("sed (9)\\n");
         process.stdout.write(("coverage of test 12 ".padEnd(99) + "\\n").repeat(12000));
       }, 200);`
    );
    const tested = (await call("alphaclaw_run_tests", { suite: "full" })).structuredContent;
    assert.equal(tested.summary, "Tests  2 failed | 7 passed (9)");
  });

  it("run one at a time, while other tools keep answering", async () => {
    const started = path.join(checkout, "started");
    const release = path.join(checkout, "release");
    script(
      "build:ui",
      `const fs = require("fs");
       fs.writeFileSync("started", "");
       const timer = setInterval(() => fs.existsSync("release") && clearInterval(timer), 20);`
    );
    const building = call("alphaclaw_build_ui");
    try {
      await appears(started);
      for (const [name, args] of [["alphaclaw_run_tests", { suite: "full" }], ["alphaclaw_build_ui"]]) {
        const refused = await call(name, args);
        assert.equal(refused.isError, true, name);
        assert.match(refused.content[0].text, /Another build or test job is running/);
      }
      assert.equal((await call("alphaclaw_check_env")).isError, undefined);
    } finally {
      fs.writeFileSync(release, "");
    }
    assert.equal((await building).structuredContent.success, true);
    // A job that fails releases the server too.
    for (let run = 0; run < 2; run++) {
      assert.equal((await call("alphaclaw_run_tests", { suite: "full" })).structuredContent.exit_code, 1);
    }
  });

  // A detached grandchild survives the kill and keeps the output pipes open. It is started by a
  // process that exits, so that taskkill cannot find it through the process tree either.
  const LAUNCH = `
    const { spawn } = require("child_process");
    const child = spawn(process.execPath, ["-e", "setTimeout(() => {}, 30000)"], {
      cwd: require("os").tmpdir(), detached: true, stdio: "inherit",
    });
    require("fs").writeFileSync("grandchild.pid", String(child.pid));
    child.unref();
    process.exit(0);
  `;

  for (const [when, then] of [
    ["is still running", "setTimeout(() => {}, 30000);"],
    ["has exited", ""],
  ]) {
    it(`time out although a grandchild holds the pipes and the script ${when}`, async () => {
      script("launch", LAUNCH);
      script("held", `require("child_process").execFileSync(process.execPath, ["launch.cjs"], { stdio: "inherit" }); ${then}`);
      const pidFile = path.join(checkout, "grandchild.pid");
      let guard;
      try {
        const result = await Promise.race([
          runScript("held", 3000, checkout),
          new Promise((resolve) => (guard = setTimeout(resolve, 10_000, "still pending"))),
        ]);
        assert.notEqual(result, "still pending");
        assert.equal(result.success, false);
        assert.match(result.error, /timed out after 3s/);
      } finally {
        clearTimeout(guard);
        await appears(pidFile);
        try {
          process.kill(Number(fs.readFileSync(pidFile, "utf8")));
        } catch {
          /* already gone */
        }
      }
    });
  }
});
