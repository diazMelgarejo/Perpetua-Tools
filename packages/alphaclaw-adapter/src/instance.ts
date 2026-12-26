/**
 * Which AlphaClaw install is this? Used before a stored password is sent.
 *
 * At each start AlphaClaw writes a new random key, its port, version and program folder to a private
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

/** The install that last started on the data folder, if it is the checkout we expect. */
export function expectedInstance(): ExpectedInstance {
  const checkout = process.env.ALPHACLAW_ROOT || ALPHACLAW_ROOT;
  const file = path.join(alphaclawDataDir(), INSTANCE_FILE);
  if (!fs.existsSync(file)) {
    return refusal("no AlphaClaw that can prove its install has started on the data folder; update or restart it");
  }
  const record = readJson(file);
  if (!HEX_256.test(record?.key) || !Number.isInteger(record.port) || typeof record.appDir !== "string") {
    return refusal(`${INSTANCE_FILE} in the data folder is damaged; restart AlphaClaw`);
  }
  if (!sameFolder(record.appDir, checkout)) {
    return refusal("the data folder is used by an AlphaClaw from another folder than ALPHACLAW_ROOT");
  }
  if (record.version !== readJson(path.join(checkout, "package.json"))?.version) {
    return refusal("AlphaClaw was updated after it started; restart it");
  }
  return { instance: { key: record.key, address: record.address, port: record.port } };
}

export const newNonce = (): string => crypto.randomBytes(32).toString("hex");

/** Does `proof` answer `nonce` for the server at the other end of this connection? */
export function isProofFor(
  { key }: Instance,
  nonce: string,
  proof: unknown,
  { address, port }: { address?: string; port?: number }
): boolean {
  if (typeof proof !== "string" || !HEX_256.test(proof)) return false;
  // An IPv4 connection to a dual-stack server can read ::ffff:a.b.c.d on one side only.
  const plain = (address ?? "").replace(/^::ffff:/i, "");
  const expected = crypto
    .createHmac("sha256", Buffer.from(key, "hex"))
    .update(JSON.stringify([PROOF_CONTEXT, nonce, plain, port]))
    .digest();
  return crypto.timingSafeEqual(Buffer.from(proof, "hex"), expected);
}
