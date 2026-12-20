"""Regression tests for repository CI and paper-workflow safety contracts."""

from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"


def _load_workflow(filename: str) -> dict:
    """Load workflow YAML without YAML 1.1 coercing the GitHub 'on' key."""
    path = WORKFLOWS / filename
    return yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def _uses(steps: list[dict]) -> set[str]:
    return {step["uses"] for step in steps if "uses" in step}


def test_paper_workflow_refuses_public_repositories_before_checkout() -> None:
    workflow = _load_workflow("paper-trading.yml")
    steps = workflow["jobs"]["paper-session"]["steps"]

    # This must remain the very first step: do not check out code or touch
    # workflow inputs/artifacts until repository visibility has been checked.
    guard = steps[0]
    assert guard["name"] == "Require a private repository for paper-state persistence"
    assert guard["if"] == "${{ github.event.repository.private != true }}"
    assert "exit 1" in guard["run"]
    assert "make this repository private" in guard["run"].lower()
    assert steps[1]["uses"] == "actions/checkout@v7"


def test_paper_workflow_has_minimal_token_permissions_and_bounded_artifacts() -> None:
    workflow = _load_workflow("paper-trading.yml")

    assert workflow["permissions"] == {
        "actions": "read",
        "contents": "read",
    }

    upload_steps = [
        step for step in workflow["jobs"]["paper-session"]["steps"]
        if step.get("uses") == "actions/upload-artifact@v7"
    ]
    assert len(upload_steps) == 2
    assert all(step["with"]["retention-days"] == "90" for step in upload_steps)


def test_ci_covers_stacked_pull_requests_and_declared_python_support() -> None:
    workflow = _load_workflow("ci.yml")

    assert workflow["on"]["push"]["branches"] == ["main", "build/**"]
    assert workflow["on"]["pull_request"]["branches"] == ["main", "build/**"]

    matrix_versions = set(
        workflow["jobs"]["full-suite"]["strategy"]["matrix"]["python-version"]
    )
    assert matrix_versions == {"3.10", "3.11", "3.12", "3.13"}


def test_workflows_use_current_node_24_compatible_action_majors() -> None:
    ci = _load_workflow("ci.yml")
    paper = _load_workflow("paper-trading.yml")

    assert _uses(ci["jobs"]["safety-regression"]["steps"]) == {
        "actions/checkout@v7",
        "actions/setup-python@v7",
    }
    assert _uses(ci["jobs"]["full-suite"]["steps"]) == {
        "actions/checkout@v7",
        "actions/setup-python@v7",
    }
    assert _uses(paper["jobs"]["paper-session"]["steps"]) >= {
        "actions/checkout@v7",
        "actions/setup-python@v7",
        "actions/github-script@v9",
        "actions/download-artifact@v8",
        "actions/upload-artifact@v7",
    }

def test_paper_workflow_is_restricted_to_the_canonical_main_branch() -> None:
    workflow = _load_workflow("paper-trading.yml")

    # Paper state is a single canonical account. CI tests development branches;
    # only an explicitly selected main-branch dispatch may persist that state.
    assert workflow["jobs"]["paper-session"]["if"] == "${{ github.ref == 'refs/heads/main' }}"
