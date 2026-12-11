# Social Export: Bluesky Integration

## Overview
Moirai aims to not only synthesize information but also to facilitate its dissemination. The Social Export functionality allows synthesized Issues and Trends to be shared directly to external social platforms, starting with **Bluesky**.

This document outlines the conceptual approach and architectural design for exporting Moirai data to the AT Protocol.

## Conceptual Framework
Social export is the final step in the "Information -> Action" pipeline. It bridges the gap between Moirai's internal data lake and the public discourse.

Key goals include:
1. **Context Preservation:** Ensuring that exported posts retain links to their original articles or Moirai issues.
2. **Seamless Workflow:** Allowing analysts to share findings with a single click from the UI. (The share action lost its place when the Dashboard was removed in v0.12.0; sharing an article from the Stream page is #379, an Event or a Trend #474.)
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

### Sharing an article (#379)
In the Stream page's side column, an admin sees **Share to Bluesky** on an article, when the deployment has a Bluesky account (`bluesky_enabled` in `GET /api/auth/config`). It takes two steps: `POST /api/articles/share/preview` proposes a text (written by the model of the `social_export` purpose, in the article's language, with the article's link), and nothing is posted; the reader edits the text, with a count of the characters left, and **Post** sends it to `POST /api/articles/share`, which posts exactly that text. The post is at most 300 characters including the link, which the server appends if the text lacks it. In the post the link is a clickable link. **Cancel** discards the text and sends nothing. Nothing is stored on the article; the answer carries the URL of the post, which the panel shows.

### Sharing an Event or a Trend (#474)
The same two steps for an Issue, in the same side column and with the same component (`BlueskyShare.vue`), for an admin when `bluesky_enabled`: `POST /api/issues/<id>/share/preview` proposes a text and posts nothing; `POST /api/issues/<id>/share` with `text` posts exactly that text (at most 300 characters). Both routes are admin-only and allow 10 requests a minute.

- **Without `text`** the share route still writes the post with the model and sends it unseen (owner's decision of 2026-12-11): that is the path of a script or another client. The side column always sends the reviewed text.
- **When the model fails** (an error, or an empty answer), the preview says so: `generated` is false, `warning` says why, and the text is the Issue's title and description, for the reader to rewrite or post. A share without `text` posts nothing then and answers 502 (#495). The MCP tool `publish_to_bluesky` still posts the title and description in that case.
- **Once only.** An Issue whose `social_posts.bluesky` is set is refused by both routes with 409 and the URL of the earlier post, and the side column shows that post (#494). `existing_bluesky_post()` in `api/bluesky_ops.py` is the check; the MCP tool does not use it yet. There is no deliberate second post.
- **Text only.** The owner's decision allows a link when an Issue has an address that a reader outside the deployment can open. None has one today: the Stream page opens an Issue (`?open=issue:<id>`) only for a signed-in user, and a public Issue's own page went with #375. So the post carries no link and the column offers none.
- The post's URI is recorded in the Issue's `social_posts.bluesky`. If it could not be recorded, the answer is still a success, with a `warning` not to post it again.

### The Share Interface
A "Share" button on the Issue and Trend detail views opens an export preview. Users can review the generated text, adjust threading, and confirm the post.

### Automated Digests
Agents can be configured to perform daily or weekly "Trend Digests," selecting the most significant observations and presenting them as a cohesive thread.

## Future Multi-Platform Support
While Bluesky is the initial target due to its open nature (AT Protocol), the architecture is designed to be extensible to other platforms (e.g., Mastodon, LinkedIn) by implementing additional export adapters.
