/** Whose listening port is it? The three systems' own formats, and this machine for real. */
import assert from "node:assert/strict";
import net from "node:net";
import os from "node:os";
import { describe, it } from "node:test";
import { isListening, linuxListeners, macListeners, ownersOf, windowsListeners } from "../src/listener.ts";
import { LOOPBACK_ADDRESS } from "./fake-alphaclaw.mjs";

const ANY = "0.0.0.0";
/** From the documentation range; no machine has it. */
const SOME_IPV6 = "2001:db8::1";
/** The IPv6 loopback address, where this machine has one. A link-local one has a scope. */
const LOOPBACK_6 = Object.values(os.networkInterfaces())
  .flat()
  .find(({ internal, family, scopeid }) => internal && family === "IPv6" && !scopeid)?.address;
const hex = [...LOOPBACK_ADDRESS.split(".")].reverse().map((part) => Number(part).toString(16).padStart(2, "0")).join("").toUpperCase();

describe("listeners", () => {
  it("reads netstat, also when Windows translates the state", () => {
    const text = [
      `  TCP    ${LOOPBACK_ADDRESS}:3000   ${ANY}:0   LISTENING   41`,
      `  TCP    ${ANY}:3000   ${ANY}:0   ABH\u00d6REN   42`,
      `  TCP    [::]:3000   [::]:0   LISTENING   43`,
      `  TCP    ${LOOPBACK_ADDRESS}:3000   ${LOOPBACK_ADDRESS}:5000   ESTABLISHED   44`,
      `  TCP    ${LOOPBACK_ADDRESS}:30001   ${ANY}:0   LISTENING   45`,
      `  UDP    ${ANY}:3000   *:*   46`,
    ].join("\r\n");
    assert.deepEqual(windowsListeners(text, 3000).map(({ owner }) => owner), ["41", "42", "43"]);
    assert.deepEqual(ownersOf(windowsListeners(text, 3000), LOOPBACK_ADDRESS), ["41"]);
  });

  it("reads lsof", () => {
    const text = `p41\nf20\ntIPv4\nn${LOOPBACK_ADDRESS}:3000\np42\nf21\ntIPv4\nn*:3000\nf22\ntIPv6\nn[fe80::1]:3000\nf23\nn*:30001\n`;
    assert.deepEqual(macListeners(text, 3000).map(({ owner }) => owner), ["41", "42", "42"]);
    assert.deepEqual(ownersOf(macListeners(text, 3000), LOOPBACK_ADDRESS), ["41"]);
  });

  it("reads /proc/net/tcp and tcp6", () => {
    const row = (address, state, inode) => `   0: ${address}:0BB8 00000000:0000 ${state} 00000000:00000000 00:00000000 00000000  1000        0 ${inode} 1 0 100 0`;
    const text = [
      "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode",
      row(hex, "0A", 41),
      row("00000000", "0A", 42),
      row(hex, "01", 43),
      row("0".repeat(32), "0A", 44),
      row(`${"0".repeat(16)}FFFF0000${hex}`, "0A", 45),
    ].join("\n");
    assert.deepEqual(linuxListeners(text, 3000).map(({ owner }) => owner), ["41", "42", "44", "45"]);
    assert.deepEqual(ownersOf(linuxListeners(text, 3000), LOOPBACK_ADDRESS), ["41", "45"]);
    assert.deepEqual(ownersOf(linuxListeners(row("00000000", "0A", 42), 3000), LOOPBACK_ADDRESS), ["42"]);
  });

  // One owner on all IPv4 addresses and one on all IPv6 addresses, in each system's own format.
  const tcp = (address, inode) => `0: ${address}:0BB8 0:0 0A 0:0 0:0 0 1000 0 ${inode}`;
  const SPLIT = {
    netstat: [`  TCP    ${ANY}:3000   ${ANY}:0   LISTENING   41`, `  TCP    [::]:3000   [::]:0   LISTENING   42`],
    lsof: ["p41\nf20\ntIPv4\nn*:3000", "p42\nf20\ntIPv6\nn*:3000"],
    proc: [tcp("0".repeat(8), 41), tcp("0".repeat(32), 42)],
  };
  const READ = { netstat: windowsListeners, lsof: macListeners, proc: linuxListeners };
  for (const [format, [four, six]] of Object.entries(SPLIT)) {
    it(`gives a connection to the wildcard that can receive it (${format})`, () => {
      const owners = (text, address) => ownersOf(READ[format](text, 3000), address);
      assert.deepEqual(owners(`${four}\n${six}`, LOOPBACK_ADDRESS), ["41"]);
      assert.deepEqual(owners(`${four}\n${six}`, SOME_IPV6), ["42"]);
      // One socket on all IPv6 addresses usually serves IPv4 as well; the reverse does not exist.
      assert.deepEqual(owners(six, LOOPBACK_ADDRESS), ["42"]);
      assert.deepEqual(owners(four, SOME_IPV6), []);
    });
  }

  it("compares IPv6 addresses by value", () => {
    const text = tcp(`B80D0120${"0".repeat(16)}01000000`, 41);
    assert.deepEqual(ownersOf(linuxListeners(text, 3000), SOME_IPV6), ["41"]);
    const listeners = [{ address: "FE80:0:0:0:0:0:0:A", owner: "7" }, { address: "fe80::a%4", owner: "8" }];
    assert.deepEqual(ownersOf(listeners, "[fe80::a]"), ["7"]);
    assert.deepEqual(ownersOf(listeners, "fe80::a%4"), ["8"]);
    const mapped = [{ address: `::ffff:${LOOPBACK_ADDRESS}`, owner: "9" }];
    assert.deepEqual(ownersOf(mapped, LOOPBACK_ADDRESS), ["9"]);
  });

  for (const [family, address, skip] of [["IPv4", LOOPBACK_ADDRESS, false], ["IPv6", LOOPBACK_6, !LOOPBACK_6]]) {
    it(`finds this process on its own ${family} port, and no other`, { skip }, async () => {
      const server = net.createServer();
      await new Promise((resolve) => server.listen(0, address, resolve));
      const { port } = server.address();
      try {
        assert.equal(await isListening(process.pid, address, port), true);
        assert.equal(await isListening(process.ppid, address, port), false);
      } finally {
        await new Promise((resolve) => server.close(resolve));
      }
      assert.equal(await isListening(process.pid, address, port), false);
    });
  }

  // Only on Linux: elsewhere, listening on every address can make a firewall ask the user.
  const skip = process.platform !== "linux" || !LOOPBACK_6;
  it("finds this process on both families when it listens on every address", { skip }, async () => {
    const server = net.createServer();
    await new Promise((resolve) => server.listen(0, resolve));
    try {
      const { port } = server.address();
      const seen = await Promise.all([LOOPBACK_ADDRESS, LOOPBACK_6].map((address) => isListening(process.pid, address, port)));
      assert.deepEqual(seen, [true, true]);
    } finally {
      await new Promise((resolve) => server.close(resolve));
    }
  });
});
