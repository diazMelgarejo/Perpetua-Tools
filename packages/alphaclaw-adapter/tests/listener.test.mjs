/** Whose listening port is it? The three systems' own formats, and this machine for real. */
import assert from "node:assert/strict";
import net from "node:net";
import { describe, it } from "node:test";
import { isListening, linuxListeners, macListeners, ownersOf, windowsListeners } from "../src/listener.ts";
import { LOOPBACK_ADDRESS } from "./fake-alphaclaw.mjs";

const ANY = [0, 0, 0, 0].join(".");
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
    const text = `p41\nf20\nn${LOOPBACK_ADDRESS}:3000\np42\nf21\nn*:3000\nn[fe80::1]:3000\nn*:30001\n`;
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

  it("finds this process on its own port, and no other", async () => {
    const server = net.createServer();
    await new Promise((resolve) => server.listen(0, LOOPBACK_ADDRESS, resolve));
    const { port } = server.address();
    assert.equal(await isListening(process.pid, LOOPBACK_ADDRESS, port), true);
    assert.equal(await isListening(process.ppid, LOOPBACK_ADDRESS, port), false);
    await new Promise((resolve) => server.close(resolve));
    assert.equal(await isListening(process.pid, LOOPBACK_ADDRESS, port), false);
  });
});
