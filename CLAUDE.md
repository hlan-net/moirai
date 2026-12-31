# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Moirai is a GenAI-native press review platform built on the Model Context Protocol (MCP). The platform is named after the three Fates of Greek mythology — Clotho (who spins the thread of life), Lachesis (who measures it), and Atropos (who cuts it) — each corresponding to a layer of the platform:

- **Clotho** → feeds and ingestion (the source of the thread)
- **Lachesis** → issues (the act of measurement and meaning-making)
- **Atropos** → agent execution (the decisive action upon the thread)

**Issues are the central unit of meaning.** An issue defines its own evaluation cadence: when it should be re-evaluated, what articles are relevant, and how long it remains active. Articles flow into issues; agents act on issues. Rather than routing every article to every agent, each issue owns its own logic and schedule — making the system issue-centric rather than article-centric.

AI agents use MCP tools to aggregate RSS feeds, synthesize articles into Issues (Events/Trends), and maintain them, in one shared space (the userspace was removed in #438; users and roles stay). The Vue.js UI is the Stream page (the aggregated article flow, by section), Login and Settings (#375). The earlier views (Dashboard, Lifespan, Chat, Agents, Sessions, Mythology) were removed from the frontend; their backend (issues, chat, agents, MCP tools) remains, and functions return as parts of the Stream page.

## Architecture

Three main services:

- **Flask REST API** (`main.py`, `api/`) — port 8088, serves UI and admin CRUD. Uses gunicorn in production, with worker/scheduler started separately via `run_worker.py`.
- **MCP Server** (`mcp_server.py` → `mcp_service/`) — Starlette/MCPServer SSE server on port 8090. Tool modules live in `mcp_service/tools/` (feeds, issues, search, staleness, users, agent_configs, annotations). Includes Redis cache, **AgentOrchestrator** (distributed leader lock + changes feed for agent dispatch) and a dedicated Prometheus metrics server on port 9000. The **AnnotationWorker** (longpoll articles/_changes), the enrichment worker and the event-group worker run in the worker (`run_worker.py`); the scheduler is `run_scheduler.py`, one run per call (a CronJob in Helm, by hand or cron with docker-compose).
- **Vue.js 3 UI** (`ui/`) — Vite + TypeScript + Pinia. Three views: Stream (`StreamPage.vue`, public when `ALLOW_PUBLIC_READ=true`; for a logged-in user a side column, `StreamSidePanel.vue` with `SubjectChat.vue`, opens on an article or an issue, one column for each open subject, side by side, named by the repeated `open` query parameter and closed only by the reader (a Trend there lists its Events as a timeline, built in `ui/src/utils/trendTimeline.ts` from `?expand=issues`, #393), and a search field replaces the list with the results of `/api/articles/search?format=rss`), Login, and Settings, which also holds feed management (`FeedManager.vue`). Paths of removed views redirect to the stream.

**Data storage:** CouchDB (databases: `feeds`, `articles`, `issues`/events/trends, and `history`, the History: a timeline that only grows, one entry for each thing that happens to an Issue, never cleaned and read by nothing that decides anything; write it only through `api/history.py`, after the write to the Issue succeeded, with `record_issue_write(before, after)` or `record_issue_deleted()`, #532). Redis for caching (TTL 3600s, invalidated on ingestion/deletion).

**Data model:** Feeds → Articles → Issues (`kind`: event, trend or epic). An article's document id is the id its feed gives the entry (`guid`: RSS `<guid>`, Atom `<id>`) within its site (the host of its link), so an edited headline or a second feed of the publisher does not make a second article; an entry without one, and an article of an earlier release, is named by title, link and feed (`article_id()` and `legacy_article_id()` in `tasks/article_processor.py`). An Issue has a `title`, a `description` and `members` (`{type: "article", id: <link>}` or `{type: "issue", id: <issue id>}`), a `status` (`active` or `closed`), `created_at` and `closed_at`, and a `history` that only grows (`{at, what, ...}`: made, merged, archived, a changed title, kind, status or `public`, an Issue that joins or leaves the members; write a change through `recorded_change()` of `api/issue_fields.py`, #532). The field names are in `api/issue_fields.py`; the previous release wrote mythological names (`logos`, `premises` of type `message`, `longevity`, `born_at`, `passed_at`, status `eternal`), and start-up renames them (`rename_issue_fields()` in `tasks/init.py`, #408). The Issue tools (`create_issue`, `update_issue`, `close_issue`, `list_issues`, `search_issues`) take a `kind`; the Event and Trend alias tools and the old names `forge_issue`, `measure_issue` and `seal_issue` were removed in #425. Which REST routes and MCP tools are stable in 1.0 and which experimental is in `docs/external-api.md`; an experimental MCP tool is registered with `experimental_tool()` from `mcp_service/core.py`, which puts that first in its description. Nothing is stored or filtered by userspace (#438); documents written by earlier releases may still carry a `userspace` field, which is ignored. Issues carry a `public` boolean; `GET /api/mythology` serves public issues without authentication (its page was removed from the UI in #375).

## Build & Run Commands

### Full stack (Docker)
```bash
docker compose up --build
```

### Local Docker build metadata (non-GitHub builds)
Set `BUILD_NUMBER` with a timestamp when building locally so the About page shows when the build was created.

```bash
BUILD_TIMESTAMP=$(date '+%Y-%m-%d %H:%M:%S')

docker build -f api/Dockerfile \
  --build-arg BUILD_NUMBER="$BUILD_TIMESTAMP" \
  -t rgsty.hlan.net/moirai:main .

docker build -f ui/Dockerfile ui \
  --build-arg BUILD_NUMBER="$BUILD_TIMESTAMP" \
  -t rgsty.hlan.net/moirai-ui:main .
```

This way you can always tell which local build you're testing by checking the timestamp in the About page.

### Backend (local dev)
```bash
mamba env create -f environment.yml   # or: pip install -r requirements-dev.txt
mamba activate moirai
python main.py                        # API on :8088
python mcp_server.py                  # MCP on :8090
```

### Frontend
```bash
cd ui
yarn install
yarn dev          # Dev server
yarn build        # Type-check (vue-tsc) + production build
```

### Testing

**Python (pytest):**
```bash
pytest                                          # Unit tests only (integration skipped by default)
pytest tests/test_mcp_crud.py                   # Specific file
pytest tests/test_mcp_crud.py::test_add_feed    # Specific test
pytest -m integration                           # Integration tests only
```
`pytest.ini` sets `pythonpath = .` and `addopts = -v -m "not integration and not security"`; the `security` tests need a running stack.

**Frontend (Playwright):**
```bash
cd ui
npx playwright install          # First time only
npx playwright test             # All tests
npx playwright test tests/admin.spec.ts   # Specific test
```

### Linting & Formatting
One git hook, `.husky/pre-commit`, installed by `yarn install` in `ui/`: `prettier` via `lint-staged` on staged UI files, and `pre-commit run` (`black`, `ruff`, `trailing-whitespace`, `end-of-file-fixer`) when Python or YAML files are staged. The Python half needs the `moirai` environment active. Do not run `pre-commit install`; husky owns `core.hooksPath`. CI enforces `ruff`, `black --check` and `prettier --check`; the hygiene hooks run only locally.
```bash
ruff check . --fix              # Python lint
black .                         # Python format
cd ui && npx prettier --write . # Frontend format
```

### CI
GitHub Actions (`ci.yml`): `test` (conda env + ruff + pytest + Docker build), `ui-test` (yarn + Playwright and the security API tests against the docker-compose stack) and, on a push to `main` after both pass, `dev-images` (build and push the `:main` images). The tests run in CI only: the release workflow checks that CI passed for the tagged commit instead of running them again.

## Key Conventions

### Security & Auth
- API routes MUST use `@requires_auth` decorator (`api/auth.py`). Public read mode available via `ALLOW_PUBLIC_READ=true`.
- **Registration is closed by default** (#452): `POST /api/auth/register` and the first GitHub sign-in of an unknown user answer 403 unless `ALLOW_REGISTRATION=true` (`registration_allowed()` in `api/auth.py`; Helm `api.allowRegistration`, on in `docker-compose.yml`). The unit tests open it in `tests/conftest.py`; an admin adds users with the MCP tool `add_user`.
- **Access is by role** (#438): an admin changes what belongs to the deployment (users, the `/mcp` routes); a logged-in user reads everything and holds their own conversations (`user_id`) and agents (`owner_user_id`); an anonymous reader reads what `ALLOW_PUBLIC_READ` and an Issue's `public` allow.
- MCP tools take no `userspace` (the SDK drops an argument a tool does not take, so an older client that sends one is not refused). The caller comes from `AuthMiddleware` through `mcp_service/caller.py`; in-process calls by agents have none and are not restricted. A tool that acts on the whole deployment takes `@admin_required`.
- All text inputs sanitized with `bleach.clean()`. Request validation via Pydantic models in `api/validation.py`.
- CSRF enabled by default (Flask-WTF); disabled in test mode or via `DISABLE_CSRF=true`.

### CouchDB Patterns

**Conflict-safe updates:**
Always fetch latest `_rev` before updates to avoid 409 conflicts. Use `update_couchdb_doc_safe()` for automatic retry:
```python
existing = get_doc(db_name, doc_id)
if existing:
    doc["_rev"] = existing["_rev"]

# OR: use conflict-safe helper with automatic _rev retry
update_couchdb_doc_safe(db_name, doc_id, {"field": "value"})
```

**Changes feed (event-driven):**
For listening to document changes (e.g., new articles), use longpoll pattern with sequence tracking in config DB (see `AnnotationWorker` and `AgentOrchestrator._run_changes_feed()`):
```python
def _process_changes(self) -> None:
    changes_url = f"{get_couchdb_uri()}{db_name}/_changes"
    params = {"feed": "longpoll", "since": self.last_seq, "include_docs": "true", "timeout": 30000}
    response = requests.get(changes_url, params=params, timeout=35)
    # Extract docs and persist last_seq for restart safety
```

### Python Style
- Formatting: `black` (defaults). Linting: `ruff`.
- Type hints required on function signatures.
- Imports: stdlib → third-party → local, absolute preferred.
- Logging: `structlog` or standard `logging`.

### Frontend Style
- Vue 3 Composition API (`<script setup lang="ts">`), strict TypeScript.
- Prettier config: no semicolons, single quotes, 2-space indent, 100 print width.
- CSS variables for theming (dark mode default) — see `ui/STYLE_GUIDE.md`.
- Always use `<style scoped>`.
- State: Pinia stores in `ui/src/stores/`.

### Adding an MCP Tool
Define in `mcp_service/tools/` with `@mcp.tool()` (or `experimental_tool()` outside the stable 1.0 interface). No `userspace` parameter. MCPServer auto-discovers decorated functions — no registration needed.

### Adding an API Endpoint
1. Pydantic model in `api/validation.py` with `bleach.clean()` sanitization.
2. Route in `api/routes.py` with `@requires_auth` and `@limiter.limit()`.

### Agent Orchestrator & Distributed Execution
The `AgentOrchestrator` runs in the MCP server as a daemon thread:
- **Leadership:** Uses Redis distributed lock to ensure only one instance (of potentially many) runs agents at a time.
- **SCHEDULED agents:** Checked every 60s (poll interval). Respects `last_run_at` and `schedule_interval`.
- **ON_NEW_ARTICLE agents:** Dispatched via `_changes` feed longpoll on `articles` database. Each agent receives every new article. Sequence tracking persists across restarts.
- **Errors:** On exception, agent is marked with `status: ERROR` and logged; `last_run_at` is updated before dispatch so failed runs still count.
- **LLM config:** Resolved by the orchestrator via `resolve_agent_llm_config()` before dispatch: an agent's `llm_model_config.catalog_entry`, else the model catalog purpose of its logic module (`LOGIC_MODULE_PURPOSES`), else the environment default (`DEFAULT_LLM_PROVIDER`, `MODEL_NAME`). Logic modules receive `llm_config` as a kwarg and must NOT re-resolve it themselves.

### Agentic Philosophy

**Agent = triggered activity with context.** An agent is defined by what triggers it (schedule or new articles), what context it operates on (an issue), and what LLM capability it has access to (from the model catalog). The agent is a bridge between an issue's evaluation cadence and the deployment's LLM capability.

**Issue-centric cadence.** Each issue should define its own evaluation rhythm rather than being passively updated whenever any article arrives. The issue knows what it is tracking; the agent attached to it decides when and how to re-evaluate. This keeps logic close to meaning rather than scattering it across article-triggered callbacks.

### Adding Agent Logic
Agent orchestration supports two trigger types: `SCHEDULED` (runs on interval) and `ON_NEW_ARTICLE` (runs when articles arrive).

1. **Create logic function** in `tasks/agent_logic.py`:
   - Signature: `def my_logic(agent_config: dict, mcp_client, new_articles: list[dict] = None, llm_config: dict = None, **kwargs) -> None`
   - All functions must accept `**kwargs` to absorb unused keyword arguments
   - Add function name to `ALLOWED_LOGIC_MODULES` in `api/validation.py` (allowlist for security)
   - Use `mcp_client.call_tool()` to invoke MCP tools
   - Call `_call_llm(prompt, llm_config)` for LLM calls — do not instantiate providers directly

2. **Configure agent** via admin UI or API:
   - Set `trigger_type` to `SCHEDULED` (with `schedule_interval` like `"1h"`, `"2d"`) or `ON_NEW_ARTICLE`
   - Set `logic_module` to `"tasks.agent_logic.my_logic"`
   - Optionally pin a model with `llm_model_config: {"catalog_entry": "<name>"}`; otherwise add the module to `LOGIC_MODULE_PURPOSES` in `tasks/agent_orchestrator.py` so the catalog purpose applies

3. **Testing:**
   - Dispatch is automatic: `SCHEDULED` agents checked every 60s, `ON_NEW_ARTICLE` agents triggered within 1s of article arrival (via changes feed)
   - Mock `query_couchdb()`, `update_couchdb_doc_safe()`, and `mcp_client` in tests

## Environment Variables

Required: `COUCHDB_URI`, `COUCHDB_USER`, `COUCHDB_PASSWORD`, `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `JWT_SECRET_KEY`, `REDIS_PASSWORD`.

Notable optional: `ALLOW_PUBLIC_READ`, `ALLOW_REGISTRATION` (default off), `ARTICLE_EXPIRATION_DAYS` (default 30), `EVENT_ARCHIVE_DAYS` (default 365: an automatic Event is kept that long after its last article, without the articles, marked `event.archived_at`; no larger than the article limit deletes it with them, #532), `MODEL_NAME`, `DEFAULT_LLM_PROVIDER` (ollama/openai/gemini/aisa), `METRICS_PORT` (default 9000), `OTEL_TRACES_EXPORTER` (`none` (default), `console` or `otlp`, with `OTEL_EXPORTER_OTLP_ENDPOINT`), `DISABLE_CSRF`, `DISABLE_RATE_LIMIT`, `FEED_BACKOFF_MAX_HOURS` (default 6, 0 off; the backoff of feeds with nothing new and their health fields live in `tasks/feed_state.py`, #414/#416).

Event groups (#378): `EVENT_EMBEDDING_ENABLED` (default off; the switch of the whole feature: when true the worker's `EventGroupWorker` groups new articles, and only then is the embedding model loaded; Helm: `eventGroups.enabled`, which also gives the worker Redis, a model volume and more memory), `EMBEDDING_MODEL_DIR` (default `/data/models`; the model is downloaded there at first use, so it should be a persistent volume), `EMBEDDING_THREADS` (default 2). The rules live in `tasks/event_groups.py`, the embedding in `tasks/event_embedding.py`; their thresholds belong to that model. `tasks/event_store.py` keeps the articles of the last six days for comparison in Redis (not on the article documents), and `tasks/event_issues.py` keeps a group that several publishers report as an Issue (`kind: event`, `origin: "event_group"`, the grouping's own data under `event`, among it `event.languages`, the language codes of its articles, which gives the flag its ring on the Stream page, #469); the Issue is how a group is remembered between runs. An article that repeats another publisher's text (one owner's papers, a news agency's article) is a copy: `copies()` in `tasks/event_groups.py` finds it by the words, `event.articles` marks it with `copy_of`, and it is not counted as a source, neither for making the Issue nor in `sources` (`event_source_count()` in `api/db_constants.py`, the same count as the `members` view). The lists of Issues (API and MCP tools) leave these out unless asked with `include_automatic`; a new list should narrow its selector with `without_automatic_events()` from `api/db_constants.py`. `tasks/event_worker.py` wires them together: it listens to the `articles` changes feed (place kept in `config/event_groups_last_seq`, starting from "now"), runs one grouping at a time under a Redis lock, and never writes to an article document.

Trends (#393): `EVENT_TRENDS_ENABLED` (default off; of no effect without the event groups; Helm `eventGroups.trends`). `tasks/trend_issues.py` links Events whose centroids are close into Trends (`kind: trend`, `origin: "trend_link"`, members are the Events' Issue ids, the linking's own data under `trend`). Trends may overlap: an Event joins every open Trend it is close to (close to the Trend's centroid and linked to one of its Events), two linked Events that share no Trend begin one, a Trend that is another Trend again (80 % of its Events in one of about its size) is folded into it unless a person changed it, and otherwise Trends are not joined. The worker runs it after a grouping, under the same lock, at most every 30 minutes. Such a Trend does not keep its Events or their articles (`tasks/cleanup_task.py`), and the lists leave it out as they do automatic Events (`without_automatic_events()`, `include_automatic`).

Bluesky (#438): `BLUESKY_HANDLE` and `BLUESKY_APP_PASSWORD`, the deployment's account for sharing an Issue (`POST /api/issues/<id>/share`, `publish_to_bluesky`); Helm `bluesky.existingSecret` names a Secret with those keys. Empty leaves sharing off. An article is shared from the side column in two steps (#379): `POST /api/articles/share/preview` proposes a text and posts nothing, `POST /api/articles/share` posts exactly the text it is given (at most 300 characters; the link goes out as a link card beside it and is not counted). Both are admin-only and name the article by its `link` in the body; the UI (`BlueskyShare.vue`) offers it when `GET /api/auth/config` names `bluesky_handle`, which only a signed-in caller is told (#483; read through `ui/src/utils/authConfig.ts`). An Event or a Trend is shared the same way (#474): `POST /api/issues/<id>/share/preview`, then `POST /api/issues/<id>/share` with the reviewed `text` (admin-only; without `text` the server writes and posts unseen; text only, no link). An Issue already shared answers 409 (`existing_bluesky_post()` in `api/bluesky_ops.py`, #494) unless a person posts it again on purpose (`repost_of`, the latest post's URI, with a reviewed `text`; the earlier URIs stay in `social_posts.bluesky_earlier`; not offered by the MCP tool), and a share claims its Issue before it asks the model, so that two at once post once (`claim_issue_share()`, the marker `social_posts.bluesky_pending`, #506; `docs/social-export-bluesky.md`), and the preview marks a text the model did not write (`propose_issue_post_text()`, #495). The chat cannot post: its model is not given `publish_to_bluesky` (`CHAT_WITHHELD_TOOLS` in `api/chat_routes.py`); it writes each draft in a code block, and the side column takes one to the share field (`ui/src/utils/chatDrafts.ts`). `BLUESKY_PDS_URL` (Helm `bluesky.pdsUrl`, or the Secret's key) names the account's server when it is a self-hosted PDS; unset, `bluesky_service()` looks it up from the handle and falls back to bsky.social (#562).

AISA (in-cluster OpenAI-compatible proxy, additive to the direct providers): `AISA_BASE_URL`, `AISA_API_KEY` or `AISA_API_KEY_FILE`, `AISA_MODEL`. The standard Secret contract names `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `OPENAI_MODEL` are also accepted. Resolution lives in `api/llm/aisa.py`; the Helm chart maps the AISA Secret with `aisa.enabled=true`. See `docs/llm-configuration.md`.

### Version and Build Metadata

`APP_VERSION` and `BUILD_NUMBER` are injected at build/deployment time for display in the About page.

**Convention:**
- **APP_VERSION**: Image tag (e.g., `"main"` for dev builds, `"0.6.1"` for releases). Injected via Docker `ARG APP_VERSION` and Helm environment variables.
- **BUILD_NUMBER**: GitHub Actions run number in CI (e.g., `123`). For local dev builds, use a timestamp (e.g., `"2026-03-13 14:30:45"`) to identify when the build was created.

**Build workflows:**
- **ci.yml**, job `dev-images` (pushed to `main` branch, after the tests of the same run pass): Tags images as `:main` and `:sha-<hash>`. Sets `APP_VERSION=dev` at build time (default fallback).
- **docker-release.yml** (pushed to `v*.*.*` tags): Waits for a successful CI run of the tagged commit, then tags images with semantic versions (`:0.6.1`, `:0.6`, `:0`, `:latest`). Extracts clean version from git tag and injects via `APP_VERSION=<version>`.

**Kubernetes deployment:**
- Helm `values.yaml` specifies `api.image.tag` and `ui.image.tag` (default: `"main"`). These tag values are passed to containers as `APP_VERSION` environment variable.
- Override in custom values: `helm install moirai . --set api.image.tag=0.6.1` for release deployments.
- Display format: `Moirai v<APP_VERSION> (<BUILD_NUMBER>)` (e.g., `"Moirai v0.6.1 (2025)"`).
