# Moirai Admin Guide

How to install Moirai, add its users and feeds, and keep it running. The Helm chart's values are described in [`helm/README.md`](../helm/README.md); the LLM settings in [`llm-configuration.md`](./llm-configuration.md).

---

## Part 1: Deployment

Moirai runs in one of two ways:

- **Kubernetes with the Helm chart**: the way to run it for good. The scheduler runs as a CronJob, the services restart on their own, and the database is on a persistent volume.
- **docker-compose on one machine**: to try it out or to develop it. The compose file mounts the checkout into the containers and has no scheduler.

Both need CouchDB and Redis; both setups bring their own.

### Option A: Kubernetes (Helm)

Follow [`helm/README.md`](../helm/README.md): it lists what the chart installs, the values you must set (admin user, JWT secret, CouchDB and Redis passwords, storage class, host name) and the rest by area. In short:

```bash
helm install moirai oci://ghcr.io/hlan-net/charts/moirai \
  -n moirai --create-namespace -f my-values.yaml
```

Pin `api.image.tag` and `ui.image.tag` to a release; the default `main` is the latest build of the main branch. The install notes print the address of the UI.

### Option B: docker-compose

Needs Docker with Compose, and Node.js with Yarn to build the UI once (the Node major in `ui/.nvmrc`).

#### 1. Settings

```bash
git clone https://github.com/hlan-net/moirai.git
cd moirai
cp .env.example .env
```

Set at least these in `.env`:

| Variable | What |
|---|---|
| `ADMIN_USERNAME`, `ADMIN_PASSWORD` | The admin user created at start-up |
| `JWT_SECRET_KEY` | Signs the login tokens: `python3 -c "import secrets; print(secrets.token_hex(32))"` |
| `COUCHDB_PASSWORD` | The database's admin password (the user is `admin`) |
| `REDIS_PASSWORD` | Redis's password |
| `OLLAMA_BASE_URL`, `MODEL_NAME`, `DEFAULT_LLM_PROVIDER` | The LLM; optional at first |

The compose file sets `ALLOW_PUBLIC_READ=true`: the stream can be read without signing in.

#### 2. Build the UI and start

nginx serves the UI from `ui/dist` of the checkout:

```bash
(cd ui && corepack enable && yarn install && yarn build)
docker compose up -d --build
docker compose ps
```

| Service | Address |
|---|---|
| UI and API (nginx) | `http://localhost:8088` |
| MCP server | `http://localhost:8090/sse`, metrics at `http://localhost:9000/metrics` |
| CouchDB | `http://localhost:5984/_utils` (user `admin`, `COUCHDB_PASSWORD`) |
| MCP Inspector | `http://localhost:6274` |
| Redis | `localhost:6379` |

The databases and their indexes are created when the services start; there is no separate step.

#### 3. Fetch the feeds

The compose file has no scheduler. Each run of it fetches the feeds that are due and then exits:

```bash
docker compose run --rm api python run_scheduler.py
```

Run it from cron to keep the stream current, every 5 minutes:

```cron
*/5 * * * * cd /path/to/moirai && docker compose run --rm api python run_scheduler.py >> /tmp/moirai-scheduler.log 2>&1
```

A feed that brings nothing new is fetched less often, counted in scheduler runs of `ITERATION_INTERVAL` seconds, which the compose file sets to 300 for the `api` service. Another interval set in **Settings** takes its place; run cron at that interval then.

#### 4. Sign in

Open `http://localhost:8088` and sign in with the email `<ADMIN_USERNAME>@localhost.local` (for example `admin@localhost.local`) and `ADMIN_PASSWORD`.

### Running without containers

