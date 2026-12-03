//! `shuush-call PROGRAM [ARGS...]`: one of Shuush's Python steps, run in the
//! warm daemon (`libexec/shuushd.py`, docs/shuushd.md), or as
//! `python3 -I PROGRAM ARGS` whenever the daemon does not answer.
//!
//! The step gets this process's argv, environment, working directory, umask
//! and stdin; its stdout, stderr and exit status come back as they are. When
//! the daemon is missing (no socket), slow to accept (`SHUUSHD_ACK_MS`, 150),
//! slow to finish (`SHUUSHD_TIMEOUT_MS`, 4000), stale (an install since it
//! started) or answers with a miss, the command runs here instead, with the
//! same stdin (read by `SHUUSHD_STDIN_MS`, 250; a pipe still open then is
//! handed to the command as it is). The socket is closed first, which ends
//! the daemon's step, so a step's work is not done twice. A miss leaves one
//! counts-only line (time and reason, never an argument or any text) in
//! `$XDG_RUNTIME_DIR/shuush/shuushd-miss.log`.
//!
//! Standard library only, so `install.sh` can build it with `rustc` alone.

use std::env;
use std::ffi::OsString;
use std::fs::{self, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::os::unix::fs::{FileTypeExt, MetadataExt, OpenOptionsExt};
use std::os::unix::net::UnixStream;
use std::os::unix::process::{CommandExt, ExitStatusExt};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const MAGIC: &[u8; 4] = b"SHD1";
const MISS_LOG_MAX: u64 = 65536;

fn runtime_dir() -> PathBuf {
    match env::var_os("XDG_RUNTIME_DIR") {
        Some(d) if !d.is_empty() => PathBuf::from(d),
        _ => PathBuf::from(format!("/run/user/{}", uid())),
    }
}

fn uid() -> u32 {
    fs::metadata("/proc/self").map(|m| m.uid()).unwrap_or(0)
}

fn socket_path() -> PathBuf {
    match env::var_os("SHUUSHD_SOCK") {
        Some(p) if !p.is_empty() => PathBuf::from(p),
        _ => runtime_dir().join("shuush").join("shuushd.sock"),
    }
}

fn millis(name: &str, default: u64) -> Duration {
    let ms = env::var(name).ok().and_then(|v| v.trim().parse::<u64>().ok()).unwrap_or(default);
    Duration::from_millis(ms.clamp(1, 600_000))
}

fn python() -> OsString {
    env::var_os("SHUUSHD_PYTHON").filter(|p| !p.is_empty()).unwrap_or_else(|| "python3".into())
}

/// Counts only: when, and why the daemon was not used.
fn log_miss(reason: &str) {
    let dir = runtime_dir().join("shuush");
    if !dir.is_dir() {
        return;
    }
    let path = dir.join("shuushd-miss.log");
    if fs::metadata(&path).map(|m| m.len() > MISS_LOG_MAX).unwrap_or(false) {
        let _ = fs::remove_file(&path);
    }
    let when = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    if let Ok(mut f) = OpenOptions::new().create(true).append(true).mode(0o600).open(&path) {
        let _ = f.write_all(format!("{when} {reason}\n").as_bytes());
    }
}

/// The command itself, with this process's stdin untouched.
fn exec_command(args: &[OsString]) -> ! {
    let err = Command::new(python()).arg("-I").args(args).exec();
    let _ = writeln!(io::stderr(), "shuush-call: {}: {err}", python().to_string_lossy());
    std::process::exit(127);
}

/// The command itself, fed the stdin this process already read, then (when
/// stdin had not ended by its deadline) the rest of it as it comes.
fn run_command(args: &[OsString], input: Vec<u8>, rest: Option<Receiver<Vec<u8>>>) -> ! {
    let mut child = match Command::new(python()).arg("-I").args(args).stdin(Stdio::piped()).spawn() {
        Ok(c) => c,
        Err(e) => {
            let _ = writeln!(io::stderr(), "shuush-call: {}: {e}", python().to_string_lossy());
            std::process::exit(127);
        }
    };
    let mut pipe = child.stdin.take();
    // Not joined: the command's end is this process's end, whatever stdin does.
    std::thread::spawn(move || {
        if let Some(p) = pipe.as_mut() {
            if p.write_all(&input).is_ok() {
                for chunk in rest.into_iter().flatten() {
                    if p.write_all(&chunk).is_err() {
                        break;
                    }
                }
            }
        }
        drop(pipe);
    });
    match child.wait() {
        Ok(s) => match (s.code(), s.signal()) {
            (Some(c), _) => std::process::exit(c),
            (None, Some(sig)) => std::process::exit(128 + sig),
            _ => std::process::exit(1),
        },
        Err(_) => std::process::exit(1),
    }
}

/// Stdin to its end, by a deadline: Ok(all of it), or Err(what came so far
/// and the rest as it comes). A pipe nobody closes must not hold the step up.
fn read_stdin_by(deadline: Instant) -> Result<Vec<u8>, (Vec<u8>, Receiver<Vec<u8>>)> {
    let (tx, rx) = mpsc::channel::<Vec<u8>>();
    std::thread::spawn(move || {
        let mut stdin = io::stdin().lock();
        let mut buf = vec![0u8; 1 << 16];
        loop {
            match stdin.read(&mut buf) {
                Ok(0) => break,
                Ok(n) => {
                    if tx.send(buf[..n].to_vec()).is_err() {
                        break;
                    }
                }
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(_) => break,
            }
        }
        // dropping tx is the end of stdin
    });
    let mut input = Vec::new();
    loop {
        let left = deadline.saturating_duration_since(Instant::now());
        match rx.recv_timeout(left) {
            Ok(chunk) => input.extend_from_slice(&chunk),
            Err(RecvTimeoutError::Disconnected) => return Ok(input),
            Err(RecvTimeoutError::Timeout) => return Err((input, rx)),
        }
    }
}

/// Whether stdin can be read to its end without waiting on a person:
/// Some(true) a pipe, file or socket; Some(false) /dev/null; None otherwise.
fn stdin_readable() -> Option<bool> {
    let m = fs::metadata("/proc/self/fd/0").ok()?;
    let ft = m.file_type();
    if ft.is_fifo() || ft.is_file() || ft.is_socket() {
        return Some(true);
    }
    if ft.is_char_device() {
        let null = fs::metadata("/dev/null").ok()?;
        if null.rdev() == m.rdev() {
            return Some(false);
        }
    }
    None
}

fn umask() -> Option<Vec<u8>> {
    let status = fs::read_to_string("/proc/self/status").ok()?;
    let line = status.lines().find(|l| l.starts_with("Umask:"))?;
    Some(line["Umask:".len()..].trim().as_bytes().to_vec())
}

fn pack(items: &[&[u8]]) -> Vec<u8> {
    let mut body = Vec::with_capacity(items.iter().map(|i| i.len() + 4).sum::<usize>() + 4);
    body.extend_from_slice(&(items.len() as u32).to_be_bytes());
    for i in items {
        body.extend_from_slice(&(i.len() as u32).to_be_bytes());
        body.extend_from_slice(i);
    }
    let mut out = Vec::with_capacity(body.len() + 8);
    out.extend_from_slice(MAGIC);
    out.extend_from_slice(&(body.len() as u32).to_be_bytes());
    out.extend_from_slice(&body);
    out
}

fn unpack(frame: &[u8]) -> Option<Vec<Vec<u8>>> {
    let u32_at = |b: &[u8], at: usize| -> Option<usize> {
        Some(u32::from_be_bytes(b.get(at..at + 4)?.try_into().ok()?) as usize)
    };
    let count = u32_at(frame, 0)?;
    let mut at = 4;
    let mut items = Vec::with_capacity(count.min(16));
    for _ in 0..count {
        let n = u32_at(frame, at)?;
        at += 4;
        items.push(frame.get(at..at + n)?.to_vec());
        at += n;
    }
    (at == frame.len()).then_some(items)
}

fn read_frame(sock: &mut UnixStream, deadline: Instant) -> Option<Vec<Vec<u8>>> {
    let mut head = [0u8; 8];
    read_exact_by(sock, &mut head, deadline)?;
    if &head[..4] != MAGIC {
        return None;
    }
    let size = u32::from_be_bytes(head[4..8].try_into().ok()?) as usize;
    if size > (64 << 20) {
        return None;
    }
    let mut body = vec![0u8; size];
    read_exact_by(sock, &mut body, deadline)?;
    unpack(&body)
}

fn read_exact_by(sock: &mut UnixStream, buf: &mut [u8], deadline: Instant) -> Option<()> {
    let mut got = 0;
    while got < buf.len() {
        let left = deadline.checked_duration_since(Instant::now())?;
        sock.set_read_timeout(Some(left.max(Duration::from_millis(1)))).ok()?;
        match sock.read(&mut buf[got..]) {
            Ok(0) => return None,
            Ok(n) => got += n,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => return None,
        }
    }
    Some(())
}

fn main() {
    let args: Vec<OsString> = env::args_os().skip(1).collect();
    if args.is_empty() {
        let _ = writeln!(io::stderr(), "usage: shuush-call PROGRAM [ARGS...]");
        std::process::exit(2);
    }
    // Nothing is read before the daemon is reachable: the command keeps its stdin.
    let read_stdin = match stdin_readable() {
        Some(r) => r,
        None => exec_command(&args),
    };
    let cwd = match env::current_dir() {
        Ok(d) => d,
        Err(_) => exec_command(&args),
    };
    let Some(mask) = umask() else { exec_command(&args) };
    let mut sock = match UnixStream::connect(socket_path()) {
        Ok(s) => s,
        Err(_) => {
            log_miss("connect");
            exec_command(&args)
        }
    };
    let ack_by = Instant::now() + millis("SHUUSHD_ACK_MS", 150);
    let mut ack = [0u8; 1];
    if read_exact_by(&mut sock, &mut ack, ack_by).is_none() || ack[0] != b'A' {
        log_miss("ack");
        exec_command(&args);
    }
    let mut input = Vec::new();
    if read_stdin {
        match read_stdin_by(Instant::now() + millis("SHUUSHD_STDIN_MS", 250)) {
            Ok(all) => input = all,
            Err((so_far, rest)) => {
                log_miss("stdin");
                drop(sock);
                run_command(&args, so_far, Some(rest));
            }
        }
    }
    let argc = args.len().to_string();
    let env_items: Vec<Vec<u8>> = env::vars_os()
        .map(|(k, v)| {
            let mut kv = k.into_vec();
            kv.push(b'=');
            kv.extend_from_slice(v.as_bytes());
            kv
        })
        .collect();
    let mut items: Vec<&[u8]> = vec![b"run", cwd.as_os_str().as_bytes(), &mask, &input, argc.as_bytes()];
    items.extend(args.iter().map(|a| a.as_bytes()));
    items.extend(env_items.iter().map(|e| e.as_slice()));
    let frame = pack(&items);
    let done_by = Instant::now() + millis("SHUUSHD_TIMEOUT_MS", 4000);
    let _ = sock.set_write_timeout(Some(millis("SHUUSHD_TIMEOUT_MS", 4000)));
    // On every way out below the socket is closed first: that ends the
    // daemon's step (shuushd.py end_with_caller) before the command runs.
    if sock.write_all(&frame).is_err() {
        log_miss("send");
        drop(sock);
        run_command(&args, input, None);
    }
    let reply = read_frame(&mut sock, done_by);
    drop(sock);
    let reply = match reply {
        Some(r) if r.len() == 5 => r,
        _ => {
            log_miss("timeout");
            run_command(&args, input, None);
        }
    };
    if reply[0] != b"ok" {
        let why = String::from_utf8_lossy(&reply[4]).chars().filter(|c| c.is_ascii_alphanumeric()).take(16).collect::<String>();
        log_miss(if why.is_empty() { "miss" } else { &why });
        run_command(&args, input, None);
    }
    let rc: i32 = std::str::from_utf8(&reply[1]).ok().and_then(|s| s.parse().ok()).unwrap_or(1);
    let mut out = io::stdout().lock();
    let wrote = out.write_all(&reply[2]).and_then(|_| out.flush());
    let _ = io::stderr().lock().write_all(&reply[3]);
    std::process::exit(if wrote.is_err() && rc == 0 { 1 } else { rc });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn frames_round_trip() {
        let items: Vec<&[u8]> = vec![b"run", b"", b"\x00\xffbytes"];
        let frame = pack(&items);
        assert_eq!(&frame[..4], MAGIC);
        let back = unpack(&frame[8..]).unwrap();
        assert_eq!(back, items.iter().map(|i| i.to_vec()).collect::<Vec<_>>());
    }

    #[test]
    fn a_truncated_frame_is_refused() {
        let frame = pack(&[b"ok", b"0"]);
        assert!(unpack(&frame[8..frame.len() - 1]).is_none());
    }
}
