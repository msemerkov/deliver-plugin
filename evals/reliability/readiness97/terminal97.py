"""Measure only operator input, leaving prompt generation and engine execution on the clock."""
import os
import pty
import select
import subprocess
import time


def read_input(prompt, timer, reason, output, source):
    if not output.isatty() or not source.isatty():
        raise ValueError("terminal required")
    output.write(prompt)
    output.flush()
    with timer.operator(reason):
        answer = source.readline(128)
    timer.check()
    if not answer.endswith("\n"):
        raise ValueError("missing terminal response")
    return answer


def gate(cmd, cwd, env, state, timer, code, ask):
    step = state["step"]
    if step not in ("gate_a","gate_b"):
        raise ValueError("not a gate")
    prompt = (f'{state["branch"]} · {step} · revision {state["revision"]} · {state["snapshot"][:12]}\n'
              f'Verify files and reports independently. Type to confirm:\napprove {code}\n')
    expected = prompt.replace("\n","\r\n").encode()
    master, slave = pty.openpty()
    try:
        until = time.monotonic() + min(30,timer.check())
        with subprocess.Popen(cmd,cwd=cwd,env=env,stdin=slave,stderr=slave,
                              stdout=subprocess.PIPE) as proc:
            try:
                received = bytearray()
                while len(received) < len(expected):
                    remaining = until - time.monotonic()
                    if proc.poll() is not None or remaining <= 0:
                        raise RuntimeError("gate prompt unavailable")
                    if select.select([master],[],[],min(remaining,.1))[0]:
                        received.extend(os.read(master,4096))
                        if not expected.startswith(received):
                            raise ValueError("unexpected gate prompt")
                answer = ask(prompt,timer,step)
                timer.check()
                if answer != f"approve {code}\n":
                    raise ValueError("gate not confirmed")
                os.write(master,answer.encode())
                stdout,_ = proc.communicate(timeout=min(30,timer.check()))
                return subprocess.CompletedProcess(cmd,proc.returncode,stdout)
            finally:
                if proc.poll() is None:
                    proc.kill()
    finally:
        os.close(slave)
        os.close(master)
