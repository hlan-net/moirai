# Moirai Project Roadmap

This document outlines the planned improvements and strategic direction for Moirai. For detailed technical designs and conceptual rationale, refer to the individual documents in the [`docs/`](docs/) directory.

---

## 🗺️ Vision

Moirai is, first and foremost, an **aggregated RSS reader** — the Stream page is the product. On top of that reader, the Greek Fates metaphor names an **analytical extension**: Clotho gathers the thread (feeds), Lachesis measures it (issues), Atropos acts on it (agents). The Fates layer helps the human do analysis and follow-ups on what flows through the Stream — it is not a replacement for reading, it is what comes after reading.

Three principles flow from that vision:

1. **Reader-first.** The Stream's quality is non-negotiable; analytical features are additive.
2. **Issue-centric meaning.** Persistence and significance belong to Issues, not to article state. The Stream is a flow, not an inbox.
3. **Visible, controllable agents.** As soon as agents act autonomously, the human needs both visibility into and control over their behavior — that visibility is part of the product, not an afterthought.

---

## ✅ What's shipped

| Version | Highlights |
|---|---|
| **v0.13.x** | The MCP tools check who may use a userspace (#399). First part of the 1.0 cleanup (#423–#426): every REST route and MCP tool is marked stable or experimental, the Event and Trend alias tools and the userspace `llm_config` are removed. Plain names for the Issue fields (#408). Event groups, switched off by default (#378). Article search from an index (#387). The cleanup stops when it cannot read the Issues. v0.13.1, from the `release/0.13` branch, carries dependency updates only. v0.13.2 (2026-12-11), from the same branch, carries the deploy hardening of #480 (#481, backported in #498). |
| **v0.12.x** | The UI is the Stream page, Login and Settings (#375): the Dashboard, Lifespan, Chat, Agents, Sessions and Mythology views are removed from the frontend, their backend stays. Feed management moves to a Feeds tab in Settings. In v0.12.1 the first functions return to the Stream page: a side column for a conversation about an article, an event or a trend (#376), and search (#377). |
| **v0.11.x** | Stream sections: Top stories, Sports, Culture, Business, several at once from one menu. Stream page served from the `stream.rss` cache. Python 3.12. MCP Python SDK 2.x; agents can call tools. Pooled CouchDB connections; bounded whole-database reads. Formatting enforced in CI; Python pins visible to Dependabot. |
| **v0.10.x** | Single implicit userspace (MCP, REST API, UI). Model catalog for annotation, chat, agents and social export, editable in the admin UI. Bounded feed-fetch pool. Security and dependency updates. |
| **v0.9.x** | AISA in-cluster inference proxy as an LLM provider. Closed annotation topic vocabulary and re-annotation at backlog scale. Scheduler and worker split from the API. Issues model ("The Fates", 2nd iteration). |
| **v0.8.1** | Hotfix: worker memory bump (OOMKill), Gemini chat context preamble + copy/download fix. |
| **v0.8.0** | Agent observability backend: step-level tracing, approval gate, cancellation, session timeline API. MCP tools migrated to standardized `MCPResponse` envelope. Wacom pen click-drag fix. |
| **v0.7.2** | Hotfix: Wacom pen drag threshold. |
| **v0.7.1** | Dependency bumps (starlette 1.0, bcrypt 5.0). Public Mythology page; public/private issue distinction. |
| **v0.7.0** | Userspace as a first-class document with LLM credentials. Session logging foundation. Chat LLM override. Quick actions. Draggable chat. Bluesky export. |

See [`CHANGELOG.md`](CHANGELOG.md) for the latest release and the full history.

---

## 🎯 Current priorities

The production instance is close to what its owner uses every day, so the next goal is **v1.0.0**. Here 1.0 means that the REST API, the MCP tools and the stored data model are stable, and that the instance can be used daily without surprises. The work order:

1. **v1.0.0**: stable names, event groups switched on and checked in production, reliable feeds, and documentation that matches. v0.13.0 shipped the userspace check of the MCP tools (#399) and the first part of the 1.0 cleanup (#423–#426). The rest of the table below is on `main` except event groups in production (#378) and the search time (#387); the upgrade from 0.13 is described under "Upgrading to v1.0.0" in [`CHANGELOG.md`](CHANGELOG.md).
2. **After 1.0**: trends, more MCP tools, sharing, then visible agents and the foundation work below.
3. **Agentic autonomy (deferred)**: Plan-Execute-Reflect, persistent agent memory. Last.

---

## 🚀 Next up: v1.0.0

**Focus:** Stable contracts and a reader that can be relied on every day.

| Issue | What | Status |
|---|---|---|
| #408 | **Remove the old Issue names**: `?longevity=`, `DELETE /api/issues/<id>/premises`, `name` and `longevity` when an Issue is created, and the renaming on read in `api/db.py` (the MCP tools `forge_issue`, `measure_issue` and `seal_issue` went with #425). 1.0 is the last break of compatibility before the contracts are frozen | On `main` (#445) |
| #378 | **Event groups switched on and checked in production**: the quality of the groups on real data, across languages; the latency of the article-to-Issue index (#412) measured. Keeping an automatic Event as one's own from the side column, the last acceptance criterion, comes after 1.0 (owner, 2026-12-07): editing an Event already protects it from the cleanup | Planned |
| #414 | **Scheduler backs off feeds that have nothing new** (6 % of fetches bring an article) | On `main` (#447) |
| #415 | **Feed fetch honours `Retry-After`, `max-age` and `ttl`**, and backs off failing feeds | On `main` (#448) |
| #416 | **Feeds show their last article and last successful fetch**, and silent or broken feeds are marked | On `main` (#447) |
| #438 | **One shared space: the userspace goes.** No MCP tool or REST route takes or filters by one; access by role; `/api/userspaces`, `DEFAULT_USERSPACE` and the startup migration removed; the Bluesky account from the environment. Replaces the backfill of #429 (data stored without a userspace) | On `main` (#439–#441) |
| #427 | **Cleanup of what earlier experiments left behind**: dead files and unused requirements (#423), transition code (#424), the backend of the removed views sorted into stable, experimental and removed (#425), two documents that are not about the product as it is (#426) | Shipped in v0.13.0 |
| #425 | **Which interfaces are stable**: every REST route and MCP tool is stable or experimental ([`docs/external-api.md`](docs/external-api.md#stability-in-10)); the Event and Trend alias tools are removed | Shipped in v0.13.0 |
| #450 | **Documentation for 1.0**: README, installation (Helm and docker-compose) and the Helm values; the values nothing read removed | On `main` (#451) |
| #453 | **Sign-in is the password and GitHub**: the Google and Microsoft Entra buttons and settings, which had no working flow, are removed; the GitHub client can be set in Settings | On `main` (#454) |
| #452 | **Registration is closed unless the deployment opens it**: `ALLOW_REGISTRATION` (Helm `api.allowRegistration`), off by default, since a signed-in user reads everything and can use the deployment's models | On `main` (#468, merged with #454) |
| #469 | **A ring on an Event's flag when it is reported in several languages**: the grouping keeps the languages of an Event's articles on the Issue (`event.languages`) | On `main` (#470) |
| #475 | **`publish_to_bluesky` is served**, as an experimental tool for admins; an admin's chat can post with it without a confirmation, and an agent unless its config has `require_approval` | On `main` (#486) |
| #480 | **A release whose image cannot be pulled no longer takes the worker and the scheduler down**: the scheduler's job has a deadline, the worker rolls, the images are checked before the deploy | On `main` (#481); shipped in v0.13.2 (backported in #498) |
| #504 | **An upgrade from 0.13 with `--reuse-values` renders**: the templates give every value added since 0.13 its default, so the deploy command needs no extra `--set` | On `main` (#505) |
| #387 | **The search time in production recorded**: the index is shipped (v0.13.0); the time of a search for a rare word and for one that matches nothing is measured after the rollout and written to the issue, which is then closed | Open: measured after the v0.13.0 deploy (2026-12-02: 10.4 s for a word that matches nothing, 0.9 s for one that matches, one run each) and written to the issue; not closed |

---

## 🔭 After 1.0

| Issue | What |
|---|---|
| #532 | **Keep the trace**: an automatic Event is archived when its articles expire instead of deleted, an Issue records its history (merges, changes, archiving), and the History, a timeline in a database of its own that only grows, keeps an entry for each of these after the Issue itself is gone. The ground for following Trends and Epics over months |
| #393 | **Trends**: link event groups into long-term subjects. The linking is in (off by default, `EVENT_TRENDS_ENABLED`): Events whose centroids are close form Trends that may overlap. Still open: a place in the Stream page, a labelled sample for the thresholds |
| #398 | **MCP tools for exploring event groups and trends** |
| #379 | **Share an article to Bluesky**, with the post text reviewed before sending |
| #309 | **Convergence feed**: an RSS output of subjects several sources pick up, alongside `stream.rss` (idea, not scheduled) |

#378 and #309 need the same answer to "are these two articles the same story"; whatever decides it should serve both.

### Visible Agents

> This was planned as v0.9.0. The v0.9–v0.12 releases shipped other work (see "What's shipped"), and it now comes after 1.0.

**Focus:** Make the v0.8.0 agent observability/intervention work usable by the human in the loop, and surface platform health to the operator.

#### Track 1 — Observability & Intervention UI
See [`docs/observability-intervention-ui.md`](docs/observability-intervention-ui.md) for the conceptual treatment. That document describes separate `/sessions` and `/approvals` pages. A Sessions list and session detail shipped in v0.8.2 and were removed with the other views in #375, so the shape below has to be decided again as parts of the Stream page or Settings before it is built.

- **Sessions list** — recent agent and chat sessions.
- **Session detail** — timeline of steps (LLM calls, tool calls, approval gates) for a single run, with a Cancel action while running.
- **Approvals inbox** — pending approval requests with a count badge. Approve / Deny posts to the existing backend.

No backend changes — every endpoint is already in place from v0.8.0.

#### Track 2 — Metrics & Alerting
See [`docs/metrics-and-alerting.md`](docs/metrics-and-alerting.md) for full conceptual treatment.

- **Moirai-specific Prometheus metrics** — `moirai_articles_ingested_total`, `moirai_articles_per_issue_total`, `moirai_agent_sessions_*`, `moirai_agent_tool_call_latency_seconds`, `moirai_approvals_*`. Labels include `feed_id`, `issue_id`, `agent_id`.
- **ServiceMonitor coverage** — extend Helm so the API (and worker, if instrumented there) are scraped alongside the existing MCP-server monitor.
- **PrometheusRule alerts** — `MoiraiPodOOMKilled`, `MoiraiLowIngestRate`, `MoiraiAgentErrorRate`, `MoiraiApprovalsBacklog`. The v0.8.1 OOM incident is the motivating example.
- **Grafana dashboard** — committed JSON, auto-imported via the standard ConfigMap pattern. Panels for ingestion velocity, agent activity, tool latencies, approval queue, pod health.
- **Operator guide** — recipes for common questions, dashboard import instructions, alert meanings.

---

## 🛠️ Future Releases

### Foundation Hardening (unscheduled; originally pencilled in as v0.10.0)
**Focus:** Security and deployment ergonomics. Not glamorous, overdue.

- **[Security Hardening](docs/security-enhancements.md):** JWT session model, Role-Based Access Control (RBAC). Since #438 an instance is one shared space and access is by role; rights per tool are needed before the MCP server is opened to clients outside the cluster.
- **Deployment UX:** Reduce the operator overhead of running Moirai in varied environments. No design document yet.

### Agent Autonomy (deferred, after 1.0)
**Focus:** The speculative agentic bets — explicitly last in the priority order. This was pencilled in as v1.0.0; 1.0 now means stable contracts and a daily reader instead.

- **[Agentic Infrastructure](docs/agentic-improvements.md):** Plan-Execute-Reflect loops, persistent agent memory.

### Kubernetes-native Inference (capability-gated)
**Focus:** Represent the LLM backends (Ollama, hailo-ollama on `192.168.1.12`) as Kubernetes resources instead of raw URLs in Helm values.
**Priority:** Low. Decided 2026-09-28: revisit each item when the cluster in use gains the listed capability. As of that date (k3s v1.36.4) it has Gateway API base CRDs only.

| Item | Capability gate |
|------|-----------------|
| **[External Ollama as a Service](docs/k8s-external-ollama-service.md)**: selectorless Service + EndpointSlice | None; possible today |
| **[Gateway API Inference Extension](docs/k8s-gateway-inference-extension.md)**: `InferencePool` routing | Inference Extension CRDs + in-cluster model-server pods |
| **[In-cluster Ollama](docs/k8s-in-cluster-ollama.md)**: KServe / KubeAI / ollama-operator | Operator installed + node capacity for models |
| **[DRA for the Hailo NPU](docs/k8s-dra-hailo-npu.md)**: NPU as a schedulable resource | NPU host joined as node + Hailo DRA driver/device plugin |

---

## 🛡️ Strategic Pillars (cross-cutting)

These are not version-pinned; they accumulate as the platform grows.

### Reader Experience
The Stream page is the product's primary surface, and since v0.12.0 the only reading UI. It is **explicitly not** an inbox (no read/unread, no save/archive). The earlier rule that it is not a database to be queried has been relaxed: the section menu (#344) chooses what flows, and search (#377) lets a logged-in reader find an article, with the stream kept loaded underneath. Keyboard shortcuts for moving through the stream remain out of scope. Improvements should sharpen the flow itself: feed health, deduplication (#378), image rendering, mobile layout, density.

- **[Stream Sections](docs/stream-sections.md):** Four newspaper-style tabs — Top stories (default), Sports, Culture, Business. A fixed editorial split of the flow, assigned at ingestion from feed category and link path (annotation topic as fallback), not a reader-composed filter. Shipped in v0.11.x (#266); since v0.11.5 several sections can be chosen at once from one menu (#344). The closed topic vocabulary (#249) serves the fallback.

### Input Diversity & Precision
- **Pointer interaction:** Wacom, touch, and mouse parity on the Stream page and its side column. The earlier design, written for the Dashboard's draggable chat, is [archived](docs/archive/pointer-interaction-wacom-touch.md).

### Architectural Foundations
- **MCP Tool Standardization** — shipped in v0.8.0 (standardized `MCPResponse` envelope across all tools).
- **[Configuration Management](docs/settings-store-refactoring.md):** Centralized settings.

### Wizard & Capture
Issue creation had its UI in the views #375 removed; the backend remains. Both items wait for a place on the Stream page (the side column, #376, is the likely one).

- **Form-based issue creation:** a traditional form as an alternative to the conversation. Earlier proposal: [archived](docs/archive/proposal-form-wizard.md).
- **LLM-driven issue creation:** the conversation that raises an issue from an article. Earlier design: [archived](docs/archive/issue-raise-wizard.md).

### Social
- **[Social Export (Bluesky)](docs/social-export-bluesky.md):** Shipped in v0.7.0 for issues; reframed as "share something from the reader / from an issue," not "publish agent output." The issue share lost its UI in #375; sharing an article from the Stream page is #379.

---

## 📚 Reference Documentation

- **[Open questions](docs/open-questions.md):** Decisions not yet taken, and what waits for each.
- **[Architecture Overview](docs/architecture.md):** The high-level system design.
- **[Observability & Intervention UI](docs/observability-intervention-ui.md):** Sessions, approvals, cancellation. The backend exists; the UI design predates the Stream-only UI.
- **[Metrics & Alerting](docs/metrics-and-alerting.md):** Prometheus instrumentation, alerts, and Grafana dashboards.
- **[External API Guide](docs/external-api.md):** How to integrate with Moirai from outside.
- **[Tutorials](docs/readme.md):** User, Admin, and Developer guides.
- **[Releasing Process](docs/releasing.md):** Standard procedure for project releases.
