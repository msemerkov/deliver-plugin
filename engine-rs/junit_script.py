"""Optional project-side example for a single Python test ending in one assert.

Not part of the Deliver package. Run only on a trusted project test command.
"""
import ast
import os
from pathlib import Path
import sys
import xml.etree.ElementTree as ET


def main():
    if not __debug__ or len(sys.argv) != 2:
        raise ValueError("expected an unoptimized Python test")
    path = Path(sys.argv[1])
    tree = ast.parse(path.read_bytes(), filename=str(path))
    nodes = [node for node in ast.walk(tree) if isinstance(node, ast.Assert)]
    if (len(nodes) != 1 or nodes[0] is not tree.body[-1]
            or len(tree.body) > 1 and tree.body[-2].end_lineno == nodes[0].lineno):
        raise ValueError("expected one final assertion")
    code = compile(tree, str(path), "exec")
    report = Path(os.environ["DELIVER_TEST_REPORT"])
    suite = ET.Element("testsuite", tests="1")
    case = ET.SubElement(suite, "testcase", name=str(path), file=str(path))
    sys.path.insert(0, str(path.resolve().parent))
    sys.argv = sys.argv[1:]
    try:
        exec(code, {"__name__": "__main__", "__file__": str(path.resolve())})
    except AssertionError as exc:
        frame = exc.__traceback__.tb_next
        if frame.tb_next or frame.tb_frame.f_code is not code or frame.tb_lineno != nodes[0].lineno:
            raise
        ET.SubElement(case, "failure", type="AssertionError", message=str(exc))
        with report.open("xb") as out:
            ET.ElementTree(suite).write(out, encoding="utf-8")
        raise
    with report.open("xb") as out:
        ET.ElementTree(suite).write(out, encoding="utf-8")


if __name__ == "__main__":
    main()
