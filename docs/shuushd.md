# shuushd: the cleanup's Python steps in one warm process

Status: built, 2026-12-04. Off by default (`PP_DAEMON=0`); on for the owner since 2026-12-04. The earlier
proposal (2026-12-03) is summarised at the end, with what changed and why.

## Why

Every take used to start Python several times on its way to the field. The
stop (`voxtype-postprocess.sh`) ran the gate's `prepare`, then
`constrain-finish` on the model's answer (or `finish` / `fallback` when no
model answered), `cmdfix` for a short take at a terminal's shell, and a few
more in the background (timing marks, the local primer, the provider pool).
Each start paid the interpreter and the imports again: 30–60 ms each on this
machine, several hundred at p90 while the fork's final pass held the CPU.
Measured on 2026-12-03 (`bench/spawn`, synthetic text, fake instant cloud):

| | Script wall time | Processes | Python on the critical path |
|---|---|---|---|
| Press (`voxtype-toggle.sh hold`) | 104–126 ms | 47–64 | none; 4 in the background |
| Stop (`voxtype-postprocess.sh`) | 551–625 ms | 71–89 | `prepare` 59 ms, `cmdfix` 121–130 ms (terminals), `constrain-finish` 38–41 ms |

## What runs where

- **`shuushd.service`** runs `python3 -I libexec/shuushd.py serve`. It imports
  every step's module once (the gate, `shuush_format`, the vocabulary and
  learning code, `cmdfix`, timing, caps, spoken send, the primer, the provider
  pool, the reliability journal, the take's vocabulary, the shell context,
  `shuush_speed`), about 60 ms at start and 20 MB.
- **`shuush-call PROGRAM ARGS...`** is the client (`ime/src/bin/shuush-call.rs`,
  standard library only; `install.sh` builds it with `rustc` into
  `$PREFIX/bin`). The scripts call it exactly where they used to call
  `python3 -I PROGRAM ARGS`: `PY=(python3 -I)` becomes `PY=(shuush-call)` when
  `PP_DAEMON=1` and the client is there.
- **Each step runs in a child forked from the warm process.** The child gets the
  caller's argv, environment, working directory, umask and stdin; its stdin,
  stdout and stderr are files in memory on fds 0–2, so a program the step
  starts writes to the same place; it calls the file's own `main` the way its
  `if __name__ == "__main__":` block does (`ENTRIES` in `shuushd.py`, checked
  against the files by a test); the exit status, stdout and stderr go back
  byte for byte. The child is then thrown away: nothing from one take is held
  for the next, and everything a step reads (`postprocess.env`, the
  vocabulary, `corrections.tsv`, `styles.toml`, snippets) is read fresh, as
  the command does. There is one implementation of every step.
- **What still starts Python:** the local hedge helper beside a cloud call and
  the streamed call (`voxtype_pp_stream.py`), both long-lived network
  processes with their own lifetimes; the AT-SPI reader (`voxtype_screen_ctx.py`,
  GObject introspection, which must not be loaded into a process that forks);
  the history writer (`voxtype-review.py`, after the take); the Do key; the
  speculative-cleanup controller (`shuush_speed.py spawn`, off).
- **The provider calls** keep going through `shuush-llm-proxy` (the warm TLS
  pools for Groq and OpenRouter) and to Ollama on localhost. shuushd holds no
  network connections; merging it with the proxy would gain nothing on the
  take's path.

### The press path

`voxtype-toggle.sh` started no Python on the press's critical path already
(5a3dcd0: recording starts on key-down). Its background steps now go through
the client too: the reliability journal's `record` and `start`, the take's
recognition terms (`shuush_take_vocab.py`), the shell context for a terminal,
the caps lookup when the cache misses, the timing marks at release and the
receipt watcher (`settle`, which waits up to 180 s; its client waits as long).
They no longer each spend 40–90 ms of CPU while the take records and stops.

## The rules that keep it identical

A step is served only when the result cannot differ from the command's:

- **The program** must be in the daemon's own libexec (a test's copied scripts,
  another checkout: the command runs).
- **The interpreter**: the caller's `python3` on its `PATH` must be the daemon's.
- **The locale**: Python chose its stdio and file encodings from
  `LC_ALL` / `LC_CTYPE` / `LANG` at start. A caller with other values is
  served when its `LC_CTYPE` exists here, has the daemon's codeset and is not
  C or POSIX: the child sets it as Python's start would and gives stdio the
  error handler Python would (`strict`, or `surrogateescape` for C.UTF-8).
  This matters for the press: the toggle comes from the compositor with only
  `LANG` set, while the service and voxtype run with `LC_ALL=C.UTF-8`. A C,
  POSIX or missing locale (Python coerces it and turns on UTF-8 mode) runs
  as a command.
