/**
 * Clients for the local model servers, Ollama and LM Studio.
 *
 * The orchestrator uses them to hand code reading and patch drafting to local models.
 * Configure through the environment or the constructors; no dependencies.
 */
import http from "node:http";
import https from "node:https";
import os from "node:os";

// ─── Types ────────────────────────────────────────────────────────────────────

export type Backend = "ollama" | "lmstudio";

export interface CompletionOptions {
  prompt: string;
  systemPrompt?: string;
  maxTokens?: number;
  temperature?: number;
}
export interface RoutedCompletionOptions extends CompletionOptions {
  /** Use only this backend, with no fallback to the other. */
  backend?: Backend;
}
export interface Completion {
  ok: true;
  model: string;
  backend: Backend;
  text: string;
  raw?: unknown;
}
export interface FailedCompletion {
  ok: false;
  text: "";
  error: string;
  errors: string[];
  model?: undefined;
  backend?: undefined;
}
export interface BackendStatus {
  ok: boolean;
  backend?: Backend;
  model?: string;
  baseUrl?: string;
  error?: string;
}
export interface LoadedModel {
  id: string;
  model: string;
  backend: Backend;
  baseUrl: string;
  loaded: boolean;
  callable: boolean;
  object?: string;
  owned_by?: string;
  chatCompletionsUrl?: string;
}
export interface ModelInventory {
  /** Model names per backend. */
  ollama: string[];
  lmstudio: string[];
  loaded: Record<Backend, LoadedModel[]>;
  callable: LoadedModel[];
  errors: Partial<Record<Backend, string>>;
}
export interface ClientOptions {
  baseUrl?: string;
  timeoutMs?: number;
}
export interface OllamaOptions extends ClientOptions {
  /** Preferred models, best first. */
  models?: string[];
}
export interface LocalAgentOptions {
  ollama?: OllamaOptions;
  lmstudio?: ClientOptions;
  preferenceOrder?: Backend[];
}
export interface CodeQuestion {
  filePath: string;
  fileContent: string;
  question: string;
  backend?: Backend;
}
export interface CodeEditRequest {
  filePath: string;
  fileContent: string;
  instruction: string;
  backend?: Backend;
}
export interface CodeEditProposal {
  ok: boolean;
  /** A unified diff, or null when the model says nothing needs to change. */
  proposedPatch?: string | null;
  explanation?: string;
  model?: string;
  backend?: Backend;
  error?: string;
}

// ─── Configuration ────────────────────────────────────────────────────────────

const csvValues = (value?: string | null): string[] =>
  (value ?? "").split(",").map((entry) => entry.trim()).filter(Boolean);

export const firstCsvValue = (value?: string | null): string => csvValues(value)[0] ?? "";

const env = process.env;

/**
 * This machine's IPv4 loopback address, as the system reports it. The name "localhost" can lead to
 * another program on the IPv6 loopback, so it is only used where the system reports no address.
 */
const LOOPBACK =
  Object.values(os.networkInterfaces())
    .flatMap((all) => all ?? [])
    .find(({ internal, family }) => internal && family === "IPv4")?.address ?? "localhost";

export const DEFAULTS = {
  ollama: {
    baseUrl: env.OLLAMA_BASE_URL || `http://${LOOPBACK}:11435`,
    models: csvValues(env.OLLAMA_MODELS || "glm-5.3-flash:cloud,qwen3.5:9b-mlx"),
    timeoutMs: Number.parseInt(env.OLLAMA_TIMEOUT_MS || "30000", 10),
  },
  lmstudio: {
    baseUrl:
      env.LMSTUDIO_BASE_URL ||
      firstCsvValue(env.LM_STUDIO_WIN_ENDPOINTS) ||
      env.LM_STUDIO_WIN_ENDPOINT ||
      `http://${LOOPBACK}:1234`,
    timeoutMs: Number.parseInt(env.LMSTUDIO_TIMEOUT_MS || "30000", 10),
  },
};

/** Longest file excerpt sent to a local model, in characters. */
export const MAX_FILE_CHARS = 12_000;

