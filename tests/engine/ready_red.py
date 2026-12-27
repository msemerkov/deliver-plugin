"""One external regression assertion for the native ready command."""
from pathlib import Path
import subprocess

manifest = Path("engine-rs/Cargo.toml")
options = ["--locked", "--manifest-path", str(manifest)]
available = False
if manifest.is_file():
    subprocess.run(["cargo", "build", *options], check=True)
    help_result = subprocess.run(
        ["cargo", "run", "--quiet", *options, "--", "ready", "--help"],
        capture_output=True, text=True,
    )
    available = help_result.returncode == 0 and all(
        name in help_result.stdout for name in ("authorize", "claim", "decide", "revoke")
    )
assert available, "ready command unavailable"