- **Variables read at import** (the daemon notes every key the warm imports
  read, plus `HOME` and the `XDG_*` directories): a caller with other values
  gets its modules imported again in its own child ("cold"; a test's sandbox).
- Otherwise the client is told "miss" and runs the command.

The parity harness (`tests/eval/shuushd_parity.py`) runs every synthetic case
of `accuracy-synthetic`, `disfluencies`, `disfluencies-heldout`,
`selfcorrect`, `selfcorrect-heldout` and `clipboard` through the cleanup in
two identical sandboxes, off and on, as the delivery worker runs it and as a
live take (clipboard, history, `pp_final`, `pp_result`, disposition, pp.log),
against a fake provider that answers the expected text, the heard words, a
reply the gate must refuse or repair, or a 500; optionally a local stand-in
model whose answers side B replays. `SHUUSH_TEST_DAEMON=1 python3 -m pytest
tests` runs the whole suite with every sandboxed step through a daemon.

## Never required, never losing a take

The client runs the command itself (`python3 -I PROGRAM ARGS`, same stdin)
whenever the daemon:

- has no socket or refuses the connection: the command is `exec`ed at once,
  stdin untouched;
- does not accept within `SHUUSHD_ACK_MS` (150);
- does not finish within `SHUUSHD_TIMEOUT_MS` (4000; the primer 30000, the
  receipt watcher 200000);
- answers "miss" (stale code, busy, another program, locale, interpreter).

Stdin is read only once the daemon has accepted, and by `SHUUSHD_STDIN_MS`
(250): a pipe still open then (a writer that never closes) is handed to the
command as it is, what came so far and then the rest, so a step is never
held up by a stdin it does not read. A stdin that is a terminal is never
read: the command is `exec`ed with it.

**A step's work is done once.** Before it runs a command itself, the client
closes its connection, and the daemon's step ends with it: the step watches
its socket (`SIGIO`; the caller sends nothing after its request, so the
socket turning readable means it closed) and kills its own process group,
which holds anything it started. The same happens when the caller is killed
(`timeout 0.3` around the shell-context step, a cancelled take), as it would
for the command. The one window left is a step that has finished its work
but not yet sent its reply when the client's deadline passes; the steps are
pure or idempotent (a timing mark, a journal line), so that costs time,
never a take. A step is also ended by `SIGALRM` 2 s past its caller's
deadline (and at least `SHUUSHD_CHILD_LIMIT_S`, 60), and by the daemon after
900 s. Each miss leaves one line in `$XDG_RUNTIME_DIR/shuush/shuushd-miss.log`:
the time and the reason (`connect`, `ack`, `stdin`, `timeout`, `stale`,
`busy`, `program`, `locale`, `python`).

## Privacy

- Socket `$XDG_RUNTIME_DIR/shuush/shuushd.sock`: directory 0700, socket 0600,
  and every connection is checked with `SO_PEERCRED` (same uid only).
- Text travels only inside the frame over that socket, never in argv or
  another process's environment. The step's text is in the child alone, which
  exits after the reply.
- Logs hold counts only: `shuushd.log` (in RAM, capped at 256 KB) has the
  step's name (the program and its subcommand, never an argument: a window
  class or title is not logged), milliseconds, exit status and byte counts;
  `shuushd status` the same as totals. The tests feed marker words through
  text, arguments and environment and look for them in every log.
- A private take is decided before any step that would read its text runs, as
  before; the daemon changes no privacy check. Keys in `secrets.env` are read
  by the same code as before (the proxy and the script); shuushd neither
  reads nor serves them.

## Operation

- `install.sh` builds `shuush-call`, installs `shuushd.service`, and enables
  and restarts it (only when the user's systemd manager loads that unit file,
  so an install into a sandbox never touches the session). The service runs
  either way; `PP_DAEMON=1` in `postprocess.env` makes the scripts use it.
- `shuush doctor` reports it on one line (`shuushd.py doctor`): on or off,
  steps served since the service started, misses in the last 24 h, and the
  p90 of `prepare`. It warns when `PP_DAEMON=1` but the service does not
  answer or `shuush-call` is missing (every step then runs as a command), and
  when more than 5% of at least 20 steps missed. For example:

      [ok]   shuushd on: 23 steps served since 1 min ago, 0 missed today, prepare p90 30.1 ms
      [ok]   shuushd off (PP_DAEMON=0): each cleanup step starts Python (the service runs)
      [warn] shuushd is not answering (PP_DAEMON=1; every step runs as a command) — systemctl --user enable --now shuushd.service

- `cat $XDG_RUNTIME_DIR/shuush/shuushd-miss.log`: one line per miss, the time
  and the reason; `shuushd.log` beside it has one counts-only line per step.