For development, the services can run from a Python environment: see the [Developer Guide](./tutorial-developer.md) and the [README](../README.md#manual-setup-local-dev). They need a CouchDB and a Redis (`docker compose up -d couchdb redis`) and the same variables as above, with `COUCHDB_URI=http://admin:<password>@localhost:5984/`. Start the API (`python main.py`), the MCP server (`python mcp_server.py`), the worker (`python run_worker.py`), and the scheduler (`python run_scheduler.py`) when feeds should be fetched.

---

## Part 2: Users and Feeds

### Users

There are two roles. An **admin** changes what belongs to the deployment: the users, the feeds' settings shared by all, the scheduler and the `/mcp` routes. A **user** reads everything and keeps their own conversations and agents.

- **The admin** of `ADMIN_USERNAME` and `ADMIN_PASSWORD` is created at start-up (`<ADMIN_USERNAME>@localhost.local`; an `ADMIN_USERNAME` that is already an address, such as `me@example.org`, is the email as it is).
- **Registration is closed unless the deployment opens it.** With `ALLOW_REGISTRATION=true` (Helm `api.allowRegistration`) anyone who reaches the sign-in page can create an account with **Register** (`POST /api/auth/register`), with the role `user`, and a first sign-in with GitHub creates one too. Without it the route answers 403, the page does not offer **Register**, and GitHub sign-in admits only users that already exist. The compose file turns it on; the chart leaves it off. A user reads everything and can use the deployment's models, so open it only where everybody who can reach the instance may have an account.
- **An admin manages users** with the MCP tools `list_users`, `add_user`, `update_user_role` and `delete_user` (experimental in 1.0; see [external-api.md](./external-api.md)). An MCP client signs in with the admin's username and password (HTTP Basic) or a bearer token from `/api/auth/login`.

Besides the password, users can sign in with GitHub once the deployment has a GitHub OAuth app. Create one at GitHub with the callback URL `https://<your host>/login`, and give its client id and secret in **Settings → System Settings → Authentication Provider Configuration**, or as the environment variables `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET`, which take precedence. The sign-in page shows the GitHub button only then.

### Feeds

#### In the UI
1. Sign in as the admin and open **Settings → Feeds**.
2. Add a feed by its address, or **Bulk Import Feeds**: paste addresses one per line, or import an OPML file.
3. In the list, rename a feed, set its section (General, Sports, Culture, Business), refresh it now or delete it.

Each feed shows when its last article was published and when it was last fetched. A feed without an article for 30 days is marked silent, and a feed whose last fetch failed or brought no feed is marked with the problem.

#### With the API
```bash
TOKEN=$(curl -s -X POST http://localhost:8088/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email": "admin@localhost.local", "password": "<ADMIN_PASSWORD>"}' | jq -r .access_token)

curl -X POST http://localhost:8088/api/feeds \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com/feed.xml", "title": "Example", "category": "sports"}'
```

`title` and `category` are optional. The title comes from the feed. Without a category the feed is `general`, and each article's section is decided from its link and its text ([stream-sections.md](./stream-sections.md)).

#### How often feeds are fetched

Each scheduler run fetches the feeds that are due:

- A feed that brings nothing new waits longer after each empty fetch (one run, then two, four, ...) up to `FEED_BACKOFF_MAX_HOURS` (6 by default); a feed silent for 30 days is checked weekly. A new article, an edit of the feed or **Refresh** puts it back on every run.
- A feed whose fetch fails waits the same way, and a server's `Retry-After` is honoured (up to a day).
- A server's `Cache-Control: max-age` and a feed's `<ttl>` hold the next fetch back, up to 6 hours.

`FEED_BACKOFF_MAX_HOURS=0` fetches every feed on every run.

---

## Part 3: Agents

An agent is an LLM task that runs on a schedule or on new articles and works on Issues through the MCP tools. Moirai installs no agents: a user creates their own, and the agent is theirs.

The UI has no agent page (it was removed in 0.12.0); agents are managed with the REST API, signed in:

| Route | What |
|---|---|
| `GET /api/agents`, `POST /api/agents` | List, create |
| `GET`, `PUT`, `DELETE /api/agents/<agent_id>` | Read, change, delete |

```json
{
  "name": "Staleness check of one Issue",
  "trigger_type": "scheduled",
  "schedule_interval": "1d",
  "target_db": "issues",
  "logic_module": "tasks.agent_logic.check_event_staleness",
  "linked_entity_id": "<the id of the Issue>",
  "parameters": {"staleness_threshold_days": 14},
  "status": "active"
}
```

- `create_event_from_articles` (`on_new_article`) asks the LLM whether the new articles make an Event, and creates it.
- `add_articles_to_event` and `check_event_staleness` work on the one Issue in `linked_entity_id` and do nothing without it: the first asks the LLM which new articles belong to it, the second marks it stale after `parameters.staleness_threshold_days` (30 by default) without a new article, with no LLM call.

- `trigger_type`: `scheduled` (needs `schedule_interval`, such as `30m`, `2h`, `1d`) or `on_new_article`.
- `logic_module`: one of `tasks.agent_logic.create_event_from_articles`, `tasks.agent_logic.add_articles_to_event`, `tasks.agent_logic.check_event_staleness`.
- `status`: `active` or `paused`. An agent that fails is set to `error`; set it back to `active` after fixing the cause.
- `llm_model_config.catalog_entry`: a model catalog entry; without it the agent uses the catalog's purpose for its logic, else the deployment's default model.

The MCP server runs the agents (one replica at a time, under a Redis lock). Its log tells what each run did: `kubectl -n moirai logs deploy/moirai-mcp-server` or `docker compose logs mcp-server`.

---

## Part 4: Monitoring and Maintenance

### Health

| | Kubernetes | docker-compose |
|---|---|---|
| Services | `kubectl -n moirai get pods` | `docker compose ps` |
| Logs | `kubectl -n moirai logs deploy/moirai-api` (`-worker`, `-mcp-server`) | `docker compose logs -f api` (`worker`, `mcp-server`) |
| Last scheduler runs | `kubectl -n moirai get jobs` | the output of `run_scheduler.py` |

**Settings** shows the scheduler's interval and **View Scheduler Logs**. **About Moirai** in Settings shows the version and build: `Moirai v<version> (<build>)`.

The MCP server serves Prometheus metrics at port 9000, `/metrics`: the Python process's own (memory, CPU, garbage collection). The Helm chart scrapes them with a ServiceMonitor. Moirai's own metrics (articles ingested, agent runs) are planned: see [metrics-and-alerting.md](./metrics-and-alerting.md).

### Common problems

**No articles appear.**
- docker-compose: has the scheduler run? See Part 1.
- Kubernetes: `kubectl -n moirai get jobs` shows the last scheduler runs; `kubectl -n moirai logs job/<job>` what they fetched.
- **Settings → Feeds** shows each feed's last fetch and its problem. A feed with nothing new for a while is fetched less often: **Refresh** fetches it now.
- The worker stores the articles: `logs deploy/moirai-worker` (or `docker compose logs worker`).

**Articles are not annotated.** The LLM cannot be reached or its model is missing: the worker's log names the error. Check the provider and model in **Settings** and [llm-configuration.md](./llm-configuration.md).

**The worker is killed for memory (OOMKilled).** Raise `worker.resources` (about 60 feeds needed 1 Gi; `values-release.yaml`), or `eventGroups.workerResources` when event groups are on.

**Agents do not run.** Check the MCP server's log for `AgentOrchestrator`, and that Redis answers: `kubectl -n moirai exec deploy/moirai-redis -- redis-cli -a <password> ping` (or `docker compose exec redis redis-cli -a <password> ping`) returns `PONG`.

### Article retention

Articles older than `ARTICLE_EXPIRATION_DAYS` (30 by default; Helm `api.articleExpirationDays`) are not ingested and are deleted at start-up and by the scheduler, unless an Issue that is kept refers to them.

**The History.** The `history` database is a timeline that only grows: one small document for each thing that happens to an Issue (made, articles joined, merged, archived, deleted, and so on; `api/history.py`). Nothing deletes from it, the cleanup included, so it is the one database whose size has no bound (the cleanup itself runs in the worker, once a day and when the worker starts): by the numbers of the event grouping, at most some hundreds of entries a day; an Event enters only when it is reported in two languages or by three publishers (`MIN_LANGUAGES`, `MIN_PUBLISHERS` in `api/history.py`). It is read with `GET /api/history`, and belongs in the backup with the rest of CouchDB. If a write to it fails the application logs a warning (`History: ...`) and carries on, so a gap in it shows only in the log.

An Event that the event grouping made does not keep its articles, but it outlives them: it stays for `EVENT_ARCHIVE_DAYS` (365 by default; Helm `api.eventArchiveDays`) after its last article, marked with `event.archived_at`, and names each article by title and link under `event.articles`. That is what lets an event be traced after its articles are gone. A value no larger than `ARTICLE_EXPIRATION_DAYS` (0 included) deletes the Event with its articles, as before 1.0. An Event that a person changed, or that a Trend holds, is kept with its articles as any other Issue.

### Compaction

CouchDB keeps old revisions until a database is compacted. With many updates (articles, feeds) compact now and then:

```bash
for db in articles feeds feed_content issues config chat_history users agent_configs; do
  curl -s -X POST -H "Content-Type: application/json" \
    -u admin:<COUCHDB_PASSWORD> http://localhost:5984/$db/_compact
done
```

On Kubernetes, run it through a port-forward: `kubectl -n moirai port-forward svc/moirai-couchdb 5984:5984`.

### Backup and restore

Everything Moirai keeps is in CouchDB; Redis holds only what can be rebuilt.

- **Kubernetes**: back up the CouchDB volume (`<release>-couchdb` StatefulSet) with your cluster's volume snapshots or backup tool.
- **docker-compose**: stop CouchDB and copy its volume:

    ```bash
    docker compose stop couchdb
    docker run --rm -v moirai_couchdb_data:/data -v "$PWD":/backup alpine \
      tar czf /backup/couchdb-$(date +%Y%m%d).tgz -C /data .
    docker compose start couchdb
    ```

    To restore, stop CouchDB, empty the volume and extract the archive into it the same way (`tar xzf`). The volume name is `<project>_couchdb_data`; `docker volume ls` shows it.

---

## Part 5: Security

### Passwords and secrets
Set `ADMIN_PASSWORD`, `COUCHDB_PASSWORD`, `REDIS_PASSWORD` and `JWT_SECRET_KEY` to long random values (Helm: `moirai.*`, `couchdb.*`, `redis.password`). Without `JWT_SECRET_KEY` each API process makes up its own key: a sign-in then works on one replica only and ends at every restart.

To end every session, for example after a leak, change `JWT_SECRET_KEY` and restart the API and the MCP server; everyone signs in again.

### HTTPS
On Kubernetes, give the ingress a certificate (`nginx.ingress.tls`, for example with cert-manager). The compose stack serves plain HTTP on port 8088; put it behind a reverse proxy with TLS if it is reachable from elsewhere.

### Public reading
`ALLOW_PUBLIC_READ=true` (Helm `api.allowPublicRead`) serves the Stream page, its RSS feed and the Issues marked public without signing in. The compose file turns it on; the chart leaves it off.

### Registration
The sign-in page lets anyone create a user account. A user can read everything and use the conversations, which call the LLM. If the instance is reachable from the internet and that is not wanted, keep it behind a VPN or an authenticating proxy.

### CSRF protection
On by default. `DISABLE_CSRF=true` turns it off, for tests only.

### Rate limiting
On by default. `DISABLE_RATE_LIMIT=true` turns it off, for tests only.

A route without a limit of its own allows 60 requests a minute; sign-in and
chat allow 10 a minute and 50 an hour. A signed-in user is counted by their
token, anyone else by their address: the first address in `X-Forwarded-For`,
else `X-Real-IP`, else the connection's. Behind a load balancer or ingress
that does not pass the client's address on (k3s ServiceLB masquerades it, for
example), every anonymous reader has the same address and they share one
count. Pass the address on (`externalTrafficPolicy: Local`, or the proxy
protocol of the ingress) if the Stream page is public.

