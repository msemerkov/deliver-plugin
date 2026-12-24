"""Private, same-directory replacement for state and its projections."""
import os


def replace(path, text, *, sync_directory):
    # Exclusive creation also rejects symlinks. Never unlink a colliding path.
    tmp = path.with_name(".deliver-" + os.urandom(16).hex())
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    if sync_directory:
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
