"""Run bookkeeping and lossless CSV output shared by experiment entry points."""

import csv
import hashlib
import json
import platform
import re
import shlex
import subprocess
import sys
from datetime import datetime
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def csv_value(value):
    if isinstance(value, Decimal):
        return format(value, "f") if value else "0"
    return value


def write_csv(path: Path, rows: list[dict]) -> None:
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: csv_value(value) for key, value in row.items()})


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def relative(path: Path) -> str:
    return str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)


class Run:
    def __init__(self, run_id: str, step: str, root: Path = ROOT):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", run_id):
            raise ValueError("invalid run_id")
        self.id = run_id
        self.step = step
        self.results = root / "results" / run_id
        self.figures = root / "figures" / run_id
        self.reports = root / "reports" / run_id
        for directory in (self.results, self.figures, self.reports):
            directory.mkdir(parents=True, exist_ok=True)
            if any(directory.glob(f"{step}_*")):
                raise FileExistsError(f"{step} already exists in {directory}, use a new run_id")
        self.manifest = self.results / f"{step}_manifest.json"
        self.record = {
            "run_id": run_id,
            "step": step,
            "started": datetime.now().astimezone().isoformat(timespec="seconds"),
            "command": shlex.join(sys.orig_argv),
            "cwd": str(Path.cwd()),
            "python": platform.python_version(),
            "executable": sys.executable,
            "dependencies": {
                pkg: version(pkg) for pkg in ("PyYAML", "matplotlib", "numpy", "pytest")
            },
        }

    def test(self, test_file: str) -> None:
        cmd = [sys.executable, "-m", "pytest", "-q", test_file]
        proc = subprocess.run(
            cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )
        (self.results / f"{self.step}_tests.txt").write_text(proc.stdout, encoding="utf-8")
        self.record["tests"] = dict(
            command=shlex.join(cmd),
            exit_code=proc.returncode,
            summary=proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else "",
        )
        print(proc.stdout, end="")

    def finish(self, inputs: list[Path], **checks) -> None:
        outputs = [
            p
            for folder in (self.results, self.figures, self.reports)
            for p in sorted(folder.glob(f"{self.step}_*"))
        ]
        self.record.update(
            finished=datetime.now().astimezone().isoformat(timespec="seconds"),
            input_sha256={relative(p): fingerprint(p) for p in inputs},
            artifact_sha256={relative(p): fingerprint(p) for p in outputs},
            manifest=relative(self.manifest),
            checks=checks,
        )
        with self.manifest.open("x", encoding="utf-8") as f:
            json.dump(self.record, f, indent=2, ensure_ascii=False)
            f.write("\n")
