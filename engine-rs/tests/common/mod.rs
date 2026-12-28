mod sandbox;
pub use sandbox::Sandbox;

impl Sandbox {
    pub fn command(&self, args: &[&str]) -> std::process::Command {
        let mut cmd = self.base(env!("CARGO_BIN_EXE_deliver-engine"));
        cmd.args(args);
        cmd
    }
}
