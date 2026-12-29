"""Asks osv.dev, the public vulnerability database, whether any package PyQxel is built from
has a known vulnerability: the npm, Rust, and Python versions the lock files name. It uses
nothing outside Python's own library, and sends only package names and versions.

    python scripts/audit.py

It ends with status 1 when it finds one that :data:`KNOWN` does not explain."""

import json
import re
import sys
import tomllib
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OSV = "https://api.osv.dev/v1"
BATCH = 500
"""Packages asked about in one request."""

LINUX_ONLY = "in GTK's bindings, which only a Linux app would use, and none is built"
LINUX_OPENER = (
    "in what opens links on Linux, for which no app is built; zbus 5.19.1 fixes it, and can be "
    "taken from January 4, 2027, once it is a week old"
)
UNMAINTAINED = "no longer maintained, not vulnerable; brought in by Tauri"
KNOWN: dict[str, str] = {
    "GHSA-wrw7-89jp-8q8g": LINUX_ONLY,
    "RUSTSEC-2024-0429": LINUX_ONLY,
    "RUSTSEC-2024-0370": UNMAINTAINED,
    "RUSTSEC-2026-0370": UNMAINTAINED,
    "RUSTSEC-2026-0371": UNMAINTAINED,
    "RUSTSEC-2026-0372": UNMAINTAINED,
    "RUSTSEC-2026-0543": UNMAINTAINED,
    "RUSTSEC-2026-0724": LINUX_OPENER,
}
"""Advisories looked at and left, with why."""

Package = tuple[str, str]


def npm_packages() -> set[Package]:
    lock = json.loads((ROOT / "web/package-lock.json").read_text())
    return {
        (path.rpartition("node_modules/")[2], entry["version"])
        for path, entry in lock["packages"].items()
        if "node_modules/" in path and "version" in entry
    }


def rust_packages() -> set[Package]:
    lock = tomllib.loads((ROOT / "web/src-tauri/Cargo.lock").read_text())
    return {(entry["name"], entry["version"]) for entry in lock["package"] if "source" in entry}


def python_packages() -> set[Package]:
    lines = (ROOT / "constraints.txt").read_text().splitlines()
    return {
        (found[1], found[2]) for line in lines if (found := re.match(r"([\w.-]+)==(\S+)", line))
    }


def _ask(path: str, body: object = None) -> Any:
    request = urllib.request.Request(
        f"{OSV}/{path}",
        None if body is None else json.dumps(body).encode(),
        {"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=60) as answer:
        return json.load(answer)


def advisories(ecosystem: str, packages: set[Package]) -> list[tuple[Package, str]]:
    """Each advisory osv.dev holds for one of ``packages``, with the package."""
    found: list[tuple[Package, str]] = []
    ordered = sorted(packages)
    for start in range(0, len(ordered), BATCH):
        batch = ordered[start : start + BATCH]
        queries = [
            {"package": {"name": name, "ecosystem": ecosystem}, "version": version}
            for name, version in batch
        ]
        results = _ask("querybatch", {"queries": queries})["results"]
        for package, result in zip(batch, results, strict=True):
            found += [(package, entry["id"]) for entry in result.get("vulns", [])]
    return found


def main() -> int:
    new = 0
    for ecosystem, packages in (
        ("npm", npm_packages()),
        ("crates.io", rust_packages()),
        ("PyPI", python_packages()),
    ):
        if not packages:
            print(f"{ecosystem}: no packages were read, so nothing was checked.")
            return 1
        found = advisories(ecosystem, packages)
        unknown = [entry for entry in found if entry[1] not in KNOWN]
        print(f"{ecosystem}: {len(packages)} packages, {len(unknown)} new advisories")
        for (name, version), advisory in unknown:
            summary = _ask(f"vulns/{advisory}").get("summary") or "no summary"
            print(f"  {name} {version}: https://osv.dev/{advisory} {summary}")
        new += len(unknown)
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
