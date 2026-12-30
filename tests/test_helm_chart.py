"""The rendered Helm chart gives every workload the settings it reads."""

import re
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


def test_the_event_archive_reaches_every_workload_that_cleans_up() -> None:
    # The worker runs the cleanup (#545); the API and the scheduler get the
    # same value. Zero is a value of its own (no archive), not "unset".
    assert _workloads_with(_render(), "EVENT_ARCHIVE_DAYS") == {
        "moirai-api": "365",
        "moirai-worker": "365",
        "moirai-scheduler": "365",
    }
    docs = _render("--set", "api.eventArchiveDays=0")
    assert set(_workloads_with(docs, "EVENT_ARCHIVE_DAYS").values()) == {"0"}


def test_article_expiration_reaches_every_workload_that_ingests_or_cleans_up() -> None:
    # The worker runs the cleanup (#545) and ingests, as the API and the
    # scheduler may; the MCP server builds an ArticleProcessor in read_feed.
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


ROLLING = {
    "type": "RollingUpdate",
    "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0},
}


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
    assert worker["spec"]["strategy"] == ROLLING
    assert not [d for d in docs if d["kind"] == "PersistentVolumeClaim"]
    container = _pod_spec(worker)["containers"][0]
    assert container["resources"]["limits"]["memory"] == "512Mi"


def test_trends_are_off_until_asked_for_and_need_the_event_groups() -> None:
    assert _workloads_with(_render(), "EVENT_TRENDS_ENABLED") == {}
    assert (
        _workloads_with(
            _render("--set", "eventGroups.enabled=true"), "EVENT_TRENDS_ENABLED"
        )
        == {}
    )
    assert (
        _workloads_with(
            _render("--set", "eventGroups.trends=true"), "EVENT_TRENDS_ENABLED"
        )
        == {}
    )
    docs = _render("--set", "eventGroups.enabled=true,eventGroups.trends=true")
    assert _workloads_with(docs, "EVENT_TRENDS_ENABLED") == {"moirai-worker": "true"}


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
    (claim,) = [d for d in docs if d["kind"] == "PersistentVolumeClaim"]
    assert claim["metadata"]["name"] == "moirai-embedding-models"
    assert claim["spec"]["resources"]["requests"]["storage"] == "2Gi"


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--set", "eventGroups.enabled=true"],
        # The stored values of an upgrade with --reuse-values from before #480.
        ["--set", "worker.strategy=null"],
        ["--set", "eventGroups.enabled=true", "--set", "worker.strategy=null"],
    ],
)
def test_the_worker_starts_the_new_pod_first(args: list[str]) -> None:
    """A release whose image cannot be pulled leaves the old worker running (#480)."""
    worker = _worker(_render(*args))

    assert worker["spec"]["strategy"] == ROLLING
    # Without a readiness probe the new pod is "available" at once; it must
    # stay up for a while before the old one is stopped.
    assert worker["spec"]["minReadySeconds"] == 30


def test_the_worker_can_be_recreated() -> None:
    docs = _render(
        "--set", "eventGroups.enabled=true", "--set", "worker.strategy=Recreate"
    )

    assert _worker(docs)["spec"]["strategy"] == {"type": "Recreate"}


def test_an_unknown_worker_strategy_is_refused() -> None:
    with pytest.raises(subprocess.CalledProcessError) as error:
        _render("--set", "worker.strategy=BlueGreen")

    assert "worker.strategy must be RollingUpdate or Recreate" in error.value.stderr


def _cronjob(docs: list[dict]) -> dict:
    (cronjob,) = [d for d in docs if d.get("kind") == "CronJob"]
    return cronjob


def test_a_scheduler_run_ends_by_itself() -> None:
    """A run that cannot pull its image does not hold back the next ones (#480)."""
    cronjob = _cronjob(_render())

    assert cronjob["spec"]["concurrencyPolicy"] == "Forbid"
    assert cronjob["spec"]["startingDeadlineSeconds"] == 300
    job = cronjob["spec"]["jobTemplate"]["spec"]
    assert job["activeDeadlineSeconds"] == 480
    assert job["backoffLimit"] == 1
    assert job["ttlSecondsAfterFinished"] == 3600


def test_the_scheduler_deadline_can_be_set() -> None:
    cronjob = _cronjob(_render("--set", "scheduler.activeDeadlineSeconds=300"))

    assert cronjob["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"] == 300


