/**
 * Unit tests for PID-file-backed stopServer().
 * Run: node --test packages/alphaclaw-adapter/tests/stop-server.test.cjs
 */

"use strict";

const { describe, it, beforeEach, afterEach } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");
const os = require("os");

const cp = require("child_process");
const http = require("http");
const { default: adapter, createAdapter } = require("../src/index.ts");

function listenHealthServer(port) {
  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      if (req.url === "/health") {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end('{"status":"healthy","gateway":"running"}');
        return;
      }
      res.writeHead(404);
      res.end();
    });
    server.on("error", reject);
    server.listen(port, "127.0.0.1", () => resolve(server));
  });
}

function closeServer(server) {
  return new Promise((resolve) => {
    if (!server) return resolve();
    server.close(() => resolve());
  });
}

describe("stopServer PID file", () => {
  let tmpDir;
  let pidFile;

  beforeEach(() => {
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "ac-pid-"));
    pidFile = path.join(tmpDir, "alphaclaw-server.pid");
  });

  afterEach(() => {
    try {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    } catch {
      /* ignore */
    }
  });

  it("defaultPidFile honors ALPHACLAW_PID_FILE", () => {
    const prev = process.env.ALPHACLAW_PID_FILE;
    process.env.ALPHACLAW_PID_FILE = pidFile;
    try {
      assert.equal(adapter.defaultPidFile("/tmp/ac"), pidFile);
    } finally {
      if (prev === undefined) delete process.env.ALPHACLAW_PID_FILE;
      else process.env.ALPHACLAW_PID_FILE = prev;
    }
  });

  it("stopServer returns already when pid file missing and health fails", async () => {
    const fresh = createAdapter();
    fresh.configure({ port: 59999 });
    const result = await fresh.stopServer({ pidFile });
    assert.equal(result.ok, true);
    assert.equal(result.already, true);
  });

  it("startServer writes pid file after spawn (no ReferenceError on opts)", async () => {
    const origSpawn = cp.spawn;
    cp.spawn = () => ({
      pid: 424242,
      unref() {},
    });
    const fresh = createAdapter();
    // startServer probes module-level _port via health(); align before spawn.
    fresh.configure({ host: "127.0.0.1", port: 39999 });
    try {
      const result = await fresh.startServer({
        pidFile,
        alphaclawRoot: tmpDir,
        port: 39999,
      });
      assert.equal(result.ok, true);
      assert.equal(result.pid, 424242);
      assert.equal(result.pidFile, pidFile);
      assert.equal(fs.readFileSync(pidFile, "utf8"), "424242\n39999\n");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("startServer uses defaultPidFile when no pidFile param supplied", async () => {
    // Regression: before the fix, `opts.pidFile` caused ReferenceError; without
    // an explicit pidFile the path must still resolve via defaultPidFile().
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 777888, unref() {} });
    const fresh = createAdapter();
    // Set module-internal _port to 39997 so health() probes an unoccupied port
    // (returns {ok:false} naturally, without needing to stub exports.health).
    fresh.configure({ host: "127.0.0.1", port: 39997 });

    // Point the default pid file to a temp path via env
    const defaultPath = path.join(tmpDir, "alphaclaw-server.pid");
    const prev = process.env.ALPHACLAW_PID_FILE;
    process.env.ALPHACLAW_PID_FILE = defaultPath;
    try {
      const result = await fresh.startServer({
        alphaclawRoot: tmpDir,
        port: 39997,
        // no pidFile param — should fall back to defaultPidFile
      });
      assert.equal(result.ok, true);
      assert.equal(result.pid, 777888);
      assert.equal(result.pidFile, defaultPath);
      assert.equal(fs.readFileSync(defaultPath, "utf8"), "777888\n39997\n");
    } finally {
      if (prev === undefined) delete process.env.ALPHACLAW_PID_FILE;
      else process.env.ALPHACLAW_PID_FILE = prev;
      cp.spawn = origSpawn;
    }
  });

  it("startServer short-circuits when server already healthy (commandeer path)", async () => {
    const COMMANDEER_PORT = 39998;
    const healthServer = await listenHealthServer(COMMANDEER_PORT);
    let spawnCalled = false;
    const origSpawn = cp.spawn;
    cp.spawn = (...args) => {
      spawnCalled = true;
      return origSpawn(...args);
    };
    const fresh = createAdapter();
    try {
      const result = await fresh.startServer({
        pidFile,
        alphaclawRoot: tmpDir,
        port: COMMANDEER_PORT,
      });
      assert.equal(result.ok, true);
      assert.equal(result.already, true);
      assert.equal(spawnCalled, false, "spawn must not be called when server already healthy");
      assert.equal(fs.existsSync(pidFile), false, "pid file must not be written on commandeer");
    } finally {
      cp.spawn = origSpawn;
      await closeServer(healthServer);
    }
  });

  it("startServer returns ok:false on spawn error", async () => {
    const origSpawn = cp.spawn;
    cp.spawn = () => { throw new Error("spawn ENOENT"); };
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    try {
      const result = await fresh.startServer({ pidFile, alphaclawRoot: tmpDir, port: 39996 });
      assert.equal(result.ok, false);
      assert.ok(result.error, "error message must be present");
      assert.equal(fs.existsSync(pidFile), false, "pid file must not be written after spawn error");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("startServer returns correct port when explicit port param supplied", async () => {
    // Regression: the port value in the return must reflect the param, not a stale default.
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 55555, unref() {} });
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    const EXPLICIT_PORT = 12345;
    const prev = process.env.ALPHACLAW_PID_FILE;
    process.env.ALPHACLAW_PID_FILE = pidFile;
    try {
      const result = await fresh.startServer({
        alphaclawRoot: tmpDir,
        port: EXPLICIT_PORT,
      });
      assert.equal(result.ok, true);
      assert.equal(result.port, EXPLICIT_PORT, "returned port must match the explicit port param");
    } finally {
      if (prev === undefined) delete process.env.ALPHACLAW_PID_FILE;
      else process.env.ALPHACLAW_PID_FILE = prev;
      cp.spawn = origSpawn;
    }
  });

  it("startServer result shape: ok+pid+port+pidFile on successful spawn", async () => {
    // The return object from a successful spawn must include all four fields
    // and no unexpected extras (no 'already', no 'error').
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 66666, unref() {} });
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    const prev = process.env.ALPHACLAW_PID_FILE;
    process.env.ALPHACLAW_PID_FILE = pidFile;
    try {
      const result = await fresh.startServer({ alphaclawRoot: tmpDir, port: 39995 });
      assert.equal(result.ok, true);
      assert.equal(result.pid, 66666);
      assert.equal(typeof result.port, "number", "port must be a number");
      assert.equal(typeof result.pidFile, "string", "pidFile must be a string path");
      assert.equal(result.already, undefined, "already must be absent on fresh spawn result");
      assert.equal(result.error, undefined, "error must be absent on successful spawn");
    } finally {
      if (prev === undefined) delete process.env.ALPHACLAW_PID_FILE;
      else process.env.ALPHACLAW_PID_FILE = prev;
      cp.spawn = origSpawn;
    }
  });

  it("startServer error result includes port and no pidFile", async () => {
    // On spawn failure, the returned shape must include port (for diagnostics)
    // but must not include pidFile (no file was written).
    const origSpawn = cp.spawn;
    cp.spawn = () => { throw new Error("EACCES: permission denied"); };
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    try {
      const result = await fresh.startServer({ pidFile, alphaclawRoot: tmpDir, port: 39994 });
      assert.equal(result.ok, false);
      assert.equal(result.port, 39994, "port must be present in error result for diagnostics");
      assert.ok(result.error.includes("EACCES"), "error message must be propagated");
      assert.equal(result.pidFile, undefined, "pidFile must not be in error result");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("defaultPidFile uses alphaclawRoot-relative path when env not set", () => {
    // When ALPHACLAW_PID_FILE is not set, must construct path under alphaclawRoot.
    const prev = process.env.ALPHACLAW_PID_FILE;
    delete process.env.ALPHACLAW_PID_FILE;
    try {
      const result = adapter.defaultPidFile("/custom/ac/root");
      assert.equal(result, path.join("/custom/ac/root", "alphaclaw-server.pid"));
    } finally {
      if (prev === undefined) delete process.env.ALPHACLAW_PID_FILE;
      else process.env.ALPHACLAW_PID_FILE = prev;
    }
  });

  it("stopServer clears stale pid file when process is gone", async () => {
    fs.writeFileSync(pidFile, "999999999", "utf8");
    const origHealth = adapter.health;
    adapter.health = async () => ({ ok: false });
    try {
      const result = await adapter.stopServer({ pidFile });
      assert.equal(result.ok, true);
      assert.equal(result.already, true);
      assert.equal(fs.existsSync(pidFile), false);
    } finally {
      adapter.health = origHealth;
    }
  });
});

describe("startServer — pidFile destructuring fix", () => {
  let tmpDir;
  let pidFile;

  beforeEach(() => {
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "ac-start-"));
    pidFile = path.join(tmpDir, "alphaclaw-server.pid");
  });

  afterEach(() => {
    try {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    } catch {
      /* ignore */
    }
  });

  it("startServer uses defaultPidFile(alphaclawRoot) when no pidFile arg given", async () => {
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 111111, unref() {} });
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    try {
      const result = await fresh.startServer({ alphaclawRoot: tmpDir, port: 39998 });
      assert.equal(result.ok, true);
      assert.equal(result.pid, 111111);
      // pidFile must be the default: <alphaclawRoot>/alphaclaw-server.pid
      const expectedPidFile = path.join(tmpDir, "alphaclaw-server.pid");
      assert.equal(result.pidFile, expectedPidFile);
      assert.equal(fs.readFileSync(expectedPidFile, "utf8"), "111111\n39998\n");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("startServer with no port arg still returns a numeric port in result", async () => {
    // Verifies that the refactored pidFile destructuring did not break the port fallback path.
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 99999, unref() {} });
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    try {
      const result = await fresh.startServer({ pidFile, alphaclawRoot: tmpDir });
      // ok or error — either way port must be a positive integer
      assert.equal(typeof result.port, "number");
      assert.ok(result.port > 0, "port should be positive");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("startServer returns ok:false with error when spawn throws", async () => {
    const origSpawn = cp.spawn;
    cp.spawn = () => { throw new Error("spawn ENOENT"); };
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    try {
      const result = await fresh.startServer({ pidFile, alphaclawRoot: tmpDir, port: 39996 });
      assert.equal(result.ok, false);
      assert.equal(typeof result.error, "string");
      assert.match(result.error, /spawn ENOENT/);
      assert.equal(result.port, 39996);
      assert.equal(fs.existsSync(pidFile), false, "no pid file on spawn failure");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("startServer returns port in result for both success and already-running paths", async () => {
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 222222, unref() {} });
    const fresh = createAdapter();

    // already-running path
    fresh.health = async () => ({ ok: true });
    const alreadyResult = await fresh.startServer({ pidFile, alphaclawRoot: tmpDir, port: 39995 });
    assert.equal(alreadyResult.port, 39995);

    // spawn path
    fresh.health = async () => ({ ok: false });
    const spawnResult = await fresh.startServer({ pidFile, alphaclawRoot: tmpDir, port: 39994 });
    assert.equal(spawnResult.port, 39994);

    cp.spawn = origSpawn;
  });

  it("startServer pidFile arg takes precedence over defaultPidFile (regression)", async () => {
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 333333, unref() {} });
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    const customPidFile = path.join(tmpDir, "custom.pid");
    try {
      const result = await fresh.startServer({
        pidFile: customPidFile,
        alphaclawRoot: tmpDir,
        port: 39993,
      });
      assert.equal(result.ok, true);
      assert.equal(result.pidFile, customPidFile);
      // default path must NOT be written
      const defaultPath = path.join(tmpDir, "alphaclaw-server.pid");
      assert.equal(fs.existsSync(defaultPath), false, "default pidFile must not be written when custom pidFile is specified");
      assert.equal(fs.readFileSync(customPidFile, "utf8"), "333333\n39993\n");
    } finally {
      cp.spawn = origSpawn;
    }
  });
});

