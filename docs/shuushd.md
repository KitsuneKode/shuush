# shuushd: one warm process instead of a Python start-up per step (design, not built)

Status: proposal, 2026-12-03. Nothing here is built. The numbers come from
`bench/spawn` in the 2026-12-01 work folder: synthetic text, the test sandbox,
an instant fake cloud, machine load average 7–10.

## What a take spawns today

The press (`voxtype-toggle.sh hold`) and the stop (`voxtype-postprocess.sh`)
were traced with `strace -f -e execve`, three runs each.

| | Script wall time | Processes | Python on the critical path |
|---|---|---|---|
| Press | 104–126 ms (first, cold: 655 ms) | 47–64 | none; 4 run in the background |
| Stop | 551–625 ms | 71–89 | `prepare` 59 ms, `cmdfix` 121–130 ms (terminals only), `constrain-finish` 38–41 ms |

The stop path also starts five Python processes in the background: two to
three `shuush_timing.py mark`, `shuush_local_prime.py`, and the local hedge
helper beside a cloud call. They don't delay the take directly, but each one
costs 40–60 ms of CPU while the take is still running. `voxtype-review.py`
(the edit watch) then runs for about 30 s after the take.

Cost of one start-up on this machine:

| | p50 | min |
|---|---|---|
| `python3 -I -c pass` | 25 ms | 11 ms |
| `python3 -I` + import `voxtype_pp_gate` | 58 ms | 28 ms |
| `python3 -I` + import `voxtype_screen_ctx` | 32 ms | 28 ms |
| `jq` (13–14 per stop) | 2.3 ms | 1.8 ms |
| `wc`, `cat`, `sed` (about 30 per stop together) | 0.5–1 ms | |

So the stop path spends about 230 ms in a terminal (about 100 ms elsewhere)
starting Python and importing modules before any real work. The small Unix
tools add about 40–60 ms. `docs/speed.md` measured the same overhead live:
`pp_ms - llm_ms` was 53 ms at p50 but 391 ms at p90. The p90 is the case that
matters: start-ups stretch while the fork's final pass holds the CPU.

## What a daemon saves, and what it doesn't

- It saves: `prepare`, `constrain-finish` and `cmdfix` become in-process calls
  of about 2–15 ms each. That's about 150–200 ms per terminal take and about
  70–90 ms elsewhere at p50, and more at p90, where start-ups suffer most.
  The background marks and prime stop competing for the CPU.
- It doesn't save: the model call (300–600 ms), the final pass, or delivery.
  The prompt work (items 1 and 2: a shorter, cached prefix and the local
  hedge) moves the tail far more. In the replay, p90 went from 3982 ms to
  1856 ms.

That's why this is a proposal and not part of this job. It's worth building
once the model tail is fixed and the script overhead is the largest
remaining piece.

## Design

- **Process.** A user service `shuushd.service` runs
  `python3 -I libexec/shuushd.py serve`. At start it imports the hot modules
  once: `voxtype_pp_gate`, `shuush_cmdfix`, `shuush_timing`, `shuush_speed`
  and `shuush_format`. Expected RSS is about 40–60 MB.
- **Socket.** `$XDG_RUNTIME_DIR/shuush/shuushd.sock`. The directory is 0700
  and the socket 0600. Each connection is checked with `SO_PEERCRED` (same
  uid only).
- **Protocol.** One JSON object per line, request then reply, one connection
  per call.
  - Request: `{"v": 1, "tree": "<libexec hash>", "op": "prepare", "args": {...}}`.
    Text goes in `args`, never in argv or the environment of another process.
  - Ops: `prepare`, `constrain_finish`, `cmdfix`, `mark` (timing), and
    `prime` (local warm-up, fire and forget).
  - Each op calls the same function the CLI calls today, so the gate's logic
    has one implementation.
- **Concurrency.** One thread per connection. The gate functions are pure
  apart from the lazily loaded pair files and vocabulary. Those are read under
  a lock and reloaded when their mtime changes. A queued take and the current
  take can run at the same time.
- **Freshness.** The daemon answers only a client whose `tree` matches its
  own. On a mismatch (an install happened since it started), it replies
  `{"stale": true}` and exits; systemd starts the new code. The client then
  falls back for that one call. `install.sh` would also run
  `systemctl --user try-restart shuushd`.
- **Privacy.**
  - It holds no dictated text between requests and has no cache across takes.
  - It logs counts only (`op`, `ms`, `bytes`), in the format `pp.log` uses
    today.
  - A private take never reaches it. The script's private checks run first,
    as today, and a private verdict still short-circuits before `prepare`.
  - An error or timeout from the daemon is handled exactly like a failed
    `prepare` today, so it fails closed.
- **Suspend.** There are no timers that matter. Pool ages and holds already
  use `CLOCK_BOOTTIME` in the proxy (1636d31), and the daemon would do the
  same for anything it ages.

## The client: how bash reaches the socket

bash can't open a Unix socket, so the script needs a client. In order of
preference:

1. **`shuush-call`.** A small Rust binary next to `shuush-ime` (same crate
   workspace, built by `shuush build-ime`). It starts in about 1 ms, connects
   with a 20 ms deadline, writes the request, and prints the reply.
2. **A minimal Python client** (`python3 -I -S`, socket and json only). It
   starts in 11–25 ms. That's still about 35 ms less than importing the gate,
   so it's useful when the Rust client isn't built.
3. **The current path.** `python3 -I voxtype_pp_gate_run.py prepare`, unchanged.

The script picks the first one that works on each call. If the daemon is
missing, slow, stale or errors, the client exits with status 75 and the script
runs the current command for that call. A counts-only log line records it
(`shuushd miss op=prepare reason=connect|timeout|stale|error`), and
`shuush doctor` reports the miss rate.

## Migration

0. **Measure first.** Add `prepare_ms`, `constrain_ms` and `cmdfix_ms` to the
   per-take `timing.json`, then collect a week of live takes. Go ahead only if
   their p90 sum is still over about 150 ms.
1. **Daemon with `prepare` and `constrain_finish` only**, behind
   `PP_SHUUSHD=1` (off). It uses the Python client, and fallback is always on.
   The test suite runs twice, once with the daemon and once without it, and
   both runs must pass.
2. **`cmdfix`, `mark` and `prime` move in.** Build `shuush-call`. Turn
   `PP_SHUUSHD` on by default once the miss rate is under 1% and the p90 drops
   as measured in step 0.
3. **Optional, later.** Move `voxtype-postprocess.sh` itself into the daemon,
   with the script reduced to a client. `shuush_deliver.py` already runs the
   cleanup as a worker when `PP_DELIVERY=shuush`. This removes the remaining
   jq and coreutils calls (about 50 ms), but it's a rewrite of the
   bash pipeline and needs the full privacy suite ported first.

## Fallback and rollback

- `PP_SHUUSHD=0`, or stopping the service, returns every call to today's
  path with no other change.
- The daemon never becomes required. The client's deadline is short, so a hung
  daemon costs at most 20 ms (connect) plus the op's own deadline once per
  call, then falls back.
- `install.sh --uninstall` removes the unit with the others.
