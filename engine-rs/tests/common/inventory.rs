use std::{
    collections::BTreeMap,
    fs,
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
};
type Inventory = BTreeMap<PathBuf, (u32, u64, u64, i64, i64, i64, i64)>;

pub fn inventory(root: &Path) -> Inventory {
    fn walk(path: &Path, entries: &mut Inventory) {
        for entry in fs::read_dir(path).unwrap() {
            let path = entry.unwrap().path();
            let m = path.symlink_metadata().unwrap();
            entries.insert(
                path.clone(),
                (
                    m.mode(),
                    m.ino(),
                    m.len(),
                    m.mtime(),
                    m.mtime_nsec(),
                    m.ctime(),
                    m.ctime_nsec(),
                ),
            );
            if m.is_dir() {
                walk(&path, entries);
            }
        }
    }
    let mut entries = BTreeMap::new();
    walk(root, &mut entries);
    entries
}
