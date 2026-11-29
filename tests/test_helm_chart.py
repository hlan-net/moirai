"""The rendered Helm chart gives every workload the settings it reads."""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parent.parent / "helm"

pytestmark = pytest.mark.skipif(
    shutil.which("helm") is None, reason="helm is not installed"
)


def _render(*args: str) -> list[dict]:
    out = subprocess.run(
        ["helm", "template", "moirai", str(CHART), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [doc for doc in yaml.safe_load_all(out) if doc]


def _pod_spec(doc: dict) -> dict | None:
    if doc.get("kind") == "Deployment":
        return doc["spec"]["template"]["spec"]
    if doc.get("kind") == "CronJob":
        return doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    return None


def _workloads_with(docs: list[dict], variable: str) -> dict[str, str]:
    found = {}
    for doc in docs:
        spec = _pod_spec(doc)
        if spec is None:
            continue
        for container in spec["containers"]:
            for env in container.get("env", []):
                if env["name"] == variable:
                    found[doc["metadata"]["name"]] = env.get("value")
    return found


def test_article_expiration_reaches_every_workload_that_ingests_or_cleans_up() -> None:
    # The API, the worker and the scheduler call tasks.init.run, which starts
    # the cleanup; the MCP server builds an ArticleProcessor in read_feed.
    docs = _render("--set", "api.articleExpirationDays=45")

    found = _workloads_with(docs, "ARTICLE_EXPIRATION_DAYS")

    assert found == {
        "moirai-api": "45",
        "moirai-worker": "45",
        "moirai-scheduler": "45",
        "moirai-mcp-server": "45",
    }
