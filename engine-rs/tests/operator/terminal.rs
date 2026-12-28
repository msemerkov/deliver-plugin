use super::*;
use std::{
    fs::File,
    io::{ErrorKind, Read, Write},
    os::unix::io::FromRawFd,
    process::{Child, Stdio},
    thread,
    time::{Duration, Instant},
};

pub struct Prompt {
    master: File,
    _slave: File,
    child: Child,
    pub preview: Value,
    pub challenge: String,
}
impl Drop for Prompt {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}
impl Prompt {
    pub fn open(cmd: &mut Command) -> Self {
        let (mut master, mut slave) = (-1, -1);
        // SAFETY: openpty initializes both descriptors. Wrap each once, then
        // disable echo so that only the program's stderr reaches the test.
        let (tty, slave) = unsafe {
            assert_eq!(
                libc::openpty(
                    &mut master,
                    &mut slave,
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    std::ptr::null_mut()
                ),
                0
            );
            let files = (File::from_raw_fd(master), File::from_raw_fd(slave));
            for fd in [master, slave] {
                assert_eq!(libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC), 0)
            }
            let mut attr = std::mem::zeroed();
            assert_eq!(libc::tcgetattr(slave, &mut attr), 0);
            attr.c_lflag &= !libc::ECHO;
            assert_eq!(libc::tcsetattr(slave, libc::TCSANOW, &attr), 0);
            assert_eq!(libc::fcntl(master, libc::F_SETFL, libc::O_NONBLOCK), 0);
            files
        };
        let child = cmd
            .stdin(slave.try_clone().unwrap())
            .stderr(slave.try_clone().unwrap())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let mut p = Self {
            master: tty,
            _slave: slave,
            child,
            preview: Value::Null,
            challenge: String::new(),
        };
        let mut bytes = Vec::new();
        let review_code = regex::Regex::new("^[a-f0-9]{12}$").unwrap();
        let extension_code = regex::Regex::new("^[A-F0-9]{6}$").unwrap();
        let started = Instant::now();
        loop {
            p.drain(&mut bytes);
            assert!(!bytes.contains(&0x1b));
            if bytes.ends_with(b"\n") {
                let data = std::str::from_utf8(&bytes).unwrap();
                let line = data.lines().last().unwrap();
                if let Some(tail) = line.strip_prefix("Type approve ") {
                    let (code, other) = tail.split_once(" or reject ").unwrap();
                    assert_eq!(code, other);
                    assert!(review_code.is_match(code));
                    p.challenge = format!("approve {code}");
                    p.preview =
                        serde_json::from_str(data.split_once("\nVerify the main").unwrap().0)
                            .unwrap();
                    return p;
                }
                if let Some(tail) = line.strip_prefix("extend-budget ") {
                    let (limits, code) = tail.rsplit_once(' ').unwrap();
                    assert!(extension_code.is_match(code));
                    p.preview = serde_json::from_str(limits).unwrap();
                    p.challenge = line.to_string();
                    return p;
                }
            }
            assert!(
                started.elapsed() < Duration::from_secs(15)
                    && p.child.try_wait().unwrap().is_none(),
                "missing prompt for {cmd:?}: {}",
                String::from_utf8_lossy(&bytes)
            );
            thread::sleep(Duration::from_millis(10));
        }
    }
    fn drain(&mut self, bytes: &mut Vec<u8>) {
        let mut buf = [0; 4096];
        loop {
            match self.master.read(&mut buf) {
                Ok(0) => return,
                Ok(n) => bytes.extend(&buf[..n]),
                Err(e) if e.kind() == ErrorKind::WouldBlock => return,
                Err(e) if e.kind() == ErrorKind::Interrupted => continue,
                Err(e) => panic!("{e}"),
            }
            assert!(bytes.len() < 65536)
        }
    }
    pub fn reply(mut self, line: &str, error: Option<&str>) -> Value {
        writeln!(self.master, "{line}").unwrap();
        let mut stderr = Vec::new();
        let start = Instant::now();
        let status = loop {
            self.drain(&mut stderr);
            if let Some(status) = self.child.try_wait().unwrap() {
                break status;
            }
            assert!(
                start.elapsed() < Duration::from_secs(15),
                "operator timeout"
            );
            thread::sleep(Duration::from_millis(10));
        };
        self.drain(&mut stderr);
        let mut stdout = Vec::new();
        self.child
            .stdout
            .take()
            .unwrap()
            .read_to_end(&mut stdout)
            .unwrap();
        assert_eq!(
            status.code(),
            Some(i32::from(error.is_some())),
            "{}",
            String::from_utf8_lossy(&stderr)
        );
        if let Some(reason) = error {
            assert!(stdout.is_empty());
            let doc: Value = serde_json::from_slice(&stderr).unwrap();
            assert_eq!(
                doc["reason"].as_str().unwrap().split(':').next().unwrap(),
                reason
            );
            doc
        } else {
            assert!(stderr.is_empty(), "{stderr:?}");
            serde_json::from_slice(&stdout).unwrap()
        }
    }
    pub fn confirm(self, error: Option<&str>) -> Value {
        let line = self.challenge.clone();
        self.reply(&line, error)
    }
}