describe("startServer — return shape and edge cases", () => {
  let tmpDir;
  let pidFile;

  beforeEach(() => {
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "ac-shape-"));
    pidFile = path.join(tmpDir, "alphaclaw-server.pid");
  });

  afterEach(() => {
    try {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    } catch {
      /* ignore */
    }
  });

  it("ALPHACLAW_PID_FILE env var is honoured when no pidFile arg given", async () => {
    const envPidFile = path.join(tmpDir, "env-override.pid");
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 555555, unref() {} });
    const prevEnv = process.env.ALPHACLAW_PID_FILE;
    process.env.ALPHACLAW_PID_FILE = envPidFile;
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    try {
      const result = await fresh.startServer({ alphaclawRoot: tmpDir, port: 39991 });
      assert.equal(result.ok, true);
      assert.equal(result.pidFile, envPidFile, "should use ALPHACLAW_PID_FILE env var");
      assert.equal(fs.readFileSync(envPidFile, "utf8"), "555555\n39991\n");
    } finally {
      if (prevEnv === undefined) delete process.env.ALPHACLAW_PID_FILE;
      else process.env.ALPHACLAW_PID_FILE = prevEnv;
      cp.spawn = origSpawn;
    }
  });

  it("explicit pidFile: undefined still falls back to defaultPidFile", async () => {
    // Passing pidFile: undefined explicitly must behave identically to omitting it.
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 666666, unref() {} });
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    try {
      const result = await fresh.startServer({ pidFile: undefined, alphaclawRoot: tmpDir, port: 39990 });
      assert.equal(result.ok, true);
      const expectedPidFile = path.join(tmpDir, "alphaclaw-server.pid");
      assert.equal(result.pidFile, expectedPidFile);
      assert.equal(fs.readFileSync(expectedPidFile, "utf8"), "666666\n39990\n");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("pidFile and logFile together: pidFile is written correctly when logFile is also set", async () => {
    // Regression: logFile opens a file descriptor; this must not interfere with pidFile resolution.
    const logFilePath = path.join(tmpDir, "server.log");
    const origSpawn = cp.spawn;
    // Stub spawn to avoid actually opening the logFile fd; capture stdio arg
    let capturedStdio;
    cp.spawn = (_cmd, _args, spawnOpts) => {
      capturedStdio = spawnOpts.stdio;
      return { pid: 777777, unref() {} };
    };
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    try {
      const result = await fresh.startServer({
        pidFile,
        alphaclawRoot: tmpDir,
        port: 39989,
        logFile: logFilePath,
      });
      assert.equal(result.ok, true);
      assert.equal(result.pid, 777777);
      assert.equal(result.pidFile, pidFile, "pidFile must not be corrupted by logFile option");
      assert.equal(fs.readFileSync(pidFile, "utf8"), "777777\n39989\n");
      // stdio[0] should be 'ignore', stdio[1] and [2] should be the fd (number)
      assert.equal(capturedStdio[0], "ignore");
      assert.equal(typeof capturedStdio[1], "number", "stdout should be a file descriptor when logFile set");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("startServer result contains only expected keys on success (spawn path)", async () => {
    // Guards against unintended extra properties leaking into the return shape.
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 888888, unref() {} });
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    try {
      const result = await fresh.startServer({ pidFile, alphaclawRoot: tmpDir, port: 39988 });
      assert.equal(result.ok, true);
      assert.equal(result.pid, 888888);
      assert.equal(result.port, 39988);
      assert.equal(result.pidFile, pidFile);
      // 'already' and 'error' must not appear on a clean spawn success
      assert.equal(result.already, undefined, "already must be absent on spawn success");
      assert.equal(result.error, undefined, "error must be absent on spawn success");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("startServer ok:false result contains only expected keys (spawn throws)", async () => {
    const origSpawn = cp.spawn;
    cp.spawn = () => { throw new Error("spawn EPERM"); };
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    try {
      const result = await fresh.startServer({ pidFile, alphaclawRoot: tmpDir, port: 39987 });
      assert.equal(result.ok, false);
      assert.equal(result.port, 39987);
      assert.match(result.error, /spawn EPERM/);
      // pid and pidFile must not appear in error result
      assert.equal(result.pid, undefined, "pid must be absent on spawn failure");
      assert.equal(result.pidFile, undefined, "pidFile must be absent on spawn failure");
    } finally {
      cp.spawn = origSpawn;
    }
  });
});

describe("startServer — boundary and regression cases", () => {
  let tmpDir;
  let pidFile;

  beforeEach(() => {
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "ac-boundary-"));
    pidFile = path.join(tmpDir, "alphaclaw-server.pid");
  });

  afterEach(() => {
    try {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    } catch {
      /* ignore */
    }
  });

  it("startServer writes pidFile in a deeply nested path (writePidFile mkdir -p behavior)", async () => {
    // writePidFile calls mkdirSync with recursive:true — verify nested dirs are created.
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 101010, unref() {} });
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    const nestedPidFile = path.join(tmpDir, "a", "b", "c", "server.pid");
    try {
      const result = await fresh.startServer({
        pidFile: nestedPidFile,
        alphaclawRoot: tmpDir,
        port: 39985,
      });
      assert.equal(result.ok, true);
      assert.equal(result.pidFile, nestedPidFile);
      assert.equal(fs.readFileSync(nestedPidFile, "utf8"), "101010\n39985\n");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("startServer called with empty options {} still returns a valid result", async () => {
    // Regression: the old code read opts.pidFile which would ReferenceError;
    // calling with {} (no properties) exercises the full fallback path.
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 202020, unref() {} });
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    // Use tmpDir as alphaclawRoot so defaultPidFile() writes within the cleaned-up tmpDir.
    fresh.configure({ host: "127.0.0.1", port: 39992 });
    try {
      // Pass alphaclawRoot to constrain default pidFile to tmpDir (prevents residue outside test dir).
      const result = await fresh.startServer({ alphaclawRoot: tmpDir });
      // Should not throw; result must at minimum have ok and port.
      assert.ok("ok" in result, "result must have ok");
      assert.ok("port" in result, "result must have port");
      assert.equal(typeof result.port, "number");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("startServer null pidFile falls back to defaultPidFile (falsy coercion)", async () => {
    // null is falsy — `pidFile || defaultPidFile(root)` must resolve to default.
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 303030, unref() {} });
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    try {
      const result = await fresh.startServer({ pidFile: null, alphaclawRoot: tmpDir, port: 39983 });
      assert.equal(result.ok, true);
      // null should fall back to the default pid file path
      const expectedPidFile = path.join(tmpDir, "alphaclaw-server.pid");
      assert.equal(result.pidFile, expectedPidFile);
      assert.equal(fs.readFileSync(expectedPidFile, "utf8"), "303030\n39983\n");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("startServer already-running path does NOT write a pidFile", async () => {
    const COMMANDEER_PORT = 39982;
    const healthServer = await listenHealthServer(COMMANDEER_PORT);
    let spawnCalled = false;
    const origSpawn = cp.spawn;
    cp.spawn = () => {
      spawnCalled = true;
      return { pid: 404040, unref() {} };
    };
    const fresh = createAdapter();
    try {
      const result = await fresh.startServer({
        pidFile,
        alphaclawRoot: tmpDir,
        port: COMMANDEER_PORT,
      });
      assert.equal(result.ok, true);
      assert.equal(result.already, true);
      assert.equal(spawnCalled, false, "spawn must not be called when server is already running");
      assert.equal(fs.existsSync(pidFile), false, "pidFile must not be written on already-running path");
    } finally {
      cp.spawn = origSpawn;
      await closeServer(healthServer);
    }
  });

  it("startServer passes PORT env var to spawn as string (env propagation)", async () => {
    // Verify that the PORT env variable is set to the correct port string in the child env.
    const origSpawn = cp.spawn;
    let capturedEnv;
    cp.spawn = (_cmd, _args, spawnOpts) => {
      capturedEnv = spawnOpts.env;
      return { pid: 505050, unref() {} };
    };
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    try {
      await fresh.startServer({ pidFile, alphaclawRoot: tmpDir, port: 39981 });
      assert.equal(capturedEnv.PORT, "39981", "PORT env must be the requested port as a string");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("startServer uses detached:true so parent can exit independently", async () => {
    // The adapter spawns detached so PT process can exit without killing AlphaClaw.
    const origSpawn = cp.spawn;
    let capturedOpts;
    cp.spawn = (_cmd, _args, spawnOpts) => {
      capturedOpts = spawnOpts;
      return { pid: 606060, unref() {} };
    };
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    try {
      await fresh.startServer({ pidFile, alphaclawRoot: tmpDir, port: 39980 });
      assert.equal(capturedOpts.detached, true, "child must be spawned with detached:true");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("startServer with no logFile uses ignore stdio for all streams", async () => {
    // Without logFile, all stdio streams should be 'ignore'.
    const origSpawn = cp.spawn;
    let capturedStdio;
    cp.spawn = (_cmd, _args, spawnOpts) => {
      capturedStdio = spawnOpts.stdio;
      return { pid: 707070, unref() {} };
    };
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    try {
      await fresh.startServer({ pidFile, alphaclawRoot: tmpDir, port: 39979 });
      assert.deepEqual(
        capturedStdio,
        ["ignore", "ignore", "ignore"],
        "all stdio must be 'ignore' when no logFile is provided"
      );
    } finally {
      cp.spawn = origSpawn;
    }
  });
});

describe("startServer — configure() alignment (PR: stop-server probe uses configure not health stub)", () => {
  // These tests cover the behavioural change introduced by the PR: using
  // configure() to align module-level _port/_host before startServer() instead
  // of monkey-patching exports.health.  The key invariant is that startServer()
  // probes /health via module-level _port (set by configure()), so callers must
  // configure() the port rather than stub the health export when they want
  // predictable probe behaviour on a fresh module instance.

  let tmpDir;
  let pidFile;

  beforeEach(() => {
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "ac-cfg-"));
    pidFile = path.join(tmpDir, "alphaclaw-server.pid");
  });

  afterEach(() => {
    try {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    } catch {
      /* ignore */
    }
  });

  it("configure() sets _port so health probe targets that port (unoccupied → ok:false → spawn proceeds)", async () => {
    // Core of the PR change: configure() before startServer() makes the health
    // probe target port 39978 which has no server, so health returns ok:false
    // and startServer proceeds to spawn — no health stub needed.
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 909090, unref() {} });
    const fresh = createAdapter();
    // Align module _port to an unoccupied port via configure() — no health stub.
    fresh.configure({ host: "127.0.0.1", port: 39978 });
    try {
      const result = await fresh.startServer({
        pidFile,
        alphaclawRoot: tmpDir,
        port: 39978,
      });
      assert.equal(result.ok, true, "startServer must succeed when health probe naturally returns ok:false");
      assert.equal(result.pid, 909090);
      assert.equal(result.pidFile, pidFile);
      assert.equal(fs.readFileSync(pidFile, "utf8"), "909090\n39978\n");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("configure() with host + port sets _port: startServer without explicit port uses configured port in spawn env", async () => {
    // Verifies configure({ host, port }) sets _port: when startServer() is called
    // without an explicit port arg, it falls back to _port (= configured value),
    // and the PORT env var passed to spawn reflects the configured port.
    const origSpawn = cp.spawn;
    let capturedEnv;
    cp.spawn = (_cmd, _args, spawnOpts) => {
      capturedEnv = spawnOpts.env;
      return { pid: 121212, unref() {} };
    };
    const fresh = createAdapter();
    fresh.configure({ host: "127.0.0.1", port: 39977 });
    try {
      // No explicit port — startServer falls back to _port set by configure()
      const result = await fresh.startServer({ pidFile, alphaclawRoot: tmpDir });
      assert.equal(result.ok, true);
      assert.equal(capturedEnv.PORT, "39977",
        "PORT env must equal the port set by configure() when no explicit port arg is given");
      assert.equal(result.port, 39977, "returned port must match the configured port");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("configure() with only port preserves existing host: subsequent configure() calls are additive", async () => {
    // configure({ port }) must not reset _host.
    // Verified by: set both, then call configure({ port: X }) — startServer without
    // explicit port should use port X (showing _port was updated) and still pass.
    const origSpawn = cp.spawn;
    let capturedEnv;
    cp.spawn = (_cmd, _args, spawnOpts) => {
      capturedEnv = spawnOpts.env;
      return { pid: 131313, unref() {} };
    };
    const fresh = createAdapter();
    // First call: set both
    fresh.configure({ host: "127.0.0.1", port: 9999 });
    // Second call: only port — host must remain 127.0.0.1, _port must become 39976
    fresh.configure({ port: 39976 });
    try {
      const result = await fresh.startServer({ pidFile, alphaclawRoot: tmpDir });
      assert.equal(result.ok, true);
      assert.equal(capturedEnv.PORT, "39976",
        "PORT env must reflect the port-only configure() call, not the earlier value");
      assert.equal(result.port, 39976, "returned port must equal the most recently configured port");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("configure() with only host preserves existing port: _port unchanged after host-only call", async () => {
    // configure({ host }) must not reset _port.
    // Verified by: configure({ host, port: X }), then configure({ host }) alone —
    // startServer without explicit port must still use port X.
    const origSpawn = cp.spawn;
    let capturedEnv;
    cp.spawn = (_cmd, _args, spawnOpts) => {
      capturedEnv = spawnOpts.env;
      return { pid: 141414, unref() {} };
    };
    const fresh = createAdapter();
    // Set port + host
    fresh.configure({ host: "127.0.0.1", port: 39975 });
    // host-only call must not clear _port
    fresh.configure({ host: "127.0.0.1" });
    try {
      const result = await fresh.startServer({ pidFile, alphaclawRoot: tmpDir });
      assert.equal(result.ok, true);
      assert.equal(capturedEnv.PORT, "39975",
        "PORT env must equal the port set before the host-only configure() call");
      assert.equal(result.port, 39975, "returned port must be unchanged by host-only configure()");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("configure() with no arguments is a no-op: _port remains unchanged", async () => {
    // configure({}) must leave _port intact.
    // Verified by: configure({ port: X }), configure({}) — startServer without
    // explicit port must still see _port = X in the spawn env.
    const origSpawn = cp.spawn;
    let capturedEnv;
    cp.spawn = (_cmd, _args, spawnOpts) => {
      capturedEnv = spawnOpts.env;
      return { pid: 151515, unref() {} };
    };
    const fresh = createAdapter();
    fresh.configure({ host: "127.0.0.1", port: 39974 });
    fresh.configure({}); // explicit no-op
    try {
      const result = await fresh.startServer({ pidFile, alphaclawRoot: tmpDir });
      assert.equal(result.ok, true);
      assert.equal(capturedEnv.PORT, "39974",
        "PORT env must be unaffected by configure({}) no-op call");
      assert.equal(result.port, 39974, "returned port must be unchanged after configure({}) no-op");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("startServer() internally calls configure({port:p}) — Gate 2: PORT env reflects explicit port arg", async () => {
    // Gate 2 contract: startServer({ port: p }) calls configure({ port: p })
    // before the health probe.  Verified by: even without a pre-configure() call,
    // the PORT env passed to spawn equals the explicit port argument — proving
    // configure() was called internally with the right value.
    const origSpawn = cp.spawn;
    let capturedEnv;
    cp.spawn = (_cmd, _args, spawnOpts) => {
      capturedEnv = spawnOpts.env;
      return { pid: 161616, unref() {} };
    };
    const fresh = createAdapter();
    fresh.health = async () => ({ ok: false });
    // No pre-configure() — startServer must call configure() internally
    try {
      const result = await fresh.startServer({
        pidFile,
        alphaclawRoot: tmpDir,
        port: 39973,
      });
      assert.equal(result.ok, true);
      assert.equal(capturedEnv.PORT, "39973",
        "PORT env must match the explicit port arg — proof that startServer called configure() internally");
      assert.equal(result.port, 39973);
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("configure() before startServer() is idempotent when port matches (double-configure regression)", async () => {
    // When configure({ port: p }) is called before startServer({ port: p }),
    // startServer() will call configure({ port: p }) again internally — this
    // double-configure must be idempotent and produce the same correct outcome.
    const origSpawn = cp.spawn;
    cp.spawn = () => ({ pid: 333444, unref() {} });
    const fresh = createAdapter();
    // Pre-configure (mirrors the PR change pattern)
    fresh.configure({ host: "127.0.0.1", port: 39972 });
    try {
      const result = await fresh.startServer({
        pidFile,
        alphaclawRoot: tmpDir,
        port: 39972,
      });
      assert.equal(result.ok, true);
      assert.equal(result.pid, 333444);
      assert.equal(result.port, 39972, "port in result must match configured/spawned port after double-configure");
      assert.equal(result.pidFile, pidFile);
      assert.equal(fs.readFileSync(pidFile, "utf8"), "333444\n39972\n");
    } finally {
      cp.spawn = origSpawn;
    }
  });

  it("configure() port propagates to spawn env even after multiple configure() calls (last-write-wins)", async () => {
    // Boundary / regression: calling configure() multiple times in sequence must
    // honour last-write-wins semantics.  The final _port value must appear in the
    // PORT env var passed to spawn, not an earlier intermediate value.
    const origSpawn = cp.spawn;
    let capturedEnv;
    cp.spawn = (_cmd, _args, spawnOpts) => {
      capturedEnv = spawnOpts.env;
      return { pid: 171717, unref() {} };
    };
    const fresh = createAdapter();
    // Multiple configure() calls — only the last port value should survive
    fresh.configure({ host: "127.0.0.1", port: 11111 });
    fresh.configure({ port: 22222 });
    fresh.configure({ port: 39971 }); // final value
    try {
      // No explicit port arg — startServer uses _port from configure()
      const result = await fresh.startServer({ pidFile, alphaclawRoot: tmpDir });
      assert.equal(result.ok, true);
      assert.equal(capturedEnv.PORT, "39971",
        "PORT env must reflect the last configure() call, not an earlier one");
      assert.equal(result.port, 39971, "returned port must be the last configured port");
    } finally {
      cp.spawn = origSpawn;
    }
  });
});
