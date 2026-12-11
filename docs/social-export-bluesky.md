# Social Export: Bluesky Integration

## Overview
Moirai aims to not only synthesize information but also to facilitate its dissemination. The Social Export functionality allows synthesized Issues and Trends to be shared directly to external social platforms, starting with **Bluesky**.

This document outlines the conceptual approach and architectural design for exporting Moirai data to the AT Protocol.

## Conceptual Framework
Social export is the final step in the "Information -> Action" pipeline. It bridges the gap between Moirai's internal data lake and the public discourse.

Key goals include:
1. **Context Preservation:** Ensuring that exported posts retain links to their original articles or Moirai issues.
2. **Seamless Workflow:** Allowing analysts to share findings with a single click from the UI. The share action lost its place when the Dashboard was removed in v0.12.0 and returned in the Stream page's side column (#379).
3. **Agentic Automation:** Enabling LLM agents to draft and schedule social media digests based on synthesized trends.

## Technical Architecture

### 1. AT Protocol Integration
We utilize the `atproto` SDK to interact with the Bluesky API. The integration is encapsulated within a specialized MCP tool, allowing both human users and agents to trigger exports.

### 2. Post Generation Logic
Exporting an Issue involves more than just copying a title. Our agent-powered generation logic:
- Summarizes the core finding.
- Attributes the source articles.
- Handles threading for long-form analyses.
- Formats mentions and hashtags for optimal engagement.

### 3. Security & Credentials
The deployment's account comes from the environment: `BLUESKY_HANDLE` and `BLUESKY_APP_PASSWORD`, from the Secret named in Helm `bluesky.existingSecret` (Docker Compose: the variables of the same names). Until #438 it was on the userspace document.

## Functional Components

### The Share Interface
The Stream page's side column has a "Share to Bluesky" action for the article, event or trend it is open on (#379). The server proposes a text, the reader edits it, and nothing is posted before "Post to Bluesky". The action is shown only to a logged-in reader when the deployment has Bluesky credentials.

| Route | What it does |
|---|---|
| `GET /api/share/status` | `{"bluesky": {"configured": true, "handle": "…"}}`; never the app password |
| `POST /api/articles/<id>/share/draft` | Proposes `text` (at most 300 characters) and names the `link` that will be attached. Posts nothing |
| `POST /api/articles/<id>/share` | Posts the required `text` with the article as a link card |
| `POST /api/issues/<id>/share/draft` | Proposes `text` from the issue and its articles. Posts nothing |
| `POST /api/issues/<id>/share` | Posts `text` when given, otherwise a generated one, and records the post in the issue's `social_posts` |

Each takes `{"platform": "bluesky"}`, requires a login and allows 10 requests a minute. An article's `<id>` is its document id, which `stream.rss` carries as `moirai:id` on the item's `<guid>`.

The credentials are a Bluesky handle and an [app password](https://bsky.app/settings/app-passwords), from the environment (see Security & Credentials above).

### Automated Digests
Agents can be configured to perform daily or weekly "Trend Digests," selecting the most significant observations and presenting them as a cohesive thread.

## Future Multi-Platform Support
While Bluesky is the initial target due to its open nature (AT Protocol), the architecture is designed to be extensible to other platforms (e.g., Mastodon, LinkedIn) by implementing additional export adapters.
