//! nlaze-hook — thin Unix-socket client for the NLaze fish hook.
//!
//! Replaces the ~88-90 ms Python path (`import nlaze.cli` + JSON parse) with a
//! ~1 ms binary. Emits five newline-separated fields for the fish switch:
//! action, correction, confidence (integer percent), head, flag.
//!
//! FAIL CLOSED (design decision 9): daemon down, stale socket, timeout, or a
//! malformed/passthrough reply => emit NOTHING and exit 0. The terminal keeps
//! running as-is; no harness, no autocorrect, no intent.
//!
//! No candidate string is ever executed here. This binary only moves bytes.

use std::env;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

/// Must match nlaze.daemon.default_socket_path(): NLAZE_SOCKET_PATH override,
/// else $XDG_RUNTIME_DIR/nlaze/daemon.sock, else /tmp/nlaze-<uid>/nlaze/daemon.sock.
fn socket_path() -> PathBuf {
    if let Ok(p) = env::var("NLAZE_SOCKET_PATH") {
        if !p.is_empty() {
            return PathBuf::from(p);
        }
    }
    if let Ok(run) = env::var("XDG_RUNTIME_DIR") {
        if !run.is_empty() {
            return PathBuf::from(run).join("nlaze").join("daemon.sock");
        }
    }
    PathBuf::from(format!("/tmp/nlaze-{}/nlaze/daemon.sock", uid()))
}

/// Read the effective uid from /proc (no libc dependency).
fn uid() -> u32 {
    if let Ok(s) = std::fs::read_to_string("/proc/self/status") {
        for line in s.lines() {
            if let Some(rest) = line.strip_prefix("Uid:") {
                if let Some(v) = rest.split_whitespace().next() {
                    if let Ok(u) = v.parse::<u32>() {
                        return u;
                    }
                }
            }
        }
    }
    0
}

fn parse_args() -> (i32, String, String) {
    let args: Vec<String> = env::args().skip(1).collect();
    let mut status = 1i32;
    let mut cwd = env::current_dir()
        .unwrap_or_default()
        .to_string_lossy()
        .into_owned();
    let mut cmd_parts: Vec<String> = Vec::new();
    let mut after_sep = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--" if !after_sep => {
                after_sep = true;
                i += 1;
            }
            "--status" if !after_sep && i + 1 < args.len() => {
                status = args[i + 1].parse().unwrap_or(1);
                i += 2;
            }
            "--cwd" if !after_sep && i + 1 < args.len() => {
                cwd = args[i + 1].clone();
                i += 2;
            }
            other => {
                cmd_parts.push(other.to_string());
                i += 1;
            }
        }
    }
    (status, cwd, cmd_parts.join(" "))
}

fn main() -> ExitCode {
    let (status, cwd, cmd) = parse_args();
    if cmd.is_empty() {
        return ExitCode::SUCCESS;
    }

    let req = serde_json::json!({
        "op": "postexec",
        "cmd": cmd,
        "status": status,
        "cwd": cwd,
        "ticks": 1,
    });
    let mut line = req.to_string();
    line.push('\n');

    let stream = match UnixStream::connect(socket_path()) {
        Ok(s) => s,
        Err(_) => return ExitCode::SUCCESS, // daemon down -> silence
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
    let mut stream = stream;
    if stream.write_all(line.as_bytes()).is_err() {
        return ExitCode::SUCCESS;
    }

    let mut reply = String::new();
    if BufReader::new(&stream).read_line(&mut reply).is_err() {
        return ExitCode::SUCCESS;
    }
    let v: serde_json::Value = match serde_json::from_str(reply.trim_end()) {
        Ok(v) => v,
        Err(_) => return ExitCode::SUCCESS, // malformed -> silence
    };

    let action = v.get("action").and_then(|x| x.as_str()).unwrap_or("");
    if action.is_empty() || action == "passthrough" {
        return ExitCode::SUCCESS;
    }
    let correction = v.get("correction").and_then(|x| x.as_str()).unwrap_or("");
    let confidence = v.get("confidence").and_then(|x| x.as_f64()).unwrap_or(0.0);
    let head = v.get("head").and_then(|x| x.as_str()).unwrap_or("");
    let flag = v.get("flag").and_then(|x| x.as_str()).unwrap_or("");
    let pct = (confidence * 100.0).round() as i64;

    let out = format!("{}\n{}\n{}\n{}\n{}\n", action, correction, pct, head, flag);
    let _ = std::io::stdout().write_all(out.as_bytes());
    ExitCode::SUCCESS
}
