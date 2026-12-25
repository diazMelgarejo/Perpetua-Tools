/** Handing tasks to the local models: backend choice, model choice, limits and secrets. */
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { after, before, beforeEach, describe, it } from "node:test";

/** A model server speaking the parts of the Ollama and LM Studio APIs the clients use. */
async function startModelServer(models) {
  const state = { models, broken: false, asked: [], prompts: [] };
  const server = http.createServer(async (req, res) => {
    let text = "";
    for await (const chunk of req) text += chunk;
    if (req.method === "GET") {
      const names = state.models;
      res.end(JSON.stringify({ models: names.map((name) => ({ name })), data: names.map((id) => ({ id })) }));
      return;
    }
    const { model, messages = [] } = JSON.parse(text);
    state.asked.push(model);
    state.prompts.push(messages.map(({ content }) => content).join("\n"));
    res.statusCode = state.broken || !state.models.includes(model) ? 500 : 200;
    res.end(JSON.stringify({ choices: [{ message: { content: `answer from ${model}` } }] }));
  });
  await new Promise((resolve) => server.listen(0, "localhost", resolve));
  return { state, url: `http://localhost:${server.address().port}`, close: () => server.close() };
}

let ollama;
let lmstudio;
let root;
let client;
let orchestrator;

before(async () => {
  ollama = await startModelServer(["chat-model"]);
  lmstudio = await startModelServer(["text-embedding-small", "lm-chat"]);
  root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "delegation-")));
  // Both modules read their configuration when they load.
  Object.assign(process.env, {
    OLLAMA_BASE_URL: ollama.url,
    OLLAMA_MODELS: "chat-model",
    LMSTUDIO_BASE_URL: lmstudio.url,
    ALPHACLAW_ROOT: root,
  });
  client = await import("../src/client.ts");
  orchestrator = await import("../src/orchestrator.ts");
  fs.writeFileSync(path.join(root, "small.js"), "export const a = 1;\n");
  fs.writeFileSync(path.join(root, "long.js"), "x".repeat(client.MAX_FILE_CHARS + 1));
});
after(() => {
  ollama.close();
  lmstudio.close();
  fs.rmSync(root, { recursive: true, force: true });
});
beforeEach(() => {
  for (const { state } of [ollama, lmstudio]) Object.assign(state, { broken: false, asked: [], prompts: [] });
});

const ask = (task) => orchestrator.delegateCodeQuestion({ filePath: "small.js", question: "What?", ...task });

describe("backend choice", () => {
  it("a requested backend is used", async () => {
    const result = await ask({ backend: "lmstudio" });
    assert.deepEqual([result.ok, result.backend], [true, "lmstudio"]);
    assert.equal(ollama.state.asked.length, 0);
  });

  it("a requested backend that fails is not silently replaced", async () => {
    lmstudio.state.broken = true;
    const result = await ask({ backend: "lmstudio" });
    assert.equal(result.ok, false);
    assert.equal(ollama.state.asked.length, 0);
  });

  it("without a request, the other backend is the fallback", async () => {
    ollama.state.broken = true;
    const result = await ask({});
    assert.deepEqual([result.ok, result.backend], [true, "lmstudio"]);
  });
});

describe("model choice", () => {
  it("an embedding model is never asked to chat", async () => {
    assert.equal(await new client.LMStudioClient().resolveModel(), "lm-chat");
    const embedding = new client.OllamaClient({ baseUrl: lmstudio.url, models: ["text", "missing"] });
    assert.equal(await embedding.resolveModel(), "lm-chat");
  });

  it("a model that has gone away is looked up again after one failure", async () => {
    const agent = new client.LMStudioClient();
    await agent.complete({ prompt: "hi" });
    lmstudio.state.models = ["replacement"];
    try {
      await assert.rejects(agent.complete({ prompt: "hi" }));
      assert.equal((await agent.complete({ prompt: "hi" })).model, "replacement");
    } finally {
      lmstudio.state.models = ["text-embedding-small", "lm-chat"];
    }
  });
});

describe("files", () => {
  it("`truncated` is true when the model saw only part of the file", async () => {
    assert.equal((await ask({})).truncated, false);
    assert.equal((await ask({ filePath: "long.js" })).truncated, true);
  });

  it(".env files are refused, their templates are not", () => {
    for (const name of [".env", ".env.local", ".env.example"]) fs.writeFileSync(path.join(root, name), "A=1\n");
    assert.match(orchestrator.readFileSafe(".env").error, /secrets file/);
    assert.match(orchestrator.readFileSafe(".env.local").error, /secrets file/);
    assert.equal(orchestrator.readFileSafe(".env.example").ok, true);
  });

  it("a folder name cannot run a command", async () => {
    const name = "sub $(touch injected) `touch injected`";
    fs.mkdirSync(path.join(root, name));
    fs.writeFileSync(path.join(root, name, "one.js"), "1;\n");
    const result = await orchestrator.delegateCodeReview({ dirPath: name, objective: "Summarize" });
    assert.deepEqual([result.ok, result.fileCount], [true, 1]);
    assert.equal(fs.existsSync(path.join(root, "injected")), false);
  });

  it("redaction covers named API keys and newer key formats", () => {
    const key = `sk-proj-${"a1_".repeat(10)}`;
    const text = orchestrator.redactLogText(`OPENAI_API_KEY=short\nexport GITHUB_TOKEN=x\nused ${key}\nport = 1`);
    assert.equal(text, "OPENAI_API_KEY=[REDACTED]\nexport GITHUB_TOKEN=[REDACTED]\nused [REDACTED]\nport = 1");
  });
});
