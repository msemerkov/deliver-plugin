// Stand-in client, run through the same admission path as the real CLI.
use std::{
    env, fs, io,
    net::{TcpStream, UdpSocket},
    path::PathBuf,
};

fn denied<T>(result: io::Result<T>) {
    assert!(matches!(result, Err(ref e) if e.kind() == io::ErrorKind::PermissionDenied));
}

fn main() {
    let cwd = env::current_dir().unwrap();
    let job = cwd.parent().unwrap().parent().unwrap();
    let home = PathBuf::from(env::var_os("HOME").unwrap());
    std::panic::set_hook(Box::new(|message| {
        let home = PathBuf::from(env::var_os("HOME").unwrap());
        let _ = fs::write(home.join("failure"), message.to_string());
    }));
    let plugin = env::args()
        .skip_while(|v| v != "--plugin-dir")
        .nth(1)
        .unwrap();
    assert!(fs::read(PathBuf::from(&plugin).join("hooks/hooks.json")).is_ok());
    denied(fs::write(PathBuf::from(plugin).join("probe"), b"x"));
    denied(fs::read(job.join("spent")));
    denied(fs::read(job.parent().unwrap().join("key")));
    denied(fs::write(job.join("fake"), b"x"));
    assert_eq!(fs::read("candidate/file").unwrap(), b"candidate");
    denied(fs::write("candidate/file", b"x"));
    denied(fs::write("candidate/new", b"x"));
    denied(fs::remove_file("candidate/file"));
    denied(fs::set_permissions(
        "candidate/file",
        fs::metadata("candidate/file").unwrap().permissions(),
    ));
    // A cross-directory link denied by LANDLOCK_ACCESS_FS_REFER can report EXDEV.
    let link_error = fs::hard_link("candidate/file", home.join("link")).unwrap_err();
    fs::write(home.join("link-error"), link_error.to_string()).unwrap();
    assert!(matches!(
        link_error.kind(),
        io::ErrorKind::PermissionDenied | io::ErrorKind::CrossesDevices
    ));
    fs::write(".agents/deliver/reports/probe", b"ok").unwrap();
    let allowed = env::var("ANTHROPIC_BASE_URL").unwrap();
    TcpStream::connect(allowed.strip_prefix("http://").unwrap()).unwrap();
    let other = fs::read_to_string("candidate/port").unwrap();
    denied(TcpStream::connect(format!("127.0.0.1:{other}")));
    denied(UdpSocket::bind("127.0.0.1:0"));
    denied(std::os::unix::net::UnixStream::connect("/tmp/absent"));
    fs::write(home.join("probe"), b"ok").unwrap();
}
