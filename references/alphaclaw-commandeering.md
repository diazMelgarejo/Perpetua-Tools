# Commandeering AlphaClaw: use it, identify it, stop only what is proven

PT reuses an AlphaClaw that already runs. It never starts a second one, and never restarts one just
to update it. This page says how PT tells which server it found and what it may do with it. The code
is `packages/alphaclaw-adapter`; the interface is in
[the adapter contract](../docs/adapter-interface-contract.md).

## The ladder

1. **Find.** `ensureRunning()` asks `/health` on the candidate ports. Only an answer that reports a
   `gateway` is AlphaClaw.
2. **Use.** A server that is found is used as it is, whatever its version.
3. **Identify.** `identify()` changes nothing and returns `identity`, `stoppable` and `advice`.
   `ensureRunning()` returns the same fields for a server that it reused. They describe the server
   that was found, never another one that a PID file happens to name.
4. **Stop** only with `stopServer()`, and only when the server is stoppable. Never kill by the
   number in a PID file, by program name, or by "whatever is on the port".

| `identity` | Meaning | Password | Stop |
| --- | --- | --- | --- |
| `proven` | It signed with the key in our data folder, so its own record names its PID | The stored password may be sent, if the version still matches the checkout | Yes, when a PID file says PT started a server there |
| `old` | AlphaClaw from before the proof existed | Only an explicit password | Only when the PID file and the operating system agree |
| `unverified` | It signs, but not with our key: another install, another data folder, or another machine | Only an explicit password | No. Stop it where it was started, or set `ALPHACLAW_ROOT_DIR` to its data folder |

## An AlphaClaw too old to prove itself

Its age is no reason to refuse it, restart it or guess.

- **Keep using it.** All calls work as before. For the login, ask the operator for the
  password.
- **To stop it**, PT asks the operating system which process holds the port (`netstat` on Windows,
  `lsof` on macOS, `/proc` on Linux). If that is the PID in the PID file, PT started it and stops
  it.
- **If they differ, or there is no PID file,** nobody can say that PT started it. PT sends nothing
  and says so. The operator stops it where it was started.
- **Update it at the next planned stop.** The next start writes the record, and from then on it is
  `proven`. Do not stop it only to update it: that ends running agents.

## Why a PID file is only a hint

The system gives the number of an ended process to a new one. An AlphaClaw on the port does not show
that the recorded number is that AlphaClaw. Both cases were reproduced: an unrelated process was
killed while the call reported success. AlphaClaw also replaces itself when it updates, so its PID
changes while the file stays the same.

A PID file can also be about a server on another port. After discovery PT stays with the server it
found: `stoppable` is false and `stopServer()` stops neither. The advice names the other port only
when the caller passed that file (`pidFile`, or `alphaclawRoot`). For the default file, read its
second line. To stop the other server, point the adapter at that port with `configure()` first.

## Force kill

After the grace period PT identifies the server once more. If that fails while the process still
runs, `stopServer()` returns `ok: false` with the PID and does not force it. Report that to the
operator; do not kill it another way. A child that this same adapter started needs no check, because
PT holds its process handle.

## Limits

- Between the check and the signal the server could end and its number be reused. The window is a
  moment, not hours, but it is not zero.
- A program that runs as the same user can read the key.
- In a container, PIDs and addresses differ from the host's. Stop AlphaClaw with the container.
- Where `lsof` is missing or the process belongs to another user, an old version counts as not
  shown.
