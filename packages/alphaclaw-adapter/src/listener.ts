/**
 * Does this process hold that listening port? Used before a stop, for an AlphaClaw that is too old
 * to prove itself: the operating system knows whose answer came from the port.
 *
 * Read-only. Anything unknown (another system, a missing tool, no permission) counts as "no".
 */
import childProcess from "node:child_process";
import fs from "node:fs";
import { SocketAddress, isIPv4, isIPv6 } from "node:net";
import path from "node:path";

/** `owner` is a PID, or on Linux the inode of the socket. */
export interface Listener {
  address: string;
  owner: string;
}

/** Every address of this machine, for one family. */
const ANY_4 = [0, 0, 0, 0].join(".");
const ANY_6 = "::";

/** One spelling per address: no brackets, short IPv6, and plain IPv4 where it is mapped into IPv6. */
function plain(text: string): string {
  const address = text.replace(/^\[|\]$/g, "").toLowerCase();
  // SocketAddress would drop the zone, which tells two networks apart.
  if (!isIPv6(address) || address.includes("%")) return address;
  return new SocketAddress({ address, family: "ipv6" }).address.replace(/^::ffff:(?=.*\.)/, "");
}

/** `netstat -ano`. A listener has no peer (port 0); the state itself is translated by Windows. */
export function windowsListeners(text: string, port: number): Listener[] {
  const line = /^\s*TCP\s+(\S+):(\d+)\s+[[\]0.:]+:0\s+.*?(\d+)\s*$/;
  return text.split("\n").flatMap((entry) => {
    const [, address = "", local, owner = ""] = line.exec(entry) ?? [];
    return Number(local) === port ? [{ address: plain(address), owner }] : [];
  });
}

/**
 * `lsof -Fptn`: a `p<pid>` line, then for each of its sockets an `f`, a `t<family>` and an
 * `n<address>:<port>` line. All addresses are `*` in both families.
 */
export function macListeners(text: string, port: number): Listener[] {
  let owner = "";
  let family = "";
  return text.split("\n").flatMap((entry) => {
    if (entry.startsWith("p")) owner = entry.slice(1).trim();
    if (entry.startsWith("f")) family = "";
    if (entry.startsWith("t")) family = entry.slice(1).trim();
    const [, address = "", local] = /^n(\S+):(\d+)$/.exec(entry.trim()) ?? [];
    if (Number(local) !== port) return [];
    if (address !== "*") return [{ address: plain(address), owner }];
    // Without a family it may be either: more candidates can only lead to a refusal.
    const wildcards = { IPv4: [ANY_4], IPv6: [ANY_6] }[family] ?? [ANY_4, ANY_6];
    return wildcards.map((any) => ({ address: any, owner }));
  });
}

/** `/proc/net/tcp` and `tcp6`: addresses as 32-bit words in host (little-endian) order. */
export function linuxListeners(text: string, port: number): Listener[] {
  return text.split("\n").flatMap((entry) => {
    const [, local = "", , state, , , , , , inode = ""] = entry.trim().split(/\s+/);
    const [hex = "", localPort = ""] = local.split(":");
    if (state !== "0A" || Number.parseInt(localPort, 16) !== port) return [];
    const bytes = hex.match(/.{8}/g)!.flatMap((word) => word.match(/../g)!.reverse());
    const address = bytes.length === 4
      ? bytes.map((byte) => Number.parseInt(byte, 16)).join(".")
      : bytes.join("").replace(/.{4}(?!$)/g, "$&:");
    return [{ address: plain(address), owner: inode }];
  });
}

/**
 * Who receives a connection to `address`: a listener on exactly that address, else on all addresses
 * of its family. IPv4 can also arrive at a listener on all IPv6 addresses, as Node opens by default.
 */
export function ownersOf(listeners: Listener[], address: string): string[] {
  const wanted = plain(address);
  for (const candidate of [wanted, ...(isIPv4(wanted) ? [ANY_4, ANY_6] : [ANY_6])]) {
    const serving = listeners.filter((one) => plain(one.address) === candidate);
    if (serving.length) return [...new Set(serving.map(({ owner }) => owner))];
  }
  return [];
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
      const args = ["-nP", `-iTCP:${port}`, "-sTCP:LISTEN", "-Fptn"];
      listeners = macListeners(await run("/usr/sbin/lsof", args), port);
    }
    const owners = ownersOf(listeners, address);
    return owners.length === 1 && owners[0] === String(pid);
  } catch {
    return false;
  }
}
