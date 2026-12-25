/** A stand-in for AlphaClaw that answers with its real payload shapes and login rules. */
import http from "node:http";

export const PASSWORD = "test-password";

const PUBLIC = ["/health", "/api/auth/status", "/api/auth/login", "/api/auth/logout"];

/** Routes are `"METHOD /path": body`. Every request is recorded in `requests`. */
export async function startFakeAlphaClaw(routes = {}) {
  const fake = { requests: [], session: null, password: PASSWORD, port: 0, close: () => {} };
  let logins = 0;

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
    fake.requests.push({ route: `${req.method} ${pathname}`, url: req.url, body });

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
    const answer = answers[`${req.method} ${pathname}`];
    return answer ? send(200, answer()) : send(404, { error: "Not found" });
  });
  await new Promise((resolve) => server.listen(0, "localhost", resolve));
  fake.port = server.address().port;
  fake.close = () => new Promise((resolve) => server.close(resolve));
  return fake;
}
