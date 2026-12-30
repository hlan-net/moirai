# Moirai Helm chart

Installs Moirai on Kubernetes: the way the production instance runs. To try Moirai on one machine, use docker-compose instead ([`docs/tutorial-admin.md`](../docs/tutorial-admin.md)).

## What it installs

| Workload | Kind | Notes |
|---|---|---|
| `<release>-api` | Deployment (2 replicas) | Flask REST API, port 8088 |
| `<release>-ui` | Deployment | The built Vue UI |
| `<release>-nginx` | Deployment and Ingress | Serves the UI and forwards `/api` to the API: the one address users open |
| `<release>-worker` | Deployment (1 replica) | Turns fetched feeds into articles, annotates them, groups events. Keep it at one |
| `<release>-scheduler` | CronJob | Fetches the feeds that are due, every 10 minutes by default |
| `<release>-mcp-server` | Deployment | MCP server for agents (SSE, port 8090) and its metrics (port 9000) |
| `<release>-redis` | Deployment | Cache, rate limits and locks |
| `<release>-couchdb` | StatefulSet (subchart) | The database ([apache/couchdb-helm](https://github.com/apache/couchdb-helm) 4.5.6) |
| `<release>-mcp-inspector` | Deployment | Optional, off by default |

Moirai creates its CouchDB databases and indexes itself at start-up.

## Prerequisites

- Kubernetes 1.24 or later and Helm 3 or 4.
- A StorageClass for the CouchDB volume (and for the embedding model, when event groups are on).
- An ingress controller, or set `nginx.ingress.enabled=false` and expose `<release>-nginx` another way.
- The Prometheus Operator, for the ServiceMonitor that is on by default. Without its CRDs the install fails: set `prometheus.serviceMonitor.enabled=false`.
- An LLM: Ollama, OpenAI, Gemini or an AISA proxy ([`docs/llm-configuration.md`](../docs/llm-configuration.md)). Without one, feeds and the stream work but articles are not annotated.

## Install

Put the settings in a values file of your own and keep it out of version control, since it holds passwords:

```yaml
# my-values.yaml
api:
  image: { tag: "1.0.0" }
ui:
  image: { tag: "1.0.0" }
moirai:
  adminUsername: admin
  adminPassword: "<a long password>"
  jwtSecretKey: "<python -c 'import secrets; print(secrets.token_hex(32))'>"
couchdb:
  adminUsername: admin
  adminPassword: "<another password>"
  cookieAuthSecret: "<a random string>"
  persistentVolume:
    storageClass: "<your storage class>"
redis:
  password: "<a third password>"
nginx:
  ingress:
    host: moirai.example.org
llm:
  provider: ollama
  model: "llama3.2:3b"
ollama:
  endpoint: "http://ollama.ollama.svc:11434/v1"
```

From the chart registry:

```bash
helm install moirai oci://ghcr.io/hlan-net/charts/moirai \
  -n moirai --create-namespace -f my-values.yaml
```

or from a checkout of this repository (the CouchDB subchart is in `helm/charts/`): `helm install moirai ./helm -n moirai --create-namespace -f my-values.yaml`.

The install notes print the address. Log in as `moirai.adminUsername` and add feeds in **Settings → Feeds**; the scheduler fetches them on its next run.

### Required values

| Value | Why |
|---|---|
| `moirai.adminUsername`, `moirai.adminPassword` | The first admin user, created at start-up |
| `moirai.jwtSecretKey` | Signs the login tokens. Without it each API pod makes up its own key, so a login works on one replica only and ends at every restart |
| `couchdb.adminUsername`, `couchdb.adminPassword`, `couchdb.cookieAuthSecret` | The database's admin account, which Moirai uses |
| `couchdb.persistentVolume.storageClass` | The default `your-storage-class` exists in no cluster |
| `redis.password` | Redis requires a password |
| `nginx.ingress.host` | The host name users open |

`api.image.tag` and `ui.image.tag` default to `main`, the latest build of the main branch. Pin both to a release.

## Values by area

Each value is commented in [`values.yaml`](values.yaml); this is the map.

### Images and replicas
`api.image`, `ui.image`, `nginx.image`, `redis.image`, `couchdb.image.tag` (3.5.3, the version CI tests), and `api.replicaCount`, `ui.replicaCount`, `nginx.replicaCount`, `mcpServer.replicaCount`. Keep the MCP server at one replica: an SSE session must reach the pod that holds it, and the Service has no session affinity. The worker always runs one replica. `worker.strategy` (`RollingUpdate`) starts a new worker pod before the old one stops, so the old worker keeps running when the new image cannot be pulled. `Recreate` stops the old pod first: use it when the event groups' model volume cannot be mounted by two pods at once, such as a ReadWriteOnce volume on block storage that only one node can attach. An NFS volume, a ReadWriteMany volume or a `local-path` volume (which keeps the new pod on its node) works with `RollingUpdate`.

### Access
- `nginx.ingress`: `enabled`, `host`, `annotations` (an ingress class, cert-manager), `tls` (a list of `hosts` and `secretName`).
- `api.allowPublicRead`: `true` serves the Stream page, its RSS feed and public Issues without a login. Off by default.
- `api.allowRegistration`: `true` lets anybody who reaches the sign-in page create an account, and GitHub sign-in create one at the first sign-in. Off by default: an admin adds users with the MCP tool `add_user`.
- `nginx.service.type`: `ClusterIP`, or `LoadBalancer`/`NodePort` to expose nginx without an ingress.

### Articles and feeds
- `api.articleExpirationDays` (30): articles older than this are not ingested and are deleted, unless an Issue that is kept refers to them.
- `api.eventArchiveDays` (365): an Event that the event grouping made is kept this many days after its last article, without the articles themselves; a value no larger than `api.articleExpirationDays` deletes it with them.
- `scheduler.schedule` (`*/10 * * * *`), `scheduler.maxWorkers` (4 fetches at a time).
- `scheduler.feedBackoffMaxHours` (6): a feed that brings nothing new, or keeps failing, is fetched less often, up to this many hours apart; a feed silent for 30 days is checked weekly. 0 fetches every feed on every run. A server's `Retry-After` is honoured either way, and `Cache-Control: max-age` and an RSS `<ttl>` hold a feed back for up to 6 hours.
- `scheduler.activeDeadlineSeconds` (480): a run that has not finished by then is stopped, so a run that cannot pull its image or hangs does not hold back the next ones. Keep it shorter than the interval of `schedule`.

### LLM
- `llm.provider` (`ollama`, `openai`, `gemini` or `aisa`) and `llm.model`: the default for every job.
- `ollama.endpoint`, `openai.apiKey`, `gemini.apiKey`: the providers.
- `llm.annotation`: a separate Ollama endpoint for annotating articles in some languages (for example a small model on an NPU), with fallback to the default.
- `llm.catalog` and `llm.purposes`: named endpoints and which of them each job uses (`annotation`, `event_synthesis`, `chat`, `social_export`), in fallback order. Rendered into a ConfigMap; API keys stay in Secrets.
- `aisa`: the in-cluster AISA proxy, below.

The model catalog can also be edited in the UI (**Settings**). See [`docs/llm-configuration.md`](../docs/llm-configuration.md).

### Event groups
`eventGroups.enabled` (off) groups the articles different publishers write about one event and keeps such a group as an Issue. It needs `redis.enabled`. The worker downloads an embedding model of about 500 MB at first use into `eventGroups.modelDir`, on a PersistentVolumeClaim (`eventGroups.persistence`, 2 Gi) so that it is not downloaded again when the pod is replaced, and runs with `eventGroups.workerResources` (1–2 Gi of memory) instead of `worker.resources`. `eventGroups.threads` (2) sets the model's CPU threads. With a ReadWriteOnce volume that only one node can attach, set `worker.strategy: Recreate` (see Images and replicas). `eventGroups.trends` (off) also links the Events into Trends (#393); it does nothing unless `eventGroups.enabled` is true.

### Sharing to Bluesky
`bluesky.existingSecret` names a Secret with the keys `BLUESKY_HANDLE` and `BLUESKY_APP_PASSWORD`, the deployment's own account. Empty leaves sharing off. An account on a self-hosted PDS is found from its handle; when it has to be reached by another address (a Service in the cluster, say), name it in `bluesky.pdsUrl` or in the Secret's optional key `BLUESKY_PDS_URL` (#562).

```bash
kubectl -n moirai create secret generic moirai-bluesky \
  --from-literal=BLUESKY_HANDLE=moirai.example.org \
  --from-literal=BLUESKY_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx
```

### Storage
- `couchdb.persistentVolume`: `enabled` (true), `size` (10 Gi), `storageClass`.
- Redis keeps no volume: what it holds is rebuilt (`redis.maxmemory`, 64 MB, with `allkeys-lru`).

### Resources and probes
`api.resources`, `worker.resources`, `scheduler.resources`, `redis.resources`; `api.readinessProbe`, `api.livenessProbe`, `mcpServer.readinessProbe`, `mcpServer.livenessProbe`. [`values-release.yaml`](values-release.yaml) raises the worker and the scheduler to 1 Gi, which about 60 feeds needed.

### Monitoring
`prometheus.serviceMonitor` (on): scrapes the MCP server's metrics on port 9000. `labels.release` must match your Prometheus's `serviceMonitorSelector`.

### Other
- `mcpServer.enabled` (true), `mcpServer.command`; `mcpInspector.enabled` (false) adds the MCP Inspector for debugging tools.
- `api.command` (empty: the image's gunicorn), `api.enableProdStartup`.
- `serviceAccount`: `create`, `name`, `annotations`.

### AISA (in-cluster inference proxy)

Optional and additive: direct OpenAI/Gemini/Ollama settings keep working. Declare Moirai
as an AISA consumer (target secret `moirai-aisa-key` in this namespace), then:

```yaml
aisa:
  enabled: true
  secretName: moirai-aisa-key
llm:
  provider: aisa          # optional process-wide default (DEFAULT_LLM_PROVIDER)
  model: "qwen3:8b"       # MODEL_NAME; must exist behind the proxy
```

The Secret is mounted at `aisa.keyMountPath` (default `/var/run/secrets/aisa`) and the
key is read from the file via `AISA_API_KEY_FILE` (`aisa.keyFile: true`, the default).
kubelet refreshes the file in place, so AISA key rotations need no restart and no
Reloader. `OPENAI_BASE_URL` / `OPENAI_MODEL` are mapped to the env vars `AISA_BASE_URL` /
`AISA_MODEL`; everything is `optional: true`, so restart the deployments once after
AISA first creates the Secret (env is read at container start).

- `aisa.reloader: true` adds a `secret.reloader.stakater.com/reload` annotation. It
  **requires [Stakater Reloader](https://github.com/stakater/Reloader) in the cluster**;
  the chart neither installs nor checks for it, and without it the annotation does
  nothing. With `keyFile` it is only needed for base URL / model changes.
- `aisa.keyFile: false` falls back to the `AISA_API_KEY` env var, which keeps the old key
  until the pods restart: use it only together with Reloader.

## Upgrade

```bash
helm upgrade moirai oci://ghcr.io/hlan-net/charts/moirai -n moirai -f my-values.yaml \
  --set api.image.tag=X.Y.Z --set ui.image.tag=X.Y.Z \
  --rollback-on-failure --timeout 10m
```

`--rollback-on-failure` is the flag of Helm 4; with Helm 3, write `--atomic` in its place. Either waits for the workloads and returns to the previous revision if they are not ready within `--timeout`. Before the upgrade, check that the images of the tag can be pulled: [`docs/releasing.md`](../docs/releasing.md) describes the check.

Read the upgrade notes of the release in [`CHANGELOG.md`](../CHANGELOG.md) first.

With `--reuse-values` Helm renders the new templates with the values of the previous release: the `values.yaml` of the chart that was installed, plus every `--set` and `-f` given then. The new chart's `values.yaml` is not read. So:

- What was set before is kept, including the image tags: pass the new ones with `--set`.
- A default that changed in `values.yaml` is not picked up; the old default stays. Pass the new one with `--set` if it is wanted.
- A value added to the chart since the installed release does not exist in the stored values. The templates give each such value its default themselves (#504); pass it with `--set` only to choose something else (for example `bluesky.existingSecret` when upgrading from 0.13). `tests/test_helm_chart.py` renders the templates with the values of v0.13.1 to check this.
- A value the chart's own templates no longer read is ignored. Anything under `couchdb:` is passed to the CouchDB subchart as it is, though: `couchdb.couchdbConfig.databaseConfig`, removed in 1.0 (#450), stays in the values of a 0.13 release and is still written to CouchDB's `local.ini` as a `[databaseConfig]` section. That is harmless, as CouchDB ignores the section (0.13 has it already); `--reset-then-reuse-values` leaves it out.

`--reset-then-reuse-values` (Helm 3.14 and later) keeps what was set before but reads the new chart's `values.yaml`, so new and changed defaults are picked up as well.

Start-up brings the stored data up to date (for example renamed Issue fields); no separate migration step exists.

## Several instances

Install each instance as its own release in its own namespace, for example a release instance with `values-release.yaml`:

```bash
helm install moirai-release ./helm -f values-release.yaml -f my-values.yaml \
  -n moirai-release --create-namespace
```

Each instance has its own CouchDB and Redis: the chart installs both with the release, and the services always reach the release's own (`<release>-couchdb`). Nothing in the data keeps two instances apart, so they cannot share a database.

## Uninstall

```bash
helm uninstall moirai -n moirai
```

The CouchDB volume claim stays; delete it with `kubectl -n moirai delete pvc -l app=couchdb,release=moirai` when the data is no longer wanted.