- `python3 -I libexec/shuushd.py status` prints the counts as JSON.
- It re-executes itself (same pid, socket kept, so systemd sees nothing) when
  its code changes on disk (an install), after a suspend (CLOCK_BOOTTIME ran
  ahead of CLOCK_MONOTONIC), and on `SIGHUP` (`systemctl --user reload shuushd`).
  A step a re-exec catches mid-way still finishes: children are independent.
- There is nothing to reload for configuration: every step reads it fresh.

## Turning it off

- `PP_DAEMON=0` in `~/.config/voxtype/postprocess.env` (or remove the line):
  every step runs as a command again from the next take. Nothing else needs
  to change; the service can keep running unused.
- To stop the service as well: `systemctl --user disable --now shuushd`.
  With `PP_DAEMON=1` still set, each step then finds no socket and runs as a
  command at once (one `connect` line in the miss log per step), so a take
  never waits on it.
- `install.sh` enables and restarts the service on every install; after
  `disable`, run `systemctl --user disable --now shuushd` again after an
  install if you want it stopped.

## Measurements

2026-12-04, this machine (16 threads), `tests/eval/shuushd_bench.py`:
synthetic takes through the whole cleanup as a live take, daemon off and on
interleaved take by take, a fake provider answering after 0 ms (the script's
own overhead) or 450 ms (the live p50 of a Groq call: stop -> done as far as
Shuush decides it; voxtype types as soon as the script exits).

| Run | Load (1 min) | Overhead p50 / p90, off -> on | Stop -> done p50 / p90, off -> on |
|---|---|---|---|
| 60 takes | 4-5 | 224 / 273 -> 234 / 251 ms | 692 / 738 -> 687 / 703 ms |
| 80 takes | 1-3 | 231 / 259 -> 196 / 249 ms | 690 / 729 -> 661 / 710 ms |

Per call (sandbox, load ~1, 30 calls each, p50): `constrain-finish` 32.0 ->
5.3 ms, `finish` 31.1 -> 4.2 ms, `shuush_timing now` 40.0 -> 16.1 ms, an empty
step (the round trip) 27.6 -> 3.8 ms. In the daemon's own child (bench):
`prepare` ~16 ms, `constrain-finish` ~7 ms, `cmdfix` ~13 ms (most of it its
own scan of `PATH`). The processes a take starts stay ~60 (each step still
starts `shuush-call`, a 1 ms Rust process, instead of Python).

So the daemon takes roughly 25-35 ms off a take's own overhead at p50 when
the machine is quiet, a little more at p90 under load, and less than the
per-call numbers suggest: two or three steps sit on the critical path, and
the bash, `jq`, `sed` and `curl` around them are unchanged. The rest of the
stop path's ~200 ms is that bash (see the proposal's step 3, not done).

The press: `tests/bench_keydown.py` (key-down -> `voxtype record start`),
30 presses, off / on: 35.5 / 36.1 ms and 37.1 / 36.3 ms p50. Recording still
starts on key-down; the toggle's Python runs after `record start` or in the
background, and now costs a fork in the daemon instead of a Python start.

Parity (`tests/eval/shuushd_parity.py`, fake providers, 6 workers): every
case of the six synthetic suites (461 cases), as the delivery worker runs it
and as a live take, with the four provider behaviours: 3688 of 3688 take
pairs byte-identical (what is typed, exit status, every provider request,
clipboard, history row, `pp_final`, `pp_result`, disposition, `pp.log` with
times masked), 26273 steps served by the daemon, no misses.
`SHUUSH_TEST_DAEMON=1 python3 -m pytest tests`: 1631 passed, 1 skipped.

## The 2026-12-03 proposal, and what changed

The proposal had a JSON-lines protocol with ops (`prepare`,
`constrain_finish`, `cmdfix`, `mark`, `prime`) re-implemented as daemon calls,
a client sending a hash of libexec, and a Python client as the second choice.
As built:

- One generic runner instead of ops: a step is the file's own `main` with the
  command's argv/env/stdin, so nothing had to be re-implemented and the
  output is the command's by construction. The table of programs replaces
  the op list.
- Length-prefixed binary frames instead of JSON lines: arbitrary bytes
  (environment, stdin) need no escaping.
- The daemon watches its own files instead of the client sending a hash, so
  the client needs no work per call; a stale daemon answers "miss" and
  re-executes.
- No Python client: `shuush-call` builds with `rustc` alone in about a second;
  without it the scripts run the commands as before.
- The flag is `PP_DAEMON` (the proposal said `PP_SHUUSHD`).
- Today's other changes (the local hedge, chunked local fallback, the slim
  prompt, span gates, name casing, the clipboard wait, clause speculation)
  are all inside the steps or the bash around them and needed nothing here:
  the hedge helper and the streamed call stay their own processes.
- Not done: moving `voxtype-postprocess.sh` itself into the daemon (the
  proposal's step 3). The bash, `jq`, `sed`, `awk`, `perl` and `curl` around
  the steps remain; see the measurements for what they still cost.
