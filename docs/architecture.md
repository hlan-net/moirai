# Moirai Architecture

## 1. Overview
Moirai is a GenAI-native press review platform designed for the Model Context Protocol (MCP) ecosystem. It operates on an **agent-centric architecture**: external AI agents (via MCP) or human administrators (via the UI) drive the ingestion and synthesis process rather than an autonomous internal scheduler.

The core abstraction is the **Hourglass**: articles are grains of sand (raw signal), and **Issues** are the patterns that emerge from observing that signal over time.

---

## 2. Core Components

### 2.1 API Service (Flask + Gunicorn)
- **Port:** `8088`
- **Role:** Stateless web server. Serves REST API endpoints for the UI and admin operations. Runs as a scalable `Deployment` in Kubernetes (multiple replicas supported).
- **Security:** JWT authentication. `@requires_auth` decorator on all protected routes.
- **Key Routes:**
  - `/api/feeds`, `/api/articles` — content management
  - `/api/issues` — issue management (CRUD + search)
  - `/api/stats` — aggregated statistics (via CouchDB MapReduce views)
  - `/api/chat` — chat interface endpoints
  - `/api/auth` — login / token management

### 2.2 Enrichment Worker (`run_worker.py`)
- **Role:** Long-running CouchDB changes-feed listener. Polls `feed_content/_changes`, parses raw feed bodies into structured articles, and stores them in the `articles` database.
- **Concurrency:** Single instance only (hardcoded `replicas: 1` in Kubernetes). Runs as a dedicated `Deployment` separate from the API.
- **Cleanup:** The one process that runs the cleanup (`tasks/cleanup_task.py`): when it starts and then once a day (#545).

### 2.3 Scheduler (`run_scheduler.py`)
- **Role:** Periodic feed fetcher. Iterates over all registered feeds, triggers a `FetchFeedTask` per feed (writes raw content to `feed_content`), then exits.
- **Operation:** Runs as a Kubernetes `CronJob` (configurable schedule, default every 10 minutes). Can be triggered manually: `docker compose run --rm api python run_scheduler.py`.

### 2.4 MCP Server (MCPServer / Starlette)
- **Port:** `8090`
- **Transport:** SSE (Server-Sent Events)
- **Role:** Exposes tools for LLM agents to interact with the system.
- **Security:** One shared space (#438): no tool takes a userspace. Any authenticated caller may use the tools; the user tools need an admin (`@admin_required`).
- **Tools:**
  - `add_feed`, `read_feed`, `list_feeds`, `delete_feed`, `update_feed_category` — feeds
  - `search_articles`, `get_recent_articles` — articles
  - `create_issue` — create a new Issue from observed signal (Clotho)
  - `update_issue` — change an Issue's kind or description, or add members (Lachesis)
  - `close_issue` — close an Issue that has passed (Atropos)
  - `list_issues` — query active or closed issues by kind
  - Which tools are stable in 1.0 and which experimental: [`external-api.md`](external-api.md#stability-in-10)

### 2.5 Frontend (Vue.js 3)
- **Role:** The reader. Three views: Stream, Login and Settings. The Dashboard, Lifespan, Chat, Agents, Sessions and Mythology views were removed in v0.12.0 (#375); their backend remains, and functions return as parts of the Stream page.
- **Stream:** The aggregated article flow by section, read from `/api/stream.rss`. Public when `ALLOW_PUBLIC_READ=true`.
- **Side column:** For a logged-in reader, one subject beside the stream: an article, an event or a trend, with a conversation about it persisted to `chat_history` (#376).
- **Settings:** User settings, feed management (the Feeds tab) and, for an admin, system settings with the model catalog.
- **Technology:** Vue 3, TypeScript, Pinia, Vite.

### 2.6 Nginx (Reverse Proxy)
- **Role:** Single entry point. Routes `/api/*` and `/mcp/*` to the API service, everything else to the UI static files.
- **Timeouts:** `/api` proxy timeouts are tuned for longer chat/tool-assisted operations.

### 2.7 Data Storage (CouchDB)
- **`feeds`** — RSS source URLs and metadata.
- **`feed_content`** — raw fetched feed bodies (intermediate store).
- **`articles`** — parsed, enriched news items.
- **`issues`** — emergent issues (unified store, replaces legacy `events` and `trends`).
- **`config`** — system configuration and worker state (e.g., `enrichment_last_seq`).
- **`chat_history`** — agent conversation history.
  - A session names its subject (`context_type`, `entity_id`), so a conversation continues when the subject is opened again.
- **`users`** — user accounts.

---

## 3. Data Model: Issues

An **Issue** is a pattern deduced from the stream of articles. It is defined by its kind and lifecycle state.

```json
{
  "_id": "uuid",
  "title": "The headline/essence of the deduction",
  "description": "text",
  "kind": "event | trend | epic",
  "status": "active | closed",
  "members": [
    { "type": "article", "id": "article link" },
    { "type": "issue", "id": "issue id" }
  ],
  "created_at": "timestamp",
  "closed_at": "timestamp | null"
}
```

Until #408 these fields had mythological names: `logos` (title), `premises` (members, an article as type `message`), `longevity` with `transient`, `temporal` and `epic` (kind), `born_at` and `passed_at`, and the status `eternal`. Start-up renames an Issue that still has them; since 1.0 nothing else reads or accepts them.

**Kind:**
- `event` — high-frequency burst; appears and fades quickly.
- `trend` — mid-frequency sustained pattern; a coherent debate or movement.
- `epic` — low-frequency foundational arc; a standing wave of history.

**Lifecycle:**
- `active` — the Issue IS; it is currently modulated by new signal.
- `closed` — the Issue WAS; it has passed and is an immutable historical record.

---

## 4. Data Flow

```
Scheduler (CronJob)
  → FetchFeedTask per feed
  → writes raw body to feed_content DB

EnrichmentWorker (Deployment, 1 replica)
  → polls feed_content/_changes
  → ArticleProcessor parses & enriches
  → writes structured articles to articles DB

LLM Agent (via MCP)
  → reads articles with list_articles
  → create_issue / update_issue / close_issue
  → writes/updates issues DB

UI / API
  → reader follows the Stream (/api/stream.rss)
  → logged in: opens an article, event or trend beside it and talks about it
```

---

## 5. Security
- **Authentication:** JWT tokens issued by `/api/auth/login`.
- **Access:** By role. An admin changes what is deployment-wide (users, the `/mcp` routes); a logged-in user reads, and owns their own conversations (by `user_id`) and agents (by owner); public read follows `ALLOW_PUBLIC_READ` and an Issue's `public`.
- **Input sanitisation:** All text inputs sanitised with `bleach.clean()`.
- **Rate limiting:** Flask-Limiter (disabled in local dev via `DISABLE_RATE_LIMIT`).
- **Rate-limit keying:** auth-aware key derivation is used to reduce false throttling when clients are behind shared proxies.

---

## 6. Deployment

### Docker Compose (local development)
```bash
docker compose up --build
```
Services: `api`, `worker`, `nginx`, `ui`, `mcp-server`, `couchdb`, `redis`.

### Kubernetes (Helm)
```bash
helm upgrade --install moirai oci://ghcr.io/hlan-net/charts/moirai -f values.yaml --namespace moirai
```
- `api` runs as a scalable `Deployment` (`api.replicaCount` in `values.yaml`).
- `worker` runs as a single-replica `Deployment`.
- `scheduler` runs as a `CronJob` (`scheduler.schedule` in `values.yaml`, default `*/10 * * * *`).
