//! Execute confirmed argv directly, with one ordered stream and a bounded wait.
use std::{
    io::{self, Read},
    os::{
        fd::OwnedFd,
        unix::{
            net::UnixStream,
            process::{CommandExt, ExitStatusExt},
        },
    },
    process::{Command, Stdio},
    time::{Duration, Instant},
};

// Match the repository observed by workspace::inspect and gate::origin_hash.
// Keep the caller's transport restrictions, authentication and author identity.
pub fn remote_command(args: &[&str]) -> Command {
    let mut cmd = Command::new(args[0]);
    for key in std::env::vars_os().map(|(key, _)| key) {
        let k = key.as_encoded_bytes();
        if k.starts_with(b"GIT_")
            && !matches!(
                k,
                b"GIT_ALLOW_PROTOCOL"
                    | b"GIT_CONFIG_NOSYSTEM"
                    | b"GIT_SSH"
                    | b"GIT_SSH_COMMAND"
                    | b"GIT_ASKPASS"
            )
            && !k.starts_with(b"GIT_AUTHOR_")
            && !k.starts_with(b"GIT_COMMITTER_")
        {
            cmd.env_remove(key);
        }
    }
    cmd.args(&args[1..])
        .env_remove("GH_REPO")
        .env_remove("GLAB_REPO")
        .env("GH_PROMPT_DISABLED", "1")
        .env("GLAB_PROMPT_DISABLED", "1")
        .env("GIT_TERMINAL_PROMPT", "0")
        .env("GIT_NO_LAZY_FETCH", "1");
    if args[0] == "gh" {
        if let Some(repo) = crate::ready::repository() {
            cmd.env("GH_REPO", repo).env("GH_HOST", "github.com");
        }
    }
    cmd
}

pub struct Output {
    pub code: Option<i32>,
    pub data: Vec<u8>,
}
pub fn run(cmd: Command, timeout: Duration) -> io::Result<Output> {
    capture(cmd, timeout, None, Stdio::null(), None)
}

pub fn run_check(
    cmd: Command,
    timeout: Duration,
    grant: Option<std::fs::File>,
) -> io::Result<Output> {
    capture(cmd, timeout, None, Stdio::null(), grant)
}

// Forge diagnostics must never be parsed as evidence or returned in errors.
pub fn separate(cmd: Command, timeout: Duration) -> io::Result<(Output, Vec<u8>)> {
    let (mut reader, writer) = UnixStream::pair()?;
    reader.set_read_timeout(Some(Duration::from_millis(100)))?;
    let start = Instant::now();
    let diagnostics = std::thread::spawn(move || {
        let mut data = Vec::new();
        let mut buffer = [0; 8192];
        while start.elapsed() < timeout {
            match reader.read(&mut buffer) {
                Ok(0) => break,
                Ok(n) => {
                    let take = n.min(65536 - data.len());
                    data.extend_from_slice(&buffer[..take])
                }
                Err(e)
                    if matches!(
                        e.kind(),
                        io::ErrorKind::Interrupted
                            | io::ErrorKind::WouldBlock
                            | io::ErrorKind::TimedOut
                    ) => {}
                Err(_) => break,
            }
        }
        data
    });
    let result = capture(cmd, timeout, Some(writer), Stdio::null(), None);
    Ok((
        result?,
        diagnostics
            .join()
            .map_err(|_| io::Error::other("diagnostic reader failed"))?,
    ))
}
pub fn consume(cmd: Command, bundle: std::fs::File) -> io::Result<Output> {
    capture(
        cmd,
        Duration::from_secs(10),
        None,
        Stdio::from(bundle),
        None,
    )
}
fn capture(
    mut cmd: Command,
    timeout: Duration,
    stderr: Option<UnixStream>,
    stdin: Stdio,
    grant: Option<std::fs::File>,
) -> io::Result<Output> {
    let (mut reader, writer) = UnixStream::pair()?;
    let other = match stderr {
        Some(s) => s,
        None => writer.try_clone()?,
    };
    reader.set_read_timeout(Some(Duration::from_millis(20)))?;
    let mut child = cmd
        .process_group(0)
        .stdout(OwnedFd::from(writer))
        .stderr(OwnedFd::from(other))
        .stdin(stdin)
        .spawn()?;
    // Serialize the launch with revoke, without delaying revoke for the
    // duration of an already running build or test.
    drop(grant);
    drop(cmd);
    let start = Instant::now();
    let mut data = Vec::new();
    let mut buffer = [0; 65536];
    let mut eof = false;
    loop {
        if start.elapsed() >= timeout {
            // SAFETY: the unreaped child leads a private process group. Its PID
            // cannot be reused until wait. Stop descendants holding the stream open too.
            unsafe {
                libc::kill(-(child.id() as i32), libc::SIGKILL);
            }
            let _ = child.kill();
            child.wait()?;
            return Ok(Output { code: None, data });
        }
        if eof {
            if let Some(status) = child.try_wait()? {
                return Ok(Output {
                    code: status.code().or_else(|| status.signal().map(|n| -n)),
                    data,
                });
            }
            std::thread::sleep(Duration::from_millis(2));
            continue;
        }
        match reader.read(&mut buffer) {
            Ok(0) => eof = true,
            Ok(n) => data.extend_from_slice(&buffer[..n]),
            Err(e)
                if matches!(
                    e.kind(),
                    io::ErrorKind::Interrupted
                        | io::ErrorKind::WouldBlock
                        | io::ErrorKind::TimedOut
                ) => {}
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(e);
            }
        }
    }
}
