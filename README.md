# Moirai - MCP-Powered GenAI Press Review Service

Moirai is an aggregated RSS reader with an analytical layer on top. It fetches your feeds, files their articles into sections and annotates them with an LLM, and shows them as one stream. On top of the stream, Issues tie articles together: an event that several publishers report, a trend that runs for weeks. AI agents work on the same data through the Model Context Protocol (MCP).

It consists of:

* **UI and REST API (port 8088):** the Stream page (the article flow, by section, also as RSS), Login and Settings, where the feeds and the LLM models are managed.
* **MCP server (port 8090):** tools for agents to read feeds and articles and to keep Issues, over Server-Sent Events (SSE).
* **Worker and scheduler:** fetch the feeds, store and annotate the articles, group the reports of one event.
* **CouchDB and Redis:** storage and cache.

**Architecture Details:** See [docs/architecture.md](docs/architecture.md).

## Quick Start

This runs Moirai on one machine with docker-compose, to try it out or to develop it. A deployment that stays up runs on Kubernetes with the Helm chart: see [`helm/README.md`](helm/README.md).

You need Docker with Compose, and Node.js with Yarn to build the UI once (the Node major in `ui/.nvmrc`; see [Manual Setup](#manual-setup-local-dev) for installing them).

### 1. Settings

```bash
cp .env.example .env
```

Edit `.env`: set `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `COUCHDB_PASSWORD`, `REDIS_PASSWORD` and `JWT_SECRET_KEY` (for example `python3 -c "import secrets; print(secrets.token_hex(32))"`). For annotation, point `OLLAMA_BASE_URL` and `MODEL_NAME` at an LLM, or leave it for now: the stream works without one.

### 2. Build the UI and start the stack

The compose file serves the UI from `ui/dist` of this checkout, so build it first:

```bash
(cd ui && corepack enable && yarn install && yarn build)
docker compose up -d --build
```

This starts:
* `nginx` — the UI and the API at [http://localhost:8088](http://localhost:8088)
* `api` — Flask REST API
* `worker` — turns fetched feeds into articles, annotates them, groups events
* `mcp-server` — MCP server for agents at [http://localhost:8090/sse](http://localhost:8090/sse), metrics at `:9000/metrics`
* `couchdb` — database, with its admin UI at [http://localhost:5984/_utils](http://localhost:5984/_utils)
* `redis` — cache, rate limits and locks
* `mcp-inspector` — the MCP Inspector at [http://localhost:6274](http://localhost:6274), for trying the tools

### 3. Add feeds and fetch them

1. Open [http://localhost:8088](http://localhost:8088) and sign in with the email `<ADMIN_USERNAME>@localhost.local` and `ADMIN_PASSWORD`.
2. **Settings → Feeds**: add feeds one by one, or import a list or an OPML file. Each feed can be filed under a section (General, Sports, Culture, Business).
3. The compose file has no scheduler: fetch the feeds that are due with

    ```bash
    docker compose run --rm api python run_scheduler.py
    ```

    and run it again, or from cron every 10 minutes, to keep the stream current. (On Kubernetes a CronJob does this.)
4. **Stream**: the articles appear within a minute, as the worker stores them. Its menu chooses the sections, the density and the grouping, and gives an RSS link for the current view.

### 4. Configure the LLM

Annotation (topics, priority, sentiment) and the conversations use an LLM. Sign in as the admin, open **Settings**, and choose the provider and model, or give a model per job in the model catalog. See [docs/llm-configuration.md](docs/llm-configuration.md).

The UI is the Stream page, Login and Settings since 0.12.0. Issues (events and trends), the conversations and the agents are in the API and the MCP server, and return to the UI as parts of the Stream page.

## Development

### Project Structure

```
.
├── api/             # Flask REST API (Port 8088)
├── ui/              # Vue.js Frontend
├── mcp_server.py    # MCPServer Server (Port 8090)
├── tasks/           # Background tasks and helpers
├── tests/           # Unit and integration tests
├── helm/            # Kubernetes charts
└── docker-compose.yml
```

### Manual Setup (Local Dev)

If you want to run components individually without Docker:

1. **Install Miniforge (if needed):**

    ```bash
    # Linux x86_64
    curl -L -o /tmp/Miniforge3.sh https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-Linux-x86_64.sh
    bash /tmp/Miniforge3.sh
    ```

1. **Create/Use a Miniforge Environment:**

    ```bash
    mamba env create -f environment.yml
    mamba activate moirai
    ```

    If `mamba` is not found after installing Miniforge, run `~/miniforge3/bin/conda init bash` once and open a new shell.

1. **Node.js and Yarn:** the UI needs the Node major in `ui/.nvmrc` and Yarn 4 through Corepack. The commands below use [nvm](https://github.com/nvm-sh/nvm#installing-and-updating) to install Node; install nvm first, or install that Node major another way and skip the `nvm install` line. Node 25 and later no longer bundle Corepack, so install it once per Node version:

    ```bash
    cd ui
    nvm install          # reads ui/.nvmrc
    npm install -g corepack && corepack enable
    yarn install         # also installs the git hooks, see below
    cd ..                # the steps below run from the repository root
    ```

1. **Git hooks:** `yarn install` in `ui/` installs one pre-commit hook for the whole repository (husky, `.husky/pre-commit`). It runs `prettier` on staged UI files and, when Python or YAML files are staged, `black`, `ruff` and the hygiene hooks from `.pre-commit-config.yaml`. The Python half needs `pre-commit` on `PATH`, so commit from a shell with the `moirai` environment active. Do not run `pre-commit install`: husky owns `core.hooksPath`. CI enforces `ruff`, `black --check` and `prettier --check` regardless; the hygiene hooks (trailing whitespace, end of file, YAML syntax, large files) run only locally.

1. **Database:** Ensure CouchDB is running (e.g., via `docker compose up couchdb`).
2. **API:**

    ```bash
    mamba run -n moirai python main.py
    ```

3. **MCP Server:**

    ```bash
    mamba run -n moirai python mcp_server.py
    ```

4. **UI:**

    ```bash
    cd ui
    yarn install
    yarn dev
    ```

### Local Testing Policy

Before committing and pushing changes, run relevant local tests for the area you touched (API, UI, MCP, or integration). If local tests cannot be run, explicitly document why (and what you did instead) in the commit message body or pull request description.

## Documentation

* [Architecture](docs/architecture.md)
* [LLM Configuration](docs/llm-configuration.md) - How to configure Ollama, OpenAI, Gemini, and the in-cluster AISA proxy.
* [External REST API](docs/external-api.md) - Using the REST API and the MCP tools from outside, and which of them are stable in 1.0.
* [Admin Guide](docs/tutorial-admin.md) - Deployment, users, feeds, agents, maintenance.
* [Helm chart](helm/README.md) - Installing on Kubernetes, and the chart's values.
* [Release Process](docs/releasing.md) - Release and RC checklist.

## License

MIT License
