"""Trusted JUnit bridge for the two fixed offline regressions only."""
import os
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0,str(Path(__file__).resolve().parent))
import batch97
import prepare97
import runner97

METHODS = {"01":"test_total_type","02":"test_label_overflow"}
MODULES = ["deliver_engine/"+name+".py" for name in prepare97.FILES]


def target(pair):
    return f"test_{pair}.Regression.{METHODS[pair]}"


def run(pair):
    phase = os.environ["DELIVER_TEST_PHASE"]
    test = "test_"+pair+".py"
    if (phase not in ("red","green") or os.environ["DELIVER_TEST_ID"] != target(pair)
            or os.environ["DELIVER_TEST_PATH"] != test):
        raise ValueError("unexpected test selection")
    files = batch97.snapshot(Path.cwd(),MODULES+[test,"checks.py"])
    helper = ("target.py",(prepare97.SOURCE/"target.py").read_bytes())
    status = runner97.run(tuple(sorted((*files,helper))),"target.py")
    suite = ET.Element("testsuite")
    discovered = ET.SubElement(suite,"discovery")
    for name in (target(pair),"baseline","test_file"):
        ET.SubElement(discovered,"test",id=name)
    case = ET.SubElement(suite,"testcase",name=target(pair),file=test)
    if status == 42:
        ET.SubElement(case,"failure",type="AssertionError",message="pilot97 regression")
    if phase == "green":
        for name, script in (("baseline","checks.py"),("test_file",test)):
            if runner97.run(files,script) != 0:
                raise ValueError("complete test file failed")
            ET.SubElement(suite,"testcase",name=name)
    with open(os.environ["DELIVER_TEST_REPORT"],"xb") as out:
        ET.ElementTree(suite).write(out)
    return int(status != 0)


if __name__ == "__main__":
    sys.exit(run(sys.argv[1]))
