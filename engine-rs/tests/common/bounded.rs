//! Run each CLI in a private process group with a wall-clock limit.
use std::{
    env,
    fs::{self, File},
    io::{Read, Seek},
    os::unix::{fs::OpenOptionsExt, process::CommandExt},
    process::{Command, Output},
    sync::atomic::{AtomicU64, Ordering},
    thread,
    time::{Duration, Instant},
};

// An unlinked file cannot fill a pipe or leave us waiting for a grandchild
// that inherited stdout. Never reuse an existing path, even after a crash.
pub(crate) fn capture() -> File {
    static SEQ: AtomicU64 = AtomicU64::new(0);
    let path = env::temp_dir().join(format!(
        "deliver-capture-{}-{}",
        std::process::id(),
        SEQ.fetch_add(1, Ordering::Relaxed)
    ));
    let file = File::options()
        .create_new(true)
        .read(true)
        .write(true)
        .mode(0o600)
        .open(&path)
        .unwrap();
    fs::remove_file(path).unwrap();
    file
}
fn read(mut file: File) -> Vec<u8> {
    let length = file.metadata().unwrap().len();
    file.rewind().unwrap();
    let mut bytes = Vec::new();
    file.take(length).read_to_end(&mut bytes).unwrap();
    bytes
}

pub fn output(cmd: &mut Command, seconds: u64) -> Output {
    let stdout = capture();
    let stderr = capture();
    let mut child = cmd
        .process_group(0)
        .stdout(stdout.try_clone().unwrap())
        .stderr(stderr.try_clone().unwrap())
        .spawn()
        .unwrap();
    let started = Instant::now();
    loop {
        if let Some(status) = child.try_wait().unwrap() {
            return Output {
                status,
                stdout: read(stdout),
                stderr: read(stderr),
            };
        }
        if started.elapsed() >= Duration::from_secs(seconds) {
            // SAFETY: this unreaped child leads a private group created above.
            unsafe {
                libc::killpg(child.id() as libc::pid_t, libc::SIGKILL);
            }
            let _ = child.kill();
            child.wait().unwrap();
            panic!(
                "test command timed out after {seconds}s: {:?}",
                cmd.get_program()
            );
        }
        thread::sleep(Duration::from_millis(10));
    }
}
