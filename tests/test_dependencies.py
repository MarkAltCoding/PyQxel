"""Every build installs the same, pinned packages, so a bad release of one reaches no build
before someone has chosen it."""

import json
import re

import yaml  # type: ignore[import-untyped]  # installed with uvicorn[standard]
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from app.core.config import PROJECT_ROOT


def _requirements(name: str) -> list[Requirement]:
    lines = (line.split(" #")[0].strip() for line in (PROJECT_ROOT / name).read_text().splitlines())
    return [Requirement(line) for line in lines if line and not line.startswith("#")]


def test_every_python_package_is_pinned() -> None:
    """Each package asked for has one exact, finished version its floor allows."""
    pins: dict[str, Version] = {}
    for pin in _requirements("constraints.txt"):
        [exact] = pin.specifier
        assert exact.operator == "==" and "*" not in exact.version, pin
        pins[canonicalize_name(pin.name)] = Version(exact.version)
    assert not [name for name, version in pins.items() if version.is_prerelease]
    asked = _requirements("requirements.txt") + _requirements("requirements-dev.txt")
    assert len(pins) > len(asked)  # What they install in turn is pinned too.
    for wanted in asked:
        assert wanted.specifier.contains(pins[canonicalize_name(wanted.name)]), wanted


def test_every_build_installs_only_the_pins() -> None:
    """No build installs a Python package without the pins, an npm one without the lock file,
    or runs one that is in neither."""
    builds = [PROJECT_ROOT / "Dockerfile", *(PROJECT_ROOT / ".github/workflows").glob("*.yml")]
    installs = 0
    for build in builds:
        for line in build.read_text().splitlines():
            if "pip install" in line:
                installs += 1
                assert "-c constraints.txt" in line, (build.name, line)
            assert not re.search(r"npm (install|i|add|update)\b|npx (--yes|-y)\b", line), line
    assert installs >= 3
    package = json.loads((PROJECT_ROOT / "web/package.json").read_text())
    assert not [name for name, script in package["scripts"].items() if "npx" in script]


def test_updates_wait_a_week() -> None:
    updates = yaml.safe_load((PROJECT_ROOT / ".github/dependabot.yml").read_text())["updates"]
    kinds = {"npm", "pip", "cargo", "github-actions"}
    assert {update["package-ecosystem"] for update in updates} == kinds
    assert all(update["cooldown"]["default-days"] >= 7 for update in updates)
    assert "min-release-age=7" in (PROJECT_ROOT / "web/.npmrc").read_text()
