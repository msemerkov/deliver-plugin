"""Export three self-contained test kits from the verified #121 and #106 artifacts."""
import hashlib
from pathlib import Path
import tarfile
import tempfile

import prepare122


TARGETS = {"mac": "Darwin arm64", "intel": "Darwin x86_64", "amd64": "Linux x86_64"}


def export(dest):
    dest.mkdir(parents=True, exist_ok=True)
    for key, platform in TARGETS.items():
        name = "deliver-122-" + platform.lower().replace(" ", "-")
        archive = dest / (name + ".tar")
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            prepare122.prepare(key, folder)
            (folder / "target").write_text(platform + "\n")
            (folder / "native122.sh").write_bytes(Path(__file__).with_suffix(".sh").read_bytes())
            with tarfile.open(archive, "x", format=tarfile.USTAR_FORMAT) as pack:
                for file in sorted(folder.iterdir()):
                    item = tarfile.TarInfo(name + "/" + file.name)
                    item.size = file.stat().st_size
                    item.mode = 0o755 if file.name == "reader" or file.suffix == ".sh" else 0o644
                    with file.open("rb") as stream:
                        pack.addfile(item, stream)
        print(hashlib.sha256(archive.read_bytes()).hexdigest(), archive.name, sep="  ")


if __name__ == "__main__":
    import sys
    export(Path(sys.argv[1]))