/** Embedding models are listed beside chat models but cannot answer a prompt. */
const canChat = (model: string): boolean => !/embed/i.test(model);

// ─── Helpers ──────────────────────────────────────────────────────────────────

const messageOf = (error: unknown): string =>
  error instanceof Error ? error.message : String(error);

const withoutTrailingSlash = (url: string): string => url.replace(/\/$/, "");

interface JsonResponse {
  ok: boolean;
  status: number;
  data: any;
}

function httpRequest(method: string, address: string, body: unknown, timeoutMs: number): Promise<JsonResponse> {
  return new Promise((resolve, reject) => {
    if (!URL.canParse(address)) {
      reject(new Error(`Invalid URL: ${address}`));
      return;
    }
    const url = new URL(address);
    const secure = url.protocol === "https:";
    const payload = body ? JSON.stringify(body) : null;

    const req = (secure ? https : http).request(
      {
        hostname: url.hostname,
        port: url.port || (secure ? 443 : 80),
        path: url.pathname + url.search,
        method,
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          ...(payload ? { "Content-Length": Buffer.byteLength(payload) } : {}),
        },
      },
      (res) => {
        const chunks: Buffer[] = [];
        res.on("data", (chunk: Buffer) => chunks.push(chunk));
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          const status = res.statusCode ?? 0;
          let data: unknown = text;
          try {
            data = JSON.parse(text);
          } catch {
            /* not JSON: hand back the text */
          }
          resolve({ ok: status >= 200 && status < 300, status, data });
        });
      }
    );
    req.setTimeout(timeoutMs, () => req.destroy(new Error(`Request timed out after ${timeoutMs}ms`)));
    req.on("error", (error) => reject(new Error(`HTTP ${method} ${address} failed: ${error.message}`)));
    if (payload) req.write(payload);
    req.end();
  });
}

/** Both servers accept the OpenAI chat format. */
function chatRequest(model: string, options: CompletionOptions) {
  const { prompt, systemPrompt, maxTokens = 2048, temperature = 0.2 } = options;
  return {
    model,
    messages: [
      ...(systemPrompt ? [{ role: "system", content: systemPrompt }] : []),
      { role: "user", content: prompt },
    ],
    max_tokens: maxTokens,
    temperature,
    stream: false,
  };
}

const chatText = (data: any): string => data?.choices?.[0]?.message?.content || "";

// ─── Backends ─────────────────────────────────────────────────────────────────

abstract class BackendClient {
  abstract readonly backend: Backend;
  readonly baseUrl: string;
  readonly timeoutMs: number;
  protected activeModel: string | null = null;

  constructor(options: ClientOptions, defaults: Required<ClientOptions>) {
    this.baseUrl = withoutTrailingSlash(options.baseUrl || defaults.baseUrl);
    this.timeoutMs = options.timeoutMs || defaults.timeoutMs;
  }

  abstract listModels(): Promise<string[]>;
  abstract resolveModel(): Promise<string>;
  protected abstract ask(model: string, options: CompletionOptions): Promise<Completion>;

  /** Answer with the resolved model. After a failure the model is looked up again next time. */
  async complete(options: CompletionOptions): Promise<Completion> {
    try {
      return await this.ask(await this.resolveModel(), options);
    } catch (error) {
      this.activeModel = null;
      throw error;
    }
  }

  protected send(method: string, urlPath: string, body: unknown = null): Promise<JsonResponse> {
    return httpRequest(method, `${this.baseUrl}${urlPath}`, body, this.timeoutMs);
  }

  /** Is the server up with a usable model? Never rejects. */
  async ping(): Promise<BackendStatus> {
    const { backend, baseUrl } = this;
    try {
      return { ok: true, model: await this.resolveModel(), backend, baseUrl };
    } catch (error) {
      return { ok: false, backend, baseUrl, error: messageOf(error) };
    }
  }
}

export class OllamaClient extends BackendClient {
  readonly backend = "ollama";
  readonly models: string[];

  constructor(options: OllamaOptions = {}) {
    super(options, DEFAULTS.ollama);
    this.models = options.models || DEFAULTS.ollama.models;
  }

