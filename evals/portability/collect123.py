"""Read local gh run view metadata, job logs and artifacts. Emit only validated summaries."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit123 as audit

# The second commit only changes Node acquisition and the runner selection.
RUNS = {
    51966267325: "89575c1f7bc5755b14e2cd1bb2c898f0abb26938",
    51966719561: "46305f8a226d3c26c9e9a9382333e70d7b3a8e77",
}


def collect(directory):
    platforms = {}
    for runner in audit.RUNNERS:
        run = 51966719561 if runner == "macos-15" else 51966267325
        metadata = audit.load(directory / f"{run}.json")
        commit = RUNS[run]
        audit.require(metadata["databaseId"] == run and metadata["headSha"] == commit, "wrong revision")
        job, = [j for j in metadata["jobs"] if j["name"] == f"native ({runner})"]
        audit.require(job["conclusion"] == "success", f"failed job {runner}")
        for step in ("Verify unchanged candidate", "Compare release with 2.8", "Paired 107 series"):
            audit.require(any(s["name"] == step and s["conclusion"] == "success" for s in job["steps"]),
                          f"incomplete job {runner}")
        job_id = job["databaseId"]
        raw = (directory / f"{job_id}.log").read_bytes()
        folder = directory / str(run) / ("final-" + runner)
        report = audit.check_job(folder, runner, commit, raw)
        platforms[runner] = dict(report, run=run, job=job_id, commit=commit)
    return dict(inputs=audit.ARCHIVED_INPUTS, platforms=platforms)


if __name__ == "__main__":
    print(json.dumps(collect(Path(sys.argv[1])), indent=2, ensure_ascii=False))
