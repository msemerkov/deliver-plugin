"""Process a gate reply in the host's UserPromptSubmit lifecycle."""
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from deliver_engine.decisions import main

main()
