"""Static UTF-8 instruction footprint for #115, using the #85/102 baseline."""
import sys

from bench import ROOT
from report import instructions as baseline

sys.path.insert(0, str(ROOT / "lib"))
from deliver_engine import core, instructions

VERSIONS = {
    "2.4.0": "487fdd917c477c323d9fa52f589e774f2c1fc2e0",
    "2.7.0": "69f182b8fca43fa93b1e5886800216c4c74b598e",
}


def files(route, klass, order):
    """Include intake and setup even though init skips those steps."""
    entry = ROOT / "skills/deliver/SKILL.md"
    initial = {entry}
    total = {entry}
    state = core.initial(route, klass, order, "reading")
    for step in [*core.steps(route, order), "ci", "done"]:
        state["step"] = step
        guide = instructions.orchestrator(state, {"expected": core.expected(state)})
        path = ROOT / guide["path"]
        if "## " + guide["section"] not in path.read_text(encoding="utf-8").splitlines():
            raise ValueError(f"Missing section in {path}")
        if step in ("intake", "worktree", "classify"):
            initial.add(path)
        total.add(path)
        for role in guide["required_roles"]:
            if role.startswith("deliver-") and role != "deliver-spec-linter":
                total.add(ROOT / instructions.worker(state, role)["path"])
    return initial, total


def current():
    sizes = []
    for route, klass in (("light", "patch"), ("spec", "major")):
        groups = files(route, klass, "tests-first")
        if groups != files(route, klass, "code-first"):
            raise ValueError("Report each order separately")
        sizes.extend(sum(len(p.read_bytes()) for p in paths) for paths in groups)
    return sizes


def main():
    print("# Чтение инструкций №115, байты UTF-8\n")
    print("Один проход до done без повторов и восстановления. "
          "Каждый файл учитывается один раз. [Методика](README.md#чтение-инструкций-115).\n")
    print("| Версия | Старт light | Всего light | Старт major/spec | Всего major/spec |")
    print("|---|---:|---:|---:|")
    rows = {}
    for version, revision in VERSIONS.items():
        start, light, major = baseline(revision)
        rows[version] = (start, light, start, major)
        print(f"| {version} (`{revision[:7]}`) | {start} | {light} | {start} | {major} |")
    sizes = current()
    print("| Рабочая копия | " + " | ".join(map(str, sizes)) + " |")
    for version, row in rows.items():
        changes = [f"{100 * (n / old - 1):+.1f}%" for n, old in zip(sizes, row)]
        print(f"| К {version} | " + " | ".join(changes) + " |")
    for route, klass in (("light", "patch"), ("spec", "major")):
        start, total = files(route, klass, "tests-first")
        print(f"\n## {klass}/{route}\n")
        for label, paths in (("Старт", start), ("Дополнительно", total - start)):
            print(label + " — " + ", ".join(f"`{p.name}`" for p in sorted(paths)) + ".")


if __name__ == "__main__":
    main()
