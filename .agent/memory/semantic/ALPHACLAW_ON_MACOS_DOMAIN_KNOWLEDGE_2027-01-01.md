# AlphaClaw on macOS: domain knowledge (2027-01-01)

Scope: AlphaClaw PR 50 (branch `clean/macos-27-part-04+garrytan`), built on the terminal fix of PR
49. The server was written for Linux containers. Most Mac faults had one of four causes: no
`/proc`, BSD tools, Bash 3.2, or a disk that ignores letter case.

## What replaces `/proc`

| Question | Linux | macOS |
| --- | --- | --- |
| Who has this file open? | `/proc/<pid>/fd` | `lsof`, matched by name and by device and inode |
| When did this process start? | field 22 of `stat` | `ps -o lstart`, whole seconds, UTC and C locale |
| Which processes belong to the gateway? | a walk of `/proc` | one `ps` table, shared for about a second |
| Who listens on this port? | `/proc/net/tcp` | `lsof -iTCP:<port> -sTCP:LISTEN` |
| Which boot is this? | `boot_id` | `sysctl kern.bootsessionuuid` |
| How much memory is in use? | cgroup | `vm_stat`: anonymous less purgeable, wired, compressed |
| Is the opened file where I think? | `/proc/self/fd` | `O_NOFOLLOW_ANY`, and the same inodes before and after |

Code: `lib/server/utils/darwin-files.js` and `lib/server/utils/mac-processes.js`.

## Rules that keep data safe

- A failed reading is unknown. Cleanup then deletes nothing, a package swap does not start, and
  nothing is reported as stopped.
- Without root, `lsof` shows only this account's processes. Cleanup touches only entries this
  account owns completely.
- Cleanup in `/tmp` is opt-in on a shared disk (`ALPHACLAW_TMP_EVICT=on`), on both systems.
- Names that begin with `com.apple.` are never touched. `/var/folders` is not watched, because
  macOS cleans it.
- Memory auto-restart judges the gateway worker alone, never the sum over the process tree.

## What we got wrong first

- PR 49 fixed the terminal in one file. PR 50 had a second caller with the same fault.
- The first relay guard work looked only at tools such as `ps` and `sed`. A probe then showed that
  a capital letter in a folder name passed every path check.
- The fix for that kept compiled patterns in a `Map`, which would have grown without limit. Review
  found it.
- Runs with the platform name changed to `darwin` were green while a real Mac was not. They prove
  branches only.
- The short test folder under `/private/tmp` fixed the socket paths and broke seven tests about
  folder modes: folders there get the group `wheel`, and macOS then drops a setgid bit. The run
  folder now has the user's own group.

## Dropped designs

- **Lower-case the whole call and check it twice.** Home folders and folder listings return
  capitals, and it changes the flags of a command.
- **Clean `/tmp` on a Mac without opt-in.** The disk belongs to the whole computer, as on a shared
  Linux disk.
- **Widen the PATH of hooks to find Node.** Those folders can be written by the user the agent
  runs as.

## Known limits

- A file that another account holds open is invisible to `lsof` without root.
- Resident memory leaves out compressed pages.
- The census of container processes, the stale-environment check and the alert based on cgroups
  have no Mac version. They say "unknown" or "unavailable".
- The relay guard does not catch a path that a script builds while it runs. This is the same on
  Linux.

## Tests

- `tests/server/macos-real-tools.test.js` runs only on a Mac and uses the real tools. The other
  Mac tests use recorded output.
- Run the suite in a private mount view: as root it can write to `/usr/local`, `/etc` and `/tmp`.
- Root the temporary folder of a run at `/private/tmp`, or Unix socket paths get too long. Give it
  the user's own group.

Runs on a real Mac on 2027-01-01, in order: 135 failures before this work, then 8, then 1. The last
nine were faults in tests: the folder group, a refusal that the Mac's kernel gives earlier, and a
made-up process number that existed on that machine. The tests with the real tools passed each time.

## Windows, for development only

The server does not run on Windows. Two thirds of the failing tests there had one cause: a flush
through a read-only handle in the atomic write helper.
