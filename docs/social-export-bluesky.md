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
We utilize the `atproto` SDK to interact with the Bluesky API. An Issue is shared in two ways: the REST route `POST /api/issues/<id>/share`, and the MCP tool `publish_to_bluesky` (experimental, served since #475). The tool is for admins: an MCP caller who is not an admin is refused. An agent running inside the server has no caller and may call it; it then posts the generated text at once, with no review, unless the agent's config has `require_approval: true`, which holds the call for a human's decision (see [observability-intervention-ui.md](observability-intervention-ui.md)). The chat is not a way in: its model is not given `publish_to_bluesky` (`CHAT_WITHHELD_TOOLS` in `api/chat_routes.py`), and a call of that name is refused there without reaching the MCP server, because the approval gate does not cover the chat and a post is public at once. Until then an admin's chat could post during a conversation without a confirmation, which the owner had accepted on 2026-12-11 and changed on 2026-12-30. The chat drafts instead; see "From the conversation to the post" below. A post that fails is not retried by itself, because the post may have been published before its answer was lost. Both ways post an Issue once: one whose `social_posts.bluesky` is set is refused (the route with 409, the tool with a validation error, both naming the earlier post) and nothing is written or posted (#494; `existing_bluesky_post()` in `api/bluesky_ops.py` is the check). A deliberate second post is not offered; whether it should be is not decided. When the model fails or answers with nothing, nothing is posted either: the route answers 502, the tool an error that is not retried by itself, and the Issue's title and description are not published in place of the model's text (#495). When Bluesky fails, the route also answers 502, but its `error` says that the post may still have been published and that the account should be checked before trying again; the two 502 answers differ only in that message. When the post went out but the Issue could not be updated to record it, the route answers 200 with the post's `uri` and `url` and a `warning` not to post it again, and the tool `partial_success` with the same advice; both log an error with the Issue's id and the post's URI.

### 2. Post Generation Logic
Exporting an Issue involves more than just copying a title. Our agent-powered generation logic:
- Summarizes the core finding.
- Attributes the source articles.
- Handles threading for long-form analyses.
- Formats mentions and hashtags for optimal engagement.

### 3. Security & Credentials
The deployment's account comes from the environment: `BLUESKY_HANDLE` and `BLUESKY_APP_PASSWORD`, from the Secret named in Helm `bluesky.existingSecret` (Docker Compose: the variables of the same names). Until #438 it was on the userspace document. The Secret is the only place the password is kept (owner, 2026-12-11, #483): nothing is stored in CouchDB, and the UI shows and tests the account but does not set it. A signed-in user is told the handle by `GET /api/auth/config` (`bluesky_handle`), so the share can name the account it goes out under, and an admin can test the sign-in in Settings > System Settings > Bluesky (`POST /api/bluesky/account/test`), which shows the account's display name and avatar or why the sign-in failed.

**The account's server (#562).** The sign-in and the post go to the server that hosts the account (its PDS), which is not always bsky.social. `bluesky_service()` in `api/bluesky_ops.py` chooses it: `BLUESKY_PDS_URL` when set (Helm `bluesky.pdsUrl`, or the optional key `BLUESKY_PDS_URL` of the Secret); otherwise the PDS that the handle's DID document names, looked up at each sign-in with a timeout of 5 seconds and used only when it is https; and bsky.social for an account that Bluesky hosts or whose server is not found. Set `BLUESKY_PDS_URL` when the lookup cannot work or should not be used: a PDS reached by an address inside the cluster (plain http is accepted there, since the operator chose it), or a deployment that cannot reach DNS and the PLC directory. The test in Settings says "Signed in at …" when the server is not bsky.social (`service` in the answer). The address of a post is still `https://bsky.app/profile/<handle>/post/<id>`, which works for an account on any server that federates.

## Functional Components

### Sharing an article (#379)
In the Stream page's side column, an admin sees **Share to Bluesky** on an article, when the deployment has a Bluesky account (`bluesky_handle` in `GET /api/auth/config`, which a signed-in caller is told; the dialog names the account). When the model cannot write the text, the proposal is the article's title and the dialog says so. It takes two steps: `POST /api/articles/share/preview` proposes a text (written by the model of the `social_export` purpose, in the article's language), and nothing is posted; the reader edits the text, with a count of the characters left, and **Post** sends it to `POST /api/articles/share`, which posts exactly that text. The article's link goes out beside the text as a link card (`app.bsky.embed.external`: the address, the article's title and the start of its summary as plain text, no picture), so it takes none of the 300 characters and the server adds nothing to the text. Before 2026-12-30 the link was appended to the text and counted, which left 190 characters beside a link of 109. A text that itself holds the link still has it clickable there. **Cancel** discards the text and sends nothing. Nothing is stored on the article; the answer carries the URL of the post, which the panel shows.

### Sharing an Event or a Trend (#474)
The same two steps for an Issue, in the same side column and with the same component (`BlueskyShare.vue`), for an admin when the deployment has its Bluesky account: `POST /api/issues/<id>/share/preview` proposes a text and posts nothing; `POST /api/issues/<id>/share` with `text` posts exactly that text (at most 300 characters). Both routes are admin-only and allow 10 requests a minute.

- **Without `text`** the share route still writes the post with the model and sends it unseen (owner's decision of 2026-12-11): that is the path of a script or another client. The side column always sends the reviewed text.
- **When the model fails** (an error, or an empty answer), the preview says so: `generated` is false, `warning` says why, and the text is the Issue's title and description, for the reader to rewrite or post. A share without `text` posts nothing then and answers 502 (#495). The MCP tool `publish_to_bluesky` posts nothing then either.
- **Once only.** An Issue whose `social_posts.bluesky` is set is refused by both routes with 409 and the URL of the earlier post, and the side column shows that post (#494). `existing_bluesky_post()` in `api/bluesky_ops.py` is the check, for the routes and for the MCP tool. There is no deliberate second post.
- **Text only.** The owner's decision allows a link when an Issue has an address that a reader outside the deployment can open. None has one today: the Stream page opens an Issue (`?open=issue:<id>`) only for a signed-in user, and a public Issue's own page went with #375. So the post carries no link and the column offers none.
- The post's URI is recorded in the Issue's `social_posts.bluesky`. If it could not be recorded, the answer is still a success, with a `warning` not to post it again.

### From the conversation to the post
The side column has the conversation about the subject and the share field in one place, and a text worked out in the conversation can be taken to the field. The chat is told (`BLUESKY_DRAFT_RULES` in `api/chat_routes.py`) to write each draft of a post alone in a fenced code block with no language, without the link and without hashtags; not to state how many characters a draft has, since a model miscounts (in the conversation that prompted this, it was off by up to 12) and the field counts; and to state as fact only what the article or the Issue says, marking the rest as interpretation. `answerParts()` in `ui/src/utils/chatDrafts.ts` finds such blocks in an answer, and `SubjectChat.vue` shows each with a small Bluesky button, "Use as the Bluesky post", when the reader may share (an admin, and the deployment has its account). The button puts the draft in the share field as it is, without asking the server for a proposal, and says where it came from; nothing is posted until **Post**. A code block that names a language is code and gets no button.

### The Share Interface
A "Share" button on the Issue and Trend detail views opens an export preview. Users can review the generated text, adjust threading, and confirm the post.

### Automated Digests
Agents can be configured to perform daily or weekly "Trend Digests," selecting the most significant observations and presenting them as a cohesive thread.

## Future Multi-Platform Support
While Bluesky is the initial target due to its open nature (AT Protocol), the architecture is designed to be extensible to other platforms (e.g., Mastodon, LinkedIn) by implementing additional export adapters.
