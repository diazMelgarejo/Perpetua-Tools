/**
 * Does this process hold that listening port? Used before a stop, for an AlphaClaw that is too old
 * to prove itself: the operating system knows whose answer came from the port.
 *
 * Read-only. Anything unknown (another system, a missing tool, no permission) counts as "no".
 */
import childProcess from "node:child_process";
import fs from "node:fs";
import path from "node:path";

/** `owner` is a PID, or on Linux the inode of the socket. */
export interface Listener {
  address: string;
  owner: string;
}

/** `0.0.0.0`, `::` and `*` in the forms the tools print: every address of this machine. */
const isWildcard = (address: string): boolean => /^(\*|[0.:]+)$/.test(address);
const unwrap = (address: string): string => address.replace(/^\[|\]$/g, "").replace(/^::ffff:/i, "");

/** `netstat -ano`. A listener has no peer (port 0); the state itself is translated by Windows. */
export function windowsListeners(text: string, port: number): Listener[] {
  const line = /^\s*TCP\s+(\S+):(\d+)\s+[[\]0.:]+:0\s+.*?(\d+)\s*$/;
  return text.split("\n").flatMap((entry) => {
    const [, address = "", local, owner = ""] = line.exec(entry) ?? [];
    return Number(local) === port ? [{ address: unwrap(address), owner }] : [];
  });
}

/** `lsof -Fpn`: a `p<pid>` line, then an `n<address>:<port>` line for each of its sockets. */
export function macListeners(text: string, port: number): Listener[] {
  let owner = "";
  return text.split("\n").flatMap((entry) => {
    if (entry.startsWith("p")) owner = entry.slice(1).trim();
    const [, address = "", local] = /^n(\S+):(\d+)$/.exec(entry.trim()) ?? [];
    return Number(local) === port ? [{ address: unwrap(address), owner }] : [];
  });
}

/** `/proc/net/tcp` and `tcp6`: addresses as 32-bit words in host (little-endian) order. */
export function linuxListeners(text: string, port: number): Listener[] {
  return text.split("\n").flatMap((entry) => {
    const [, local = "", , state, , , , , , inode = ""] = entry.trim().split(/\s+/);
    const [hex = "", localPort = ""] = local.split(":");
    if (state !== "0A" || Number.parseInt(localPort, 16) !== port) return [];
    const bytes = hex.match(/.{8}/g)!.flatMap((word) => word.match(/../g)!.reverse());
    const mapped = bytes.length === 16 && /^0{20}ffff/i.test(bytes.join(""));
    const isV4 = bytes.length === 4 || mapped;
    const address = isV4
      ? bytes.slice(-4).map((byte) => Number.parseInt(byte, 16)).join(".")
      : bytes.join("").replace(/.{4}(?!$)/g, "$&:");
    return [{ address, owner: inode }];
  });
}

/** Who receives a connection to `address`: a listener on exactly that address, else on all of them. */
export function ownersOf(listeners: Listener[], address: string): string[] {
  const exact = listeners.filter((one) => one.address === unwrap(address));
  const serving = exact.length ? exact : listeners.filter((one) => isWildcard(one.address));
  return [...new Set(serving.map(({ owner }) => owner))];
}

function run(file: string, args: string[]): Promise<string> {
  return new Promise((resolve) => {
    const options = { encoding: "latin1", timeout: 5000, windowsHide: true, maxBuffer: 16 << 20 } as const;
    childProcess.execFile(file, args, options, (_error, stdout) => resolve(stdout ?? ""));
  });
}

function socketsOf(pid: number): Set<string> {
  const folder = `/proc/${pid}/fd`;
  const inodes = new Set<string>();
  for (const name of fs.readdirSync(folder)) {
    try {
      const [, inode] = /^socket:\[(\d+)\]$/.exec(fs.readlinkSync(path.join(folder, name))) ?? [];
      if (inode) inodes.add(inode);
    } catch {
      /* closed in the meantime */
    }
  }
  return inodes;
}

/** Is `pid` the only process that receives connections to this address and port? */
export async function isListening(pid: number, address: string, port: number): Promise<boolean> {
  try {
    if (process.platform === "linux") {
      const tables = ["/proc/net/tcp", "/proc/net/tcp6"].filter((file) => fs.existsSync(file));
      const text = tables.map((file) => fs.readFileSync(file, "utf8")).join("\n");
      const owners = ownersOf(linuxListeners(text, port), address);
      const sockets = socketsOf(pid);
      return owners.length > 0 && owners.every((inode) => sockets.has(inode));
    }
    let listeners: Listener[] = [];
    if (process.platform === "win32") {
      const netstat = path.join(process.env.SystemRoot || "C:\\Windows", "System32", "NETSTAT.EXE");
      listeners = windowsListeners(await run(netstat, ["-ano"]), port);
    } else if (process.platform === "darwin") {
      const args = ["-nP", `-iTCP:${port}`, "-sTCP:LISTEN", "-Fpn"];
      listeners = macListeners(await run("/usr/sbin/lsof", args), port);
    }
    const owners = ownersOf(listeners, address);
    return owners.length === 1 && owners[0] === String(pid);
  } catch {
    return false;
  }
}
