"""Optional, immutable hints for reusing initial raw file fingerprints."""
import hashlib
import os
from pathlib import Path
import stat


def save(path, keys):
    # Exclusive creation preserves any existing local file. A partial write is
    # harmless: only the checksum in the authoritative state enables reuse.
    try:
        with path.open("xb") as file:
            file.write(keys)
    except OSError:
        return None
    return hashlib.sha256(keys).hexdigest()


def load(path, checksum):
    if not checksum:
        return None
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size % 32:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if hashlib.sha256(raw).hexdigest() != checksum:
        return None
    return {raw[i:i+32] for i in range(0, len(raw), 32)}, info


def entries(stages, others):
    rows = {}
    for item in stages:
        meta, name = item.split("\t", 1)
        rows[name] = meta if meta.startswith("100") and meta.endswith(" 0") else None
    for name in others:
        rows.setdefault(name, None)
    return rows


def key(path, record, info, value):
    # The stage record includes the Git object ID. Bind the actual SHA-256
    # fingerprint too: filters can make working bytes differ from the blob.
    fields = (f"{path}\0{record}\0{info.st_dev}:{info.st_ino}:{info.st_mode}:"
              f"{info.st_size}:{info.st_ctime_ns}:{info.st_mtime_ns}:{value}")
    return hashlib.sha256(os.fsencode(fields)).digest()


def regular(path):
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return info if stat.S_ISREG(info.st_mode) else None


def scan(root, names, fingerprint, capture, reuse, previous):
    base = os.path.abspath(root)
    parents = set()
    result = {}
    for name, record in names:
        path = base + "/" + name
        info = regular(path) if record and (capture is not None or reuse) else None
        if info and reuse and name in previous:
            keys, stamp = reuse
            # Avoid racy timestamps and foreign mounts. Never follow a changed
            # parent symlink, including one that still leads to the same inode.
            if (info.st_dev == stamp.st_dev and info.st_ctime_ns < stamp.st_mtime_ns
                    and info.st_ctime_ns % 1_000_000_000
                    and key(path, record, info, previous[name]) in keys):
                parent = os.path.dirname(path)
                if parent not in parents:
                    if os.path.realpath(parent) != parent:
                        raise ValueError("symlink_parent:" + str(Path(root) / name))
                    parents.add(parent)
                result[name] = previous[name]
                continue
        value = fingerprint(Path(root) / name)
        if value is not None:
            result[name] = value
            if capture is not None and info:
                capture.extend(key(path, record, info, value))
    return result
