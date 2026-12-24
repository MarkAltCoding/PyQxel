"""Writes ``constraints.txt``: the exact version of every Python package the server and the
tests install, so a bad release of one cannot reach a build before anyone has looked.

    venv/bin/python scripts/pin_python.py

It takes the newest versions ``requirements.txt`` and ``requirements-dev.txt`` allow that
have been public for a week, as Linux would install them. Install them after with
``venv/bin/pip install -r requirements.txt -r requirements-dev.txt -c constraints.txt``,
and run every check before committing."""

import json
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WAIT_DAYS = 7
"""Days a version must have been public: most bad releases are found and pulled sooner."""
HEADER = """\
# The exact version of every Python package installed, which requirements.txt and
# requirements-dev.txt only set floors for. Written by scripts/pin_python.py; do not edit.
"""


def main() -> None:
    before = datetime.now(timezone.utc) - timedelta(days=WAIT_DAYS)
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "report.json"
        command = [
            *(sys.executable, "-m", "pip", "install", "--quiet", "--dry-run"),
            *("--ignore-installed", "--only-binary=:all:", "--target", folder),
            *("--python-version", "3.14", "--report", str(report)),
            *("--uploaded-prior-to", before.strftime("%Y-%m-%dT%H:%M:%SZ")),
            *("--platform", "manylinux2014_x86_64", "--platform", "manylinux_2_28_x86_64"),
            *("-r", "requirements.txt", "-r", "requirements-dev.txt"),
        ]
        subprocess.run(command, cwd=ROOT, check=True)
        installed = json.loads(report.read_text())["install"]
    pins = {entry["metadata"]["name"].lower(): entry["metadata"]["version"] for entry in installed}
    unfinished = [f"{n} {v}" for n, v in pins.items() if not re.fullmatch(r"[\d.]+(\.post\d+)?", v)]
    if unfinished:
        sys.exit(f"Nothing was written, since only a prerelease fits: {', '.join(unfinished)}.")
    lines = [f"{name}=={version}\n" for name, version in sorted(pins.items())]
    (ROOT / "constraints.txt").write_text(HEADER + "".join(lines))
    print(f"Pinned {len(lines)} packages.")


if __name__ == "__main__":
    main()
