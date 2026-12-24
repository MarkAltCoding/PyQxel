"""The GitHub Actions workflows, which run code from hundreds of packages, hold no more
power than each job needs: in 2025, attackers who changed one popular action's tags, or
published one package's bad version, took whatever secrets and tokens the job had."""

import re
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]  # installed with uvicorn[standard]

from app.core.config import PROJECT_ROOT

WORKFLOWS = sorted((PROJECT_ROOT / ".github" / "workflows").glob("*.y*ml"))


def _load(path: Any) -> dict[Any, Any]:
    loaded: dict[Any, Any] = yaml.safe_load(path.read_text())
    return loaded


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_a_workflow_starts_with_a_token_that_can_only_read(path: Any) -> None:
    assert _load(path)["permissions"] == {"contents": "read"}


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_a_workflow_never_runs_a_strangers_code_with_our_secrets(path: Any) -> None:
    """``pull_request_target`` and ``workflow_run`` give a stranger's pull request the
    repository's own secrets."""
    triggers = _load(path)[True]  # YAML reads the key "on" as true.
    assert not {"pull_request_target", "workflow_run"} & set(triggers)


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_every_action_is_pinned_and_checkout_leaves_no_token_behind(path: Any) -> None:
    for name, job in _load(path)["jobs"].items():
        for step in job["steps"]:
            action = step.get("uses")
            if action is None:
                continue
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", action), (name, action)
            if action.startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False, name


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_a_job_that_can_write_runs_no_packages(path: Any) -> None:
    """The job that writes a release only moves files the build made."""
    for name, job in _load(path)["jobs"].items():
        if "write" not in str(job.get("permissions", {})):
            continue
        commands = "\n".join(step.get("run", "") for step in job["steps"])
        assert not re.search(r"\b(npm|npx|pip|cargo|tauri|docker)\b", commands), name
        assert "secrets." not in str(job), name
