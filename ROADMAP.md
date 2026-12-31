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
| **v1.1.1** | Fixes after 1.1.0: one article is stored once, named by the id its feed gives it (#559); one text on several sites is one source of an Event (#558); a chat turn longer than a minute is no longer cut off by the chart's proxy (#550). Bluesky: a draft from the conversation goes to the share field and the chat cannot post by itself, an article's link is a link card, two shares at once post once (#506), an Issue can be posted again on purpose (#494), an account on a self-hosted PDS can sign in (#562). A conversation can be copied as Markdown with what it was about. |
| **v1.1.0** | An admin shares an article, an Event or a Trend to Bluesky from the Stream page's side column, with the post text reviewed before it is sent (#379, #474). A Trend shows its Events as a timeline in the side column, and an Event names its Trends (#393). A Trend that is another Trend again is folded into it (#393). An answer in the side column's conversation says which model gave it. On a phone the Stream's dots keep their size and a tap opens their details. Before it, v1.0.1 (2026-12-29): the cleanup runs in the worker only (#545), the feed health backfill waits for its index (#543), Events grouped before 1.0.0 are linked into Trends. |
| **v1.0.0** | Stable contracts: the REST API, the MCP tools and the stored data model, each route and tool marked stable or experimental ([`docs/external-api.md`](docs/external-api.md#stability-in-10)). One shared space: the userspace is removed, access is by role (#438). Only the plain Issue names (#408). Registration closed unless the deployment opens it (#452); sign-in is the password and GitHub (#453). Feeds back off when they have nothing new or fail, and show their health (#414–#416). An automatic Event is archived instead of deleted, an Issue has a history, and the History keeps a timeline (#532). Events can be linked into Trends that may overlap, off by default (#393). `publish_to_bluesky` for admins (#475); the Bluesky account is shown and can be tested (#483). A Settings page with the Stream page's look. Deploy hardening (#480) and an upgrade from 0.13 that needs no extra values (#504). Released with two things left for after it (owner, 2026-12-27): event groups are not yet checked in production (#378), and the search time measured on 2026-12-02 is accepted as it is (#387). |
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

v1.0.0 is released: the REST API, the MCP tools and the stored data model are stable (what is stable and what experimental is in [`docs/external-api.md`](docs/external-api.md#stability-in-10)), and the upgrade from 0.13 is described under "Upgrading to v1.0.0" in [`CHANGELOG.md`](CHANGELOG.md). The work order from here:

1. **After 1.0**: event groups checked in production, a labelled sample for the Trend thresholds, more MCP tools, then visible agents and the foundation work below. Trends in the Stream page and sharing to Bluesky shipped in v1.1.0.
2. **Agentic autonomy (deferred)**: Plan-Execute-Reflect, persistent agent memory. Last.

---

## 🔭 After 1.0

| Issue | What |
|---|---|
| #378 | **Event groups switched on and checked in production**: the quality of the groups on real data, across languages; the latency of the article-to-Issue index (#412) measured. Planned for 1.0 and moved after it (owner, 2026-12-27). Keeping an automatic Event as one's own from the side column, the last acceptance criterion, also comes here (owner, 2026-12-07): editing an Event already protects it from the cleanup |
| #532 | **Keep the trace**: an automatic Event is archived when its articles expire instead of deleted, an Issue records its history (merges, changes, archiving), and the History, a timeline in a database of its own that only grows, keeps an entry for each of these after the Issue itself is gone. The ground for following Trends and Epics over months |
| #393 | **Trends**: link event groups into long-term subjects. The linking is in (off by default, `EVENT_TRENDS_ENABLED`): Events whose centroids are close form Trends that may overlap. Since 1.1.0 a Trend shows its Events as a timeline in the Stream page's side column, and duplicate Trends are folded. Still open: a labelled sample for the thresholds |
| #398 | **MCP tools for exploring event groups and trends** |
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
- **[Social Export (Bluesky)](docs/social-export-bluesky.md):** Shipped in v0.7.0 for issues; reframed as "share something from the reader / from an issue," not "publish agent output." The issue share lost its UI in #375; since v1.1.0 an admin shares an article, an Event or a Trend from the Stream page's side column (#379, #474).

---

## 📚 Reference Documentation

- **[Open questions](docs/open-questions.md):** Decisions not yet taken, and what waits for each.
- **[Architecture Overview](docs/architecture.md):** The high-level system design.
- **[Observability & Intervention UI](docs/observability-intervention-ui.md):** Sessions, approvals, cancellation. The backend exists; the UI design predates the Stream-only UI.
- **[Metrics & Alerting](docs/metrics-and-alerting.md):** Prometheus instrumentation, alerts, and Grafana dashboards.
- **[External API Guide](docs/external-api.md):** How to integrate with Moirai from outside.
- **[Tutorials](docs/readme.md):** User, Admin, and Developer guides.
- **[Releasing Process](docs/releasing.md):** Standard procedure for project releases.