---

## Part 6: Updating

Read the upgrade notes of the new release in [`CHANGELOG.md`](../CHANGELOG.md) first. Start-up brings the stored data up to date (for example renamed fields); there is no separate migration step.

**Kubernetes:**
```bash
helm upgrade moirai oci://ghcr.io/hlan-net/charts/moirai -n moirai -f my-values.yaml \
  --set api.image.tag=X.Y.Z --set ui.image.tag=X.Y.Z
```

**docker-compose:**
```bash
git pull
(cd ui && yarn install && yarn build)
docker compose up -d --build
```

---

## Quick reference

| Task | Kubernetes | docker-compose |
|---|---|---|
| Open the UI | the ingress host | `http://localhost:8088` |
| Sign in as admin | `<ADMIN_USERNAME>@localhost.local` | same |
| Fetch feeds now | `kubectl -n moirai create job --from=cronjob/moirai-scheduler fetch-now` | `docker compose run --rm api python run_scheduler.py` |
| Logs | `kubectl -n moirai logs deploy/moirai-api` | `docker compose logs -f api` |
| Database UI | port-forward `svc/moirai-couchdb 5984`, then `http://localhost:5984/_utils` | `http://localhost:5984/_utils` |
| Add a feed | **Settings → Feeds** | same |
| Version | **About Moirai** in Settings | same |
