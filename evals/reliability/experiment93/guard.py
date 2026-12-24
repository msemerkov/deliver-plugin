"""Own a single process group until it exits or its observer pipe closes."""
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time


def terminate(proc):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        time.sleep(.3)
        proc.poll()  # Reap a terminated leader before signalling survivors on macOS.
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


def main():
    # Keep the inherited lease open until cleanup, never pass it to the CLI.
    receipt = int(sys.argv[1])
    pipe = sys.stdin.buffer
    args, reply, auth = json.loads(pipe.readline())
    if not auth:
        return execute(args, reply, pipe, receipt)
    link = Path(os.environ["CODEX_HOME"])/"auth.json"
    link.symlink_to(auth)
    try:
        return execute(args, reply, pipe, receipt)
    finally:
        link.unlink(missing_ok=True)


def execute(args, reply, pipe, receipt):
    proc = subprocess.Popen(args, stdin=subprocess.PIPE, start_new_session=True)
    try:
        if reply:
            proc.stdin.write(reply.encode())
        proc.stdin.close()
        while proc.poll() is None:
            if select.select([pipe], [], [], .05)[0]:
                return 2
    finally:
        terminate(proc)
    if proc.returncode:
        return 2
    os.write(receipt, b"complete\n")
    os.fsync(receipt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
