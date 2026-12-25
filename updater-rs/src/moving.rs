//! Some filesystems require write permission on the moved directory itself.
//! Keep current unchanged until the directory is sealed again.
use super::*;

fn seal(dir: &File) -> Result<()> {
    dir.set_permissions(Permissions::from_mode(0o500))?;
    dir.sync_all()?;
    Ok(())
}

impl Store {
    fn finish_move(&self) -> Result<()> {
        sync(&self.root.join("releases"))?;
        fs::remove_file(self.root.join(".moving"))?;
        sync(&self.root)
    }

    pub fn recover_move(&self) -> Result<()> {
        let marker = self.root.join(".moving");
        match marker.symlink_metadata() {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
            Ok(m)
                if m.is_file()
                    && m.nlink() == 1
                    && m.mode() & 0o7777 == 0o400
                    && m.uid() == unsafe { libc::geteuid() } => {}
            _ => return Err("unsafe move record".into()),
        }
        let body = read(&marker, 64)?;
        let (id, ino) = std::str::from_utf8(&body)?
            .split_once(':')
            .ok_or("invalid move record")?;
        let (id, ino) = (id.parse::<u64>()?, ino.parse::<u64>()?);
        for path in [
            self.version(id),
            self.root.join(format!("releases/.revoked-{id}")),
        ] {
            let m = match path.symlink_metadata() {
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
                other => other?,
            };
            if m.ino() != ino {
                return Err("move identity mismatch".into());
            }
            private_dir(&path, if m.mode() & 0o200 == 0 { 0o500 } else { 0o700 })?;
            seal(&File::open(path)?)?;
        }
        // Before the initial rename only an inactive .stage-* may exist.
        self.finish_move()
    }

    pub fn move_release(&self, id: u64, from: &Path, to: &Path) -> Result<()> {
        match fs::rename(from, to) {
            Ok(()) => return Ok(()),
            Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied => (),
            Err(e) => return Err(e.into()),
        }
        private_dir(from, 0o500)?;
        let dir = File::open(from)?;
        let tmp = temp(&self.root)?;
        write(
            &tmp,
            format!("{id}:{}", dir.metadata()?.ino()).as_bytes(),
            0o400,
        )?;
        fs::rename(tmp, self.root.join(".moving"))?;
        sync(&self.root)?;
        dir.set_permissions(Permissions::from_mode(0o700))?;
        let result = fs::rename(from, to);
        // Keep the open descriptor across rename, including a failed retry.
        seal(&dir)?;
        self.finish_move()?;
        Ok(result?)
    }
}