def test_values_without_the_deadline_still_get_one() -> None:
    # The stored values of an upgrade with --reuse-values from before #480.
    cronjob = _cronjob(_render("--set", "scheduler.activeDeadlineSeconds=null"))

    assert cronjob["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"] == 480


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


V0_13_VALUES = Path(__file__).resolve().parent / "fixtures" / "helm-values-v0.13.1.yaml"

# The kind of overrides a production release carries in its stored values.
PRODUCTION_OVERRIDES = [
    "--set", "api.image.tag=1.0.0",
    "--set", "ui.image.tag=1.0.0",
    "--set", "nginx.ingress.host=moirai.example.net",
    "--set", "eventGroups.enabled=true",
    "--set", "defaultUserspace=23452b08-0000-4000-8000-000000000000",
]  # fmt: skip


def _render_reusing_v0_13_values(tmp_path: Path, *args: str) -> str:
    """Render as `helm upgrade --reuse-values` does from a 0.13.x release (#504).

    Helm then takes the chart defaults of the previous release, not the new
    chart's values.yaml, so a value added since 0.13 does not exist.
    """
    chart = tmp_path / "helm"
    shutil.copytree(CHART, chart)
    shutil.copyfile(V0_13_VALUES, chart / "values.yaml")
    return subprocess.run(
        ["helm", "template", "moirai", str(chart), *PRODUCTION_OVERRIDES, *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def test_an_upgrade_with_reused_0_13_values_renders_the_new_defaults(
    tmp_path: Path,
) -> None:
    out = _render_reusing_v0_13_values(tmp_path)
    docs = [doc for doc in yaml.safe_load_all(out) if doc]

    assert "<nil>" not in out
    assert not re.search(r"^\s*(- )?(value|replicas):\s*$", out, re.MULTILINE)
    assert _workloads_with(docs, "ALLOW_PUBLIC_READ") == {"moirai-api": "false"}
    assert _workloads_with(docs, "ALLOW_REGISTRATION") == {"moirai-api": "false"}
    assert _workloads_with(docs, "FEED_BACKOFF_MAX_HOURS") == {
        "moirai-worker": "6",
        "moirai-scheduler": "6",
    }
    assert _workloads_with(docs, "BLUESKY_HANDLE") == {}
    replicas = {
        d["metadata"]["name"]: d["spec"].get("replicas")
        for d in docs
        if d["kind"] == "Deployment"
    }
    assert replicas["moirai-mcp-server"] == 1
    assert _worker(docs)["spec"]["strategy"] == ROLLING
    job = _cronjob(docs)["spec"]["jobTemplate"]["spec"]
    assert job["activeDeadlineSeconds"] == 480


def test_an_upgrade_with_reused_0_13_values_can_set_the_new_values(
    tmp_path: Path,
) -> None:
    out = _render_reusing_v0_13_values(
        tmp_path,
        "--set", "bluesky.existingSecret=moirai-bluesky",
        "--set", "api.allowPublicRead=true",
        "--set", "scheduler.feedBackoffMaxHours=0",
    )  # fmt: skip
    docs = [doc for doc in yaml.safe_load_all(out) if doc]

    assert _workloads_with(docs, "BLUESKY_HANDLE").keys() == {
        "moirai-api",
        "moirai-mcp-server",
    }
    assert 'name: "moirai-bluesky"' in out
    assert _workloads_with(docs, "ALLOW_PUBLIC_READ") == {"moirai-api": "true"}
    # 0 turns the backoff off; it is not replaced by the default.
    assert set(_workloads_with(docs, "FEED_BACKOFF_MAX_HOURS").values()) == {"0"}


def test_an_upgrade_with_reused_0_13_values_keeps_an_explicit_value(
    tmp_path: Path,
) -> None:
    """A set false, true or 0 is not replaced by the templates' default."""
    out = _render_reusing_v0_13_values(
        tmp_path,
        "--set", "mcpServer.replicaCount=0",
        "--set", "scheduler.feedBackoffMaxHours=0",
        "--set", "api.allowRegistration=true",
        "--set", "api.allowPublicRead=true",
    )  # fmt: skip
    docs = [doc for doc in yaml.safe_load_all(out) if doc]

    replicas = {
        d["metadata"]["name"]: d["spec"].get("replicas")
        for d in docs
        if d["kind"] == "Deployment"
    }
    assert replicas["moirai-mcp-server"] == 0
    assert _workloads_with(docs, "FEED_BACKOFF_MAX_HOURS") == {
        "moirai-worker": "0",
        "moirai-scheduler": "0",
    }
    assert _workloads_with(docs, "ALLOW_REGISTRATION") == {"moirai-api": "true"}
    assert _workloads_with(docs, "ALLOW_PUBLIC_READ") == {"moirai-api": "true"}


def test_couchdb_gets_no_section_it_ignores() -> None:
    docs = _render()
    rendered = yaml.safe_dump_all(docs)

    assert "databaseConfig" not in rendered


def _bluesky_pds(docs: list[dict]) -> dict[str, dict]:
    found = {}
    for doc in docs:
        spec = _pod_spec(doc)
        for container in (spec or {}).get("containers", []):
            for env in container.get("env", []):
                if env["name"] == "BLUESKY_PDS_URL":
                    found[doc["metadata"]["name"]] = env
    return found


def test_without_a_bluesky_secret_no_pds_is_passed() -> None:
    assert (
        _bluesky_pds(_render("--set", "bluesky.pdsUrl=https://pds.example.org")) == {}
    )


def test_the_bluesky_pds_comes_from_the_value_or_the_secret() -> None:
    # A self-hosted PDS (#562): the API and the MCP server both post.
    secret = ("--set", "bluesky.existingSecret=moirai-bluesky")
    from_secret = _bluesky_pds(_render(*secret))
    from_value = _bluesky_pds(
        _render(*secret, "--set", "bluesky.pdsUrl=http://pds.atproto.svc:3000")
    )

    assert set(from_secret) == set(from_value) == {"moirai-api", "moirai-mcp-server"}
    for env in from_secret.values():
        ref = env["valueFrom"]["secretKeyRef"]
        assert (ref["name"], ref["key"], ref["optional"]) == (
            "moirai-bluesky",
            "BLUESKY_PDS_URL",
            True,
        )
    for env in from_value.values():
        assert env == {
            "name": "BLUESKY_PDS_URL",
            "value": "http://pds.atproto.svc:3000",
        }


def test_the_front_proxy_waits_for_a_long_chat_turn() -> None:
    # nginx answers 504 after 60 s unless told otherwise (#550); a chat turn
    # with tool calls answers nothing until it is done.
    config = next(
        doc["data"]["nginx.conf"]
        for doc in _render()
        if doc.get("kind") == "ConfigMap" and "nginx.conf" in doc.get("data", {})
    )
    api = config[config.index("location /api") :]

    for directive in ("proxy_read_timeout", "proxy_send_timeout", "send_timeout"):
        assert f"{directive} 300s;" in api
    assert "proxy_connect_timeout 30s;" in api
    # The limits are the API's, not the UI's.
    assert "timeout" not in config[: config.index("location /api")]


def test_the_front_proxy_keeps_the_limits_of_the_ui_image() -> None:
    # docker-compose serves the same routes through ui/nginx.conf.
    compose = (CHART.parent / "ui" / "nginx.conf").read_text()
    chart = (CHART / "templates" / "nginx-configmap.yaml").read_text()

    limits = re.findall(r"^\s*((?:proxy_\w+|send)_timeout \w+;)", compose, re.M)
    assert len(limits) == 4
    for limit in limits:
        assert limit in chart


def test_a_changed_proxy_config_replaces_the_nginx_pod() -> None:
    # nginx reads its config at start only, and the cluster may have nothing
    # that restarts a pod when a ConfigMap changes (#550).
    def checksum(*args: str) -> str:
        nginx = next(
            doc
            for doc in _render(*args)
            if doc.get("kind") == "Deployment"
            and doc["metadata"]["name"] == "moirai-nginx"
        )
        return nginx["spec"]["template"]["metadata"]["annotations"][
            "checksum/nginx-config"
        ]

    first, again = checksum(), checksum()
    assert re.fullmatch(r"[0-9a-f]{64}", first)
    # The same config gives the same checksum: an upgrade that changes
    # nothing does not replace the pod.
    assert again == first
    assert checksum("--set", "api.service.port=8089") != first
