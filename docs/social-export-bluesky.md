# Social Export: Bluesky Integration

## Overview
Moirai aims to not only synthesize information but also to facilitate its dissemination. The Social Export functionality allows synthesized Issues and Trends to be shared directly to external social platforms, starting with **Bluesky**.

This document outlines the conceptual approach and architectural design for exporting Moirai data to the AT Protocol.

## Conceptual Framework
Social export is the final step in the "Information -> Action" pipeline. It bridges the gap between Moirai's internal data lake and the public discourse.

Key goals include:
1. **Context Preservation:** Ensuring that exported posts retain links to their original articles or Moirai issues.
2. **Seamless Workflow:** Allowing analysts to share findings with a single click from the UI. (The share action lost its place when the Dashboard was removed in v0.12.0; sharing an article from the Stream page is #379.)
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
In the Stream page's side column, an admin sees **Share to Bluesky** on an article, when the deployment has a Bluesky account (`bluesky_enabled` in `GET /api/auth/config`). It takes two steps: `POST /api/articles/share/preview` proposes a text (written by the model of the `social_export` purpose, in the article's language, with the article's link), and nothing is posted; the reader edits the text, with a count of the characters left, and **Post** sends it to `POST /api/articles/share`, which posts exactly that text. The post is at most 300 characters including the link, which the server appends if the text lacks it. In the post the link is a clickable link. **Cancel** discards the text and sends nothing. Nothing is stored on the article; the answer carries the URL of the post, which the panel shows. The same two steps for an Issue are not built: sharing an Issue still posts without a review.

### The Share Interface
A "Share" button on the Issue and Trend detail views opens an export preview. Users can review the generated text, adjust threading, and confirm the post.

### Automated Digests
Agents can be configured to perform daily or weekly "Trend Digests," selecting the most significant observations and presenting them as a cohesive thread.

## Future Multi-Platform Support
While Bluesky is the initial target due to its open nature (AT Protocol), the architecture is designed to be extensible to other platforms (e.g., Mastodon, LinkedIn) by implementing additional export adapters.
