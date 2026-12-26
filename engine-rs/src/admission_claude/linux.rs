//! Linux admission requires a dedicated loopback-only network namespace.
//! Landlock controls TCP ports, not IP addresses. Never run on a routed host.
use std::{
    fs::{self, OpenOptions},
    io,
    os::{
        fd::{AsRawFd, FromRawFd, OwnedFd},
        unix::{fs::OpenOptionsExt, process::CommandExt},
    },
    path::Path,
    process::Command,
};

const EXEC: u64 = 1;
const WRITE: u64 = 1 << 1;
const READ: u64 = 1 << 2;
const TREE: u64 = READ | (1 << 3);
// Remove directories/files, create directories/regular files, refer and truncate.
const WRITABLE: u64 =
    TREE | WRITE | (1 << 4) | (1 << 5) | (1 << 7) | (1 << 8) | (1 << 13) | (1 << 14);
const CONNECT_TCP: u64 = 2;

fn checked(rc: libc::c_long) -> io::Result<libc::c_long> {
    if rc < 0 {
        Err(io::Error::last_os_error())
    } else {
        Ok(rc)
    }
}

// Linux UAPI landlock_path_beneath_attr has no trailing padding.
#[repr(C, packed)]
struct Beneath {
    rights: u64,
    fd: i32,
}

fn allow(rules: &OwnedFd, path: &Path, rights: u64) -> io::Result<()> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_PATH)
        .open(path)?;
    let rule = Beneath {
        rights,
        fd: file.as_raw_fd(),
    };
    // SAFETY: rule and both descriptors remain live through the synchronous syscall.
    checked(unsafe { libc::syscall(libc::SYS_landlock_add_rule, rules.as_raw_fd(), 1, &rule, 0) })?;
    Ok(())
}

fn ruleset(cli: &Path, plugin: &Path, repo: &Path, home: &Path, port: u16) -> io::Result<OwnedFd> {
    let net = fs::read_to_string("/proc/net/dev")?;
    let devices: Vec<_> = net
        .lines()
        .skip(2)
        .map(|s| s.split(':').next().unwrap_or("").trim())
        .collect();
    if devices != ["lo"] {
        return Err(io::Error::other("loopback-only network required"));
    }
    // SAFETY: VERSION has no attribute pointer. ABI 6 adds signal and abstract socket scopes.
    let abi = checked(unsafe { libc::syscall(libc::SYS_landlock_create_ruleset, 0, 0, 1) })?;
    if abi < 6 {
        return Err(io::Error::other("Landlock ABI 6 required"));
    }
    // Handle every ABI 6 filesystem right, TCP bind/connect, both isolation scopes.
    let attr = [(1u64 << 16) - 1, 3, 3];
    // SAFETY: the three u64 fields match the ABI; take ownership only after success.
    let fd = checked(unsafe {
        libc::syscall(
            libc::SYS_landlock_create_ruleset,
            attr.as_ptr(),
            size_of_val(&attr),
            0,
        )
    })?;
    // SAFETY: the successful call returned a new descriptor owned only here.
    let rules = unsafe { OwnedFd::from_raw_fd(fd as i32) };
    let relay = [CONNECT_TCP, u64::from(port)];
    // SAFETY: landlock_net_port_attr is two u64 fields, port in host byte order.
    checked(unsafe {
        libc::syscall(
            libc::SYS_landlock_add_rule,
            rules.as_raw_fd(),
            2,
            relay.as_ptr(),
            0,
        )
    })?;
    allow(&rules, cli, READ | EXEC)?;
    allow(&rules, plugin, TREE)?;
    allow(&rules, &plugin.join("bin/deliver-engine"), READ | EXEC)?;
    allow(&rules, repo, TREE)?;
    allow(&rules, &repo.join(".agents/deliver/reports"), WRITABLE)?;
    allow(&rules, home, WRITABLE)?;
    for (name, rights) in [
        ("/bin/sh", READ | EXEC),
        ("/bin/bash", READ | EXEC),
        ("/usr/bin/git", READ | EXEC),
        ("/usr/lib", TREE | EXEC),
        ("/lib", TREE | EXEC),
        ("/lib64", TREE | EXEC),
        ("/dev/null", READ | WRITE),
        ("/dev/urandom", READ),
        ("/etc/ld.so.cache", READ),
        ("/etc/localtime", READ),
        ("/etc/nsswitch.conf", READ),
        ("/etc/hosts", READ),
        ("/etc/passwd", READ),
        ("/usr/share/zoneinfo", TREE),
    ] {
        if Path::new(name).exists() {
            allow(&rules, Path::new(name), rights)?;
        }
    }
    Ok(rules)
}

