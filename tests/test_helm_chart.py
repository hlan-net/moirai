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


def test_every_workload_that_caches_or_ingests_has_redis() -> None:
    """The worker and the scheduler ingest and then clear the stream cache (#410)."""
    docs = _render()

    hosts = _workloads_with(docs, "REDIS_HOST")
    passwords = _workloads_with(docs, "REDIS_PASSWORD")

    assert set(hosts.values()) == {"moirai-redis"}
    assert hosts.keys() <= passwords.keys()  # the Redis server has one too
    assert hosts.keys() == {
        "moirai-api",
        "moirai-mcp-server",
        "moirai-worker",
        "moirai-scheduler",
    }


def test_without_redis_no_workload_is_given_it() -> None:
    docs = _render("--set", "redis.enabled=false")

    assert _workloads_with(docs, "REDIS_HOST") == {}


def _worker(docs: list[dict]) -> dict:
    (worker,) = [d for d in docs if d["metadata"]["name"] == "moirai-worker"]
    return worker


def test_event_groups_are_off_by_default() -> None:
    docs = _render()

    worker = _worker(docs)
    assert _workloads_with(docs, "EVENT_EMBEDDING_ENABLED") == {}
    assert _workloads_with(docs, "REDIS_HOST").keys() == {
        "moirai-api",
        "moirai-mcp-server",
        "moirai-worker",
        "moirai-scheduler",
    }
    assert "strategy" not in worker["spec"]
    assert not [d for d in docs if d["kind"] == "PersistentVolumeClaim"]
    container = _pod_spec(worker)["containers"][0]
    assert container["resources"]["limits"]["memory"] == "512Mi"


def test_event_groups_give_the_worker_the_model_redis_and_memory() -> None:
    docs = _render("--set", "eventGroups.enabled=true")

    worker = _worker(docs)
    spec = _pod_spec(worker)
    container = spec["containers"][0]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert _workloads_with(docs, "EVENT_EMBEDDING_ENABLED") == {"moirai-worker": "true"}
    assert env["EMBEDDING_MODEL_DIR"] == "/data/models"
    assert env["EMBEDDING_THREADS"] == "2"
    assert env["REDIS_HOST"] == "moirai-redis"
    assert "REDIS_PASSWORD" in env
    assert container["resources"]["limits"]["memory"] == "2Gi"
    assert {"name": "embedding-models", "mountPath": "/data/models"} in container[
        "volumeMounts"
    ]
    assert {
        "name": "embedding-models",
        "persistentVolumeClaim": {"claimName": "moirai-embedding-models"},
    } in spec["volumes"]
    assert spec["securityContext"] == {"fsGroup": 1000}
    # One pod at a time: the volume can be mounted by one.
    assert worker["spec"]["strategy"] == {"type": "Recreate"}
    (claim,) = [d for d in docs if d["kind"] == "PersistentVolumeClaim"]
    assert claim["metadata"]["name"] == "moirai-embedding-models"
    assert claim["spec"]["resources"]["requests"]["storage"] == "2Gi"


def test_event_groups_without_a_claim_keep_the_model_in_the_pod() -> None:
    docs = _render(
        "--set",
        "eventGroups.enabled=true",
        "--set",
        "eventGroups.persistence.enabled=false",
    )

    volumes = _pod_spec(_worker(docs))["volumes"]
    assert {"name": "embedding-models", "emptyDir": {}} in volumes
    assert not [d for d in docs if d["kind"] == "PersistentVolumeClaim"]


def test_event_groups_need_redis() -> None:
    with pytest.raises(subprocess.CalledProcessError) as error:
        _render("--set", "eventGroups.enabled=true", "--set", "redis.enabled=false")

    assert "eventGroups.enabled needs redis.enabled" in error.value.stderr


def test_no_workload_gets_a_variable_nothing_reads() -> None:
    # ENVIRONMENT and OPEN_WEBUI_ENDPOINT were passed until 1.0 (#450); no
    # code reads them.
    docs = _render()

    assert _workloads_with(docs, "ENVIRONMENT") == {}
    assert _workloads_with(docs, "OPEN_WEBUI_ENDPOINT") == {}


@pytest.mark.parametrize("value, expected", [(None, "false"), ("true", "true")])
def test_public_read_can_be_set(value: str | None, expected: str) -> None:
    args = ["--set", f"api.allowPublicRead={value}"] if value else []

    found = _workloads_with(_render(*args), "ALLOW_PUBLIC_READ")

    assert found == {"moirai-api": expected}


@pytest.mark.parametrize("value, expected", [(None, "false"), ("true", "true")])
def test_registration_is_closed_unless_set(value: str | None, expected: str) -> None:
    args = ["--set", f"api.allowRegistration={value}"] if value else []

    found = _workloads_with(_render(*args), "ALLOW_REGISTRATION")

    assert found == {"moirai-api": expected}


def test_the_mcp_server_replicas_come_from_its_own_value() -> None:
    docs = _render("--set", "mcpServer.replicaCount=1", "--set", "api.replicaCount=3")

    replicas = {
        doc["metadata"]["name"]: doc["spec"]["replicas"]
        for doc in docs
        if doc.get("kind") == "Deployment"
    }

    assert replicas["moirai-mcp-server"] == 1
    assert replicas["moirai-api"] == 3


def test_the_release_values_render() -> None:
    docs = _render("-f", str(CHART / "values-release.yaml"))

    assert any(doc.get("kind") == "CronJob" for doc in docs)


def test_couchdb_gets_no_section_it_ignores() -> None:
    docs = _render()
    rendered = yaml.safe_dump_all(docs)

    assert "databaseConfig" not in rendered
