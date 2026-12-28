"""One-file author replies for the two local pilot rehearsals. No model transport."""
import json
from pathlib import Path
import tempfile

import batch97
import gate97
import prepare97
import suite97


def unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate key")
    return result


def decode(raw, request):
    if type(raw) is not bytes or len(raw) > 6 * batch97.LIMIT + 1024:
        raise ValueError("invalid reply size")
    response = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if (type(response) is not dict or set(response) != {*request, "content"}
            or any(response[k] != v for k, v in request.items())):
        raise ValueError("foreign reply")
    text = response["content"]
    if not isinstance(text, str) or not text.strip() or "\0" in text or len(text.encode()) > batch97.LIMIT:
        raise ValueError("invalid content")
    return text.encode()


def transfer(work, pair, arm, role, respond, decide=batch97.operator):
    module, _ = prepare97.PAIRS[pair]
    test, product = f"test_{pair}.py", f"deliver_engine/{module}.py"
    step, path = {"tests": ("red", test), "implementation": ("implement", product)}[role]
    route = {"light": "light", "full": "spec"}[arm]

    def current():
        state = gate97.read(work)
        if (state["route"] != route or state["step"] != step
                or state["config"]["product"] != [product] or state["config"]["tests"] != [test]):
            raise ValueError("unexpected author phase")
        return gate97.digest(state).encode()

    state = current()
    baseline = batch97.snapshot(work, suite97.MODULES + ["checks.py", test])
    if (dict(baseline)[test] is None) != (role == "tests"):
        raise ValueError("unexpected test presence")
    binding = gate97.digest([state.decode(), pair, arm, role,
                             [[n, batch97.digest(b) if b is not None else None] for n, b in baseline]])
    request = dict(binding=binding, role=role, path=path)
    raw = respond(request.copy(), dict(baseline))
    content = decode(raw, request)
    with tempfile.TemporaryDirectory(dir=work.parent) as tmp:
        worker = Path(tmp)
        dest = worker / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        plan = batch97.capture(worker, work, baseline, [path], state, step, output_mode=0o644)
        return batch97.commit(plan, worker, work, current, decide)