  async listModels(): Promise<string[]> {
    const { ok, status, data } = await this.send("GET", "/api/tags");
    if (!ok) throw new Error(`Ollama listModels failed (${status})`);
    return (data.models || []).map((entry: any) => entry.name || entry.model || String(entry));
  }

  /** The first preferred model that is available, else any available model. */
  async resolveModel(): Promise<string> {
    if (this.activeModel) return this.activeModel;
    let available: string[];
    try {
      available = await this.listModels();
    } catch (error) {
      throw new Error(`Ollama not reachable at ${this.baseUrl}: ${messageOf(error)}`);
    }
    for (const preferred of this.models) {
      const family = preferred.split(":")[0]!;
      const match = available.find(
        (name) => name === preferred || (name.startsWith(family) && canChat(name))
      );
      if (match) return (this.activeModel = match);
    }
    const other = available.find(canChat);
    if (other) return (this.activeModel = other);
    throw new Error(`No preferred models (${this.models.join(", ")}) found in Ollama. Available: ${available.join(", ") || "none"}`);
  }

  /** Uses the OpenAI-style endpoint, then Ollama's own /api/generate if that fails. */
  protected async ask(model: string, options: CompletionOptions): Promise<Completion> {
    const { backend } = this;
    const chat = await this.send("POST", "/v1/chat/completions", chatRequest(model, options)).catch(() => null);
    if (chat?.ok) return { ok: true, model, backend, text: chatText(chat.data), raw: chat.data };

    const { prompt, systemPrompt, maxTokens = 2048, temperature = 0.2 } = options;
    const native = await this.send("POST", "/api/generate", {
      model,
      prompt: systemPrompt ? `${systemPrompt}\n\n${prompt}` : prompt,
      stream: false,
      options: { temperature, num_predict: maxTokens },
    });
    if (!native.ok) {
      throw new Error(`Ollama generate failed (${native.status}): ${JSON.stringify(native.data)}`);
    }
    return { ok: true, model, backend, text: native.data.response || "", raw: native.data };
  }
}

export class LMStudioClient extends BackendClient {
  readonly backend = "lmstudio";

  constructor(options: ClientOptions = {}) {
    super(options, DEFAULTS.lmstudio);
  }

  async listModels(): Promise<string[]> {
    return (await this.listModelDetails()).map((model) => model.id);
  }

  async listModelDetails(): Promise<LoadedModel[]> {
    const { ok, status, data } = await this.send("GET", "/v1/models");
    if (!ok) throw new Error(`LM Studio listModels failed (${status})`);
    return (data.data || []).map((entry: any) => {
      const id = entry?.id || String(entry);
      return {
        id,
        model: id,
        object: entry?.object || "model",
        owned_by: entry?.owned_by,
        backend: this.backend,
        baseUrl: this.baseUrl,
        chatCompletionsUrl: `${this.baseUrl}/v1/chat/completions`,
        loaded: true,
        callable: true,
      };
    });
  }

  async resolveModel(): Promise<string> {
    if (this.activeModel) return this.activeModel;
    let models: string[];
    try {
      models = await this.listModels();
    } catch (error) {
      throw new Error(`LM Studio not reachable at ${this.baseUrl}: ${messageOf(error)}`);
    }
    const model = models.find(canChat);
    if (!model) throw new Error("LM Studio has no models loaded that can chat");
    return (this.activeModel = model);
  }

  protected async ask(model: string, options: CompletionOptions): Promise<Completion> {
    const { ok, status, data } = await this.send("POST", "/v1/chat/completions", chatRequest(model, options));
    if (!ok) throw new Error(`LM Studio complete failed (${status}): ${JSON.stringify(data)}`);
    return { ok: true, model, backend: this.backend, text: chatText(data), raw: data };
  }
}

// ─── Both backends together ───────────────────────────────────────────────────

export class LocalAgentClient {
  readonly ollama: OllamaClient;
  readonly lmstudio: LMStudioClient;
  private readonly preferenceOrder: Backend[];

