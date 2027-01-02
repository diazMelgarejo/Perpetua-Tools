/**
 * Which AlphaClaw install is this? Used before a stored password is sent and before a stop.
 *
 * At each start AlphaClaw writes a new random key, its PID, port, version and program folder to a private
 * file in its data folder. The server that holds the key can sign a nonce with it; another install
 * cannot. The signature covers the address and port that the server was reached on, so a program
 * in between cannot pass the question on. AlphaClaw's side: lib/server/instance-proof.js.
 */
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { ALPHACLAW_ROOT, alphaclawDataDir } from "./install.ts";

const INSTANCE_FILE = "alphaclaw-instance.json";
const PROOF_CONTEXT = "alphaclaw-instance-v1";
const HEX_256 = /^[0-9a-f]{64}$/;

export interface Instance {
  key: string;
  /** The process that holds the key, so a valid proof also says which PID answered. */
  pid?: number;
  /** It runs from the checkout we expect. */
  fromCheckout: boolean;
  version?: unknown;
  /** Where the server listens, as a client on this machine reaches it. */
  address?: string;
  port: number;
}
/** The running install to expect, or the reason not to trust any. */
export type ExpectedInstance = { instance: Instance } | { refusal: string };

const refusal = (reason: string) => ({ refusal: reason });

function readJson(file: string): any {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return undefined;
  }
}

function sameFolder(one: string, other: string): boolean {
  try {
    // The native form also settles letter case and short names on Windows.
    return fs.realpathSync.native(one) === fs.realpathSync.native(other);
  } catch {
    return false;
  }
}

const currentCheckout = (): string => process.env.ALPHACLAW_ROOT || ALPHACLAW_ROOT;

/** The install that last started on the data folder, whichever it is. */
export function recordedInstance(checkout = currentCheckout()): ExpectedInstance {
  const file = path.join(alphaclawDataDir(), INSTANCE_FILE);
  if (!fs.existsSync(file)) {
    return refusal("no AlphaClaw that can prove its install has started on the data folder; update or restart it");
  }
  const record = readJson(file);
  if (!HEX_256.test(record?.key) || !Number.isInteger(record.port) || typeof record.appDir !== "string") {
    return refusal(`${INSTANCE_FILE} in the data folder is damaged; restart AlphaClaw`);
  }
  const { key, address, port, version } = record;
  const pid = Number.isInteger(record.pid) && record.pid > 0 ? record.pid : undefined;
  return { instance: { key, pid, address, port, version, fromCheckout: sameFolder(record.appDir, checkout) } };
}

/** The recorded install, if it is the checkout we expect in the version it has now. */
export function expectedInstance(): ExpectedInstance {
  const recorded = recordedInstance();
  if ("refusal" in recorded) return recorded;
  if (!recorded.instance.fromCheckout) {
    return refusal("the data folder is used by an AlphaClaw from another folder than ALPHACLAW_ROOT");
  }
  if (recorded.instance.version !== readJson(path.join(currentCheckout(), "package.json"))?.version) {
    return refusal("AlphaClaw was updated after it started; restart it");
  }
  return recorded;
}

/** Has the server signed something, right or wrong? A version without the proof has not. */
export const isProof = (proof: unknown): proof is string => typeof proof === "string" && HEX_256.test(proof);

export const newNonce = (): string => crypto.randomBytes(32).toString("hex");

/** Does `proof` answer `nonce` for the server at the other end of this connection? */
export function isProofFor(
  { key }: Instance,
  nonce: string,
  proof: unknown,
  { address, port }: { address?: string; port?: number }
): boolean {
  if (!isProof(proof)) return false;
  // An IPv4 connection to a dual-stack server can read ::ffff:a.b.c.d on one side only.
  const plain = (address ?? "").replace(/^::ffff:/i, "");
  const expected = crypto
    .createHmac("sha256", Buffer.from(key, "hex"))
    .update(JSON.stringify([PROOF_CONTEXT, nonce, plain, port]))
    .digest();
  return crypto.timingSafeEqual(Buffer.from(proof, "hex"), expected);
}