// Only native IPv4 stream sockets. Prevent other ABIs and io_uring from
// bypassing the socket policy. Deny metadata edits outside Landlock's scope.
fn filter() -> Vec<libc::sock_filter> {
    use libc::*;
    let stmt = |code: u32, k: u32| sock_filter {
        code: code as u16,
        jt: 0,
        jf: 0,
        k,
    };
    let eq = |k: u32, jt: u8, jf: u8| sock_filter {
        code: (BPF_JMP | BPF_JEQ | BPF_K) as u16,
        jt,
        jf,
        k,
    };
    let load = |offset| stmt(BPF_LD | BPF_W | BPF_ABS, offset);
    let deny = stmt(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM as u32);
    let pass = stmt(BPF_RET | BPF_K, SECCOMP_RET_ALLOW);
    #[cfg(target_arch = "aarch64")]
    let arch = 0xc00000b7;
    #[cfg(target_arch = "x86_64")]
    let arch = 0xc000003e;
    #[cfg(not(any(target_arch = "aarch64", target_arch = "x86_64")))]
    let arch = 0; // No matching Linux audit architecture, deny all.
    let mut f = vec![
        load(4),
        eq(arch, 1, 0),
        deny,
        load(0),
        sock_filter {
            code: (BPF_JMP | BPF_JSET | BPF_K) as u16,
            jt: 0,
            jf: 1,
            k: 0x40000000,
        },
        deny,
    ];
    for nr in [
        SYS_io_uring_setup,
        SYS_setns,
        SYS_unshare,
        SYS_ptrace,
        SYS_process_vm_writev,
        SYS_fchmod,
        SYS_fchmodat,
        SYS_fchmodat2,
        SYS_fchown,
        SYS_fchownat,
        SYS_utimensat,
        SYS_setxattr,
        SYS_lsetxattr,
        SYS_fsetxattr,
        SYS_removexattr,
        SYS_lremovexattr,
        SYS_fremovexattr,
        #[cfg(target_arch = "x86_64")]
        SYS_chmod,
        #[cfg(target_arch = "x86_64")]
        SYS_chown,
        #[cfg(target_arch = "x86_64")]
        SYS_lchown,
        #[cfg(target_arch = "x86_64")]
        SYS_utime,
        #[cfg(target_arch = "x86_64")]
        SYS_utimes,
        #[cfg(target_arch = "x86_64")]
        SYS_futimesat,
    ] {
        f.extend([eq(nr as u32, 0, 1), deny]);
    }
    // seccomp_data.args[0..3] are 64-bit little-endian slots.
    f.extend([
        eq(SYS_socket as u32, 1, 0),
        pass,
        load(16),
        eq(AF_INET as u32, 1, 0),
        deny,
        load(24),
        stmt(BPF_ALU | BPF_AND | BPF_K, 15),
        eq(SOCK_STREAM as u32, 1, 0),
        deny,
        load(32),
        eq(0, 2, 0),
        eq(IPPROTO_TCP as u32, 1, 0),
        deny,
        pass,
    ]);
    f
}

pub(super) fn command(
    cli: &Path,
    plugin: &Path,
    repo: &Path,
    home: &Path,
    port: u16,
) -> io::Result<Command> {
    let rules = ruleset(cli, plugin, repo, home, port)?;
    let mut program = filter();
    let mut cmd = Command::new(cli);
    // SAFETY: no allocation or locks after fork. The filter and ruleset are
    // owned by the closure and the kernel copies the filter before returning.
    unsafe {
        cmd.pre_exec(move || {
            let code = libc::sock_fprog {
                len: program.len() as u16,
                filter: program.as_mut_ptr(),
            };
            checked(libc::syscall(
                libc::SYS_close_range,
                3u32,
                u32::MAX,
                libc::CLOSE_RANGE_CLOEXEC,
            ))?;
            if libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0 {
                return Err(io::Error::last_os_error());
            }
            checked(libc::syscall(
                libc::SYS_landlock_restrict_self,
                rules.as_raw_fd(),
                0,
            ))?;
            if libc::prctl(libc::PR_SET_SECCOMP, libc::SECCOMP_MODE_FILTER, &code) != 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(())
        });
    }
    Ok(cmd)
}