  constructor(options: LocalAgentOptions = {}) {
    this.ollama = new OllamaClient(options.ollama);
    this.lmstudio = new LMStudioClient(options.lmstudio);
    this.preferenceOrder = options.preferenceOrder || ["ollama", "lmstudio"];
  }

  /** Ask the chosen backend, or each in order of preference until one answers. Never rejects. */
  async complete(options: RoutedCompletionOptions): Promise<Completion | FailedCompletion> {
    const errors: string[] = [];
    for (const backend of options.backend ? [options.backend] : this.preferenceOrder) {
      try {
        return await this[backend].complete(options);
      } catch (error) {
        errors.push(`${backend}: ${messageOf(error)}`);
      }
    }
    return { ok: false, text: "", errors, error: `All backends failed:\n  ${errors.join("\n  ")}` };
  }

  async healthCheck(): Promise<Record<Backend, BackendStatus> & { anyAvailable: boolean }> {
    const [ollama, lmstudio] = await Promise.all([this.ollama.ping(), this.lmstudio.ping()]);
    return { ollama, lmstudio, anyAvailable: ollama.ok || lmstudio.ok };
  }

  /** Models on both backends; one that cannot be reached is reported under `errors`. */
  async listAllModels(): Promise<ModelInventory> {
    const [ollama, lmstudio] = await Promise.allSettled([
      this.ollama.listModels(),
      this.lmstudio.listModelDetails(),
    ]);
    const loaded: Record<Backend, LoadedModel[]> = { ollama: [], lmstudio: [] };
    const errors: ModelInventory["errors"] = {};

    if (ollama.status === "fulfilled") {
      const { backend, baseUrl } = this.ollama;
      loaded.ollama = ollama.value.map((id) => ({ id, model: id, backend, baseUrl, loaded: true, callable: true }));
    } else {
      errors.ollama = messageOf(ollama.reason);
    }
    if (lmstudio.status === "fulfilled") loaded.lmstudio = lmstudio.value;
    else errors.lmstudio = messageOf(lmstudio.reason);

    return {
      ollama: loaded.ollama.map((model) => model.id),
      lmstudio: loaded.lmstudio.map((model) => model.id),
      loaded,
      callable: [...loaded.ollama, ...loaded.lmstudio].filter((model) => model.callable),
      errors,
    };
  }
}

// ─── Code tasks ───────────────────────────────────────────────────────────────

const filePrompt = (filePath: string, content: string, task: string): string =>
  [`File: ${filePath}`, "```", content.slice(0, MAX_FILE_CHARS), "```", "", task].join("\n");

export function askLocalAgentAboutCode(client: LocalAgentClient, request: CodeQuestion) {
  return client.complete({
    systemPrompt:
      "You are a code analysis assistant. Read the provided source file carefully. " +
      "Answer the question concisely and accurately. " +
      "Output only the answer — no preamble, no apologies.",
    prompt: filePrompt(request.filePath, request.fileContent, `Question: ${request.question}`),
    maxTokens: 1024,
    temperature: 0.1,
    backend: request.backend,
  });
}

/** Ask for a patch. Nothing is applied: the caller reviews the diff first. */
export async function proposeCodeEdit(
  client: LocalAgentClient,
  request: CodeEditRequest
): Promise<CodeEditProposal> {
  const result = await client.complete({
    systemPrompt:
      "You are a code editing assistant. You will be given a source file and an instruction. " +
      "Respond with ONLY a unified diff (patch format) showing the minimal change needed. " +
      "Do not include explanations before or after the diff. " +
      "If no change is needed, respond with the single word: NOCHANGE",
    prompt: filePrompt(request.filePath, request.fileContent, `Instruction: ${request.instruction}`),
    maxTokens: 2048,
    temperature: 0.1,
    backend: request.backend,
  });
  if (!result.ok) return { ok: false, error: result.error };

  const text = result.text.trim();
  if (text === "NOCHANGE") return { ok: true, proposedPatch: null, explanation: "No change needed" };

  const fenced = text.match(/```(?:diff|patch)?\n([\s\S]+?)```/);
  return { ok: true, proposedPatch: fenced?.[1] ?? text, model: result.model, backend: result.backend };
}
