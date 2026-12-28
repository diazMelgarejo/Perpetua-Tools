/** A stand-in for AlphaClaw that answers with its real payload shapes and login rules. */
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";

export const PASSWORD = "test-password";
/** The IPv4 loopback address: AlphaClaw listens there, and not on "localhost" as a name. */
export const LOOPBACK_ADDRESS = Object.values(os.networkInterfaces())
  .flat()
  .find(({ internal, family }) => internal && family === "IPv4").address;

const PUBLIC = ["/health", "/instance-proof", "/api/auth/status", "/api/auth/login", "/api/auth/logout"];

/** What AlphaClaw answers on /instance-proof for a request that arrived on `socket`. */
export function proofFor(key, url, { localAddress, localPort }) {
  const nonce = new URL(url, "http://localhost").searchParams.get("nonce");
  const signed = JSON.stringify(["alphaclaw-instance-v1", nonce, localAddress, localPort]);
  return crypto.createHmac("sha256", Buffer.from(key, "hex")).update(signed).digest("hex");
}

/**
 * The record that an AlphaClaw on `port` leaves, in a temporary data folder and checkout that the
 * environment points at. Returns the undo.
 */
export function writeInstall(key, port) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ac-fake-"));
  const [checkout, data] = [path.join(dir, "checkout"), path.join(dir, "data")];
  fs.mkdirSync(checkout);
  fs.mkdirSync(data);
  fs.writeFileSync(path.join(checkout, "package.json"), JSON.stringify({ version: "1.2.3" }));
  fs.writeFileSync(
    path.join(data, "alphaclaw-instance.json"),
    JSON.stringify({ key, port, version: "1.2.3", appDir: checkout })
  );
  const saved = ["ALPHACLAW_ROOT", "ALPHACLAW_ROOT_DIR"].map((name) => [name, process.env[name]]);
  Object.assign(process.env, { ALPHACLAW_ROOT: checkout, ALPHACLAW_ROOT_DIR: data });
  return () => {
    for (const [name, value] of saved) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
    fs.rmSync(dir, { recursive: true, force: true });
  };
}

/**
 * Routes are `"METHOD /path": body`. Every request is recorded in `requests`.
 * `hold(route)` keeps the next request to that route waiting until `release()` is called;
 * `release("drop")` cuts its connection instead of answering.
 * With `fake.key` set it proves its install the way lib/server/instance-proof.js does;
 * `fake.prove()` sets one and writes the matching record.
 */
export async function startFakeAlphaClaw(routes = {}, host = LOOPBACK_ADDRESS, port = 0) {
  const fake = { requests: [], session: null, password: PASSWORD, port: 0, close: () => {} };
  let logins = 0;
  const gates = new Map();
  fake.hold = (route) => {
    const gate = {};
    gate.arrived = new Promise((resolve) => (gate.arrive = resolve));
    gate.released = new Promise((resolve) => (gate.release = resolve));
    gates.set(route, gate);
    return gate;
  };

  const answers = {
    "GET /health": () => ({ status: "healthy", gateway: "running" }),
    "GET /api/auth/status": () => ({ authEnabled: true }),
    "POST /api/auth/logout": () => ({ ok: true }),
    ...Object.fromEntries(Object.entries(routes).map(([route, body]) => [route, () => body])),
  };

  const server = http.createServer(async (req, res) => {
    let text = "";
    for await (const chunk of req) text += chunk;
    const { pathname } = new URL(req.url, "http://localhost");
    const body = text ? JSON.parse(text) : undefined;
    const route = `${req.method} ${pathname}`;
    fake.onSocket?.(req.socket);
    fake.requests.push({ route, url: req.url, body, cookie: req.headers.cookie });
    const gate = gates.get(route);
    if (gate) {
      gates.delete(route);
      gate.arrive();
      if ((await gate.released) === "drop") return req.socket.destroy();
    }

    const send = (status, payload, headers = {}) => {
      res.writeHead(status, { "Content-Type": "application/json", ...headers });
      res.end(typeof payload === "string" ? payload : JSON.stringify(payload));
    };
    if (pathname === "/api/auth/login") {
      if (body.password !== fake.password) return send(401, { ok: false, error: "Invalid credentials" });
      fake.session = `setup_token=session-${++logins}`;
      return send(200, { ok: true }, { "Set-Cookie": `${fake.session}; HttpOnly; Path=/` });
    }
    if (!PUBLIC.includes(pathname) && (!fake.session || req.headers.cookie !== fake.session)) {
      return send(401, { error: "Unauthorized" });
    }
    if (pathname === "/instance-proof" && fake.key) {
      const headers = {
        ...(fake.closeAfterProof && { Connection: "close" }),
        ...(fake.cookieWithProof && { "Set-Cookie": fake.cookieWithProof }),
      };
      return send(200, { proof: proofFor(fake.key, req.url, req.socket) }, headers);
    }
    const answer = answers[`${req.method} ${pathname}`];
    return answer ? send(200, answer()) : send(404, { error: "Not found" });
  });
  await new Promise((resolve, reject) => server.once("error", reject).listen(port, host, resolve));
  fake.port = server.address().port;
  let forget = () => {};
  fake.prove = () => {
    fake.key = crypto.randomBytes(32).toString("hex");
    forget = writeInstall(fake.key, fake.port);
  };
  fake.close = () =>
    new Promise((resolve) => {
      forget();
      forget = () => {};
      server.close(resolve);
      server.closeAllConnections();
    });
  return fake;
}
