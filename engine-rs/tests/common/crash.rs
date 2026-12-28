//! Exercise storage::crash_writer in its own process. Even a failed edit or
//! assertion must leave no stopped child holding the checkout lock.
use std::{
    io,
    os::unix::process::ExitStatusExt,
    process::{Child, Command, ExitStatus, Stdio},
    thread,
    time::{Duration, Instant},
};

struct Writer(Option<Child>);
impl Drop for Writer {
    fn drop(&mut self) {
        if let Some(child) = self.0.as_mut() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}
impl Writer {
    fn spawn(cmd: &mut Command) -> Self {
        Self(Some(cmd.stdout(Stdio::null()).spawn().unwrap()))
    }
    fn finish(mut self, seconds: u64) -> ExitStatus {
        let start = Instant::now();
        loop {
            if let Some(status) = self.0.as_mut().unwrap().try_wait().unwrap() {
                self.0 = None;
                return status;
            }
            assert!(
                start.elapsed() < Duration::from_secs(seconds),
                "writer timeout"
            );
            thread::sleep(Duration::from_millis(10));
        }
    }
}

pub fn kill(cmd: &mut Command) {
    let status = Writer::spawn(cmd).finish(15);
    assert_eq!(status.signal(), Some(libc::SIGKILL), "{status}");
}

pub fn edit_before_commit(cmd: &mut Command, edit: impl FnOnce()) {
    let mut writer = Writer::spawn(cmd);
    let pid = writer.0.as_ref().unwrap().id() as libc::pid_t;
    let start = Instant::now();
    loop {
        let mut status = 0;
        // SAFETY: this test owns the child and the status buffer.
        let seen = unsafe { libc::waitpid(pid, &mut status, libc::WNOHANG | libc::WUNTRACED) };
        if seen == pid {
            if !libc::WIFSTOPPED(status) {
                writer.0 = None; // waitpid already reaped the child.
                panic!("writer exited before fsync");
            }
            assert_eq!(libc::WSTOPSIG(status), libc::SIGSTOP);
            break;
        }
        if seen < 0 {
            let error = io::Error::last_os_error();
            if error.raw_os_error() == Some(libc::ECHILD) {
                writer.0 = None;
            }
            assert_eq!(error.kind(), io::ErrorKind::Interrupted, "{error}");
        }
        assert!(
            start.elapsed() < Duration::from_secs(15),
            "timeout waiting for fsync"
        );
        thread::sleep(Duration::from_millis(10));
    }
    edit();
    // SAFETY: the stopped writer remains owned by this test.
    assert_eq!(unsafe { libc::kill(pid, libc::SIGCONT) }, 0);
    assert!(writer.finish(10).success());
}
