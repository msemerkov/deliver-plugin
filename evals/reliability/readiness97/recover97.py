"""Recover an interrupted batch in an existing private light checkout."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import batch97


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    root = parser.parse_args().checkout
    state = root / ".agents/deliver/state.json"
    if not root.is_absolute() or state.resolve(strict=True) != state:
        parser.error("expected a physical controller checkout with a state file")
    print("restored" if batch97.recover(root, state.read_bytes) else "clean")


if __name__ == "__main__":
    main()
