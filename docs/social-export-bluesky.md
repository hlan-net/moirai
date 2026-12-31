# Social Export: Bluesky Integration

## Overview
An article of the stream, or an Issue (an Event, a Trend or an Epic), can be posted to **Bluesky** from the deployment's own account. This document describes what the code does; what is only planned is in [Planned](#planned), at the end.

A post is public the moment it is sent, and it cannot be taken back quietly. So the paths that a person uses show the text first, an Issue is posted once unless a person chooses otherwise, and a failure never says that nothing was posted unless that is certain.

## Technical Architecture

### 1. AT Protocol Integration
The `atproto` SDK talks to the account's server. The ways in:

- **The side column of the Stream page**, for an admin: a proposal, a review, then the post. See "Sharing an article" and "Sharing an Event or a Trend" below.
- **The REST routes**, admin-only, 10 requests a minute each: `POST /api/articles/share/preview` and `/api/articles/share`, `POST /api/issues/<id>/share/preview` and `/api/issues/<id>/share`. The side column uses these.
- **The MCP tool `publish_to_bluesky`** (experimental, served since #475), for an Issue. An MCP caller who is not an admin is refused. It posts the model's text at once, with no review.
- **An agent** running inside the server has no caller and may call the tool; the post then goes out unseen unless the agent's config has `require_approval: true`, which holds the call for a human's decision (see [observability-intervention-ui.md](observability-intervention-ui.md)). No logic module in `tasks/agent_logic.py` calls it today.
- **The chat is not a way in**: its model is not given `publish_to_bluesky` (`CHAT_WITHHELD_TOOLS` in `api/chat_routes.py`), and a call of that name is refused there without reaching the MCP server, because the approval gate does not cover the chat and a post is public at once. Until then an admin's chat could post during a conversation without a confirmation, which the owner had accepted on 2026-12-11 and changed on 2026-12-30. The chat drafts instead; see "From the conversation to the post" below.

What holds for an Issue on every way in:

- **Once.** An Issue whose `social_posts.bluesky` is set is refused (the route with 409, the tool with a validation error, both naming the earlier post) and nothing is written or posted (#494; `existing_bluesky_post()` in `api/bluesky_ops.py` is the check). Only a person posts it again, on purpose: see "Posting an Issue again" below.
- **One share at a time** (#506). See "One share of an Issue at a time" below.
- **No text the model did not write, unseen.** When the model fails or answers with nothing, nothing is posted: the route answers 502, the tool an error that is not retried by itself, and the Issue's title and description are not published in place of the model's text (#495).
- **A failed post is not retried by itself**, because the post may have been published before its answer was lost. The route answers 502 with an `error` that says so and that the account should be checked before trying again; the two 502 answers differ only in that message.
- **A post that could not be recorded** on the Issue is still a success: the route answers 200 with the post's `uri` and `url` and a `warning` not to post it again, and the tool `partial_success` with the same advice; both log an error with the Issue's id and the post's URI.

### 2. How a post is written
The model of the `social_export` purpose of the model catalog writes the text (`PURPOSE_SOCIAL_EXPORT`; see [llm-configuration.md](llm-configuration.md)). It writes one post, never a thread.

- **An Issue** (`propose_issue_post_text()` in `api/bluesky_ops.py`): the model is given the Issue's title and description and the titles of up to five of its articles, and asked for one post of at most 300 characters without hashtags. The post carries no link and names no source. A text that is posted unseen is cut at 300 characters; a text shown for review is not cut, so the reader sees all of it.
- **An article** (`propose_article_post_text()`): the model is given the title and the start of the summary, and asked to write in the article's language, without hashtags and without the link, which goes out beside the text as a link card.
- **When the model fails** or answers with nothing, the proposal is the Issue's title and description, or the article's title, marked as not written by the model (`generated: false`). It is shown to a reader, and never posted unseen (#495).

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
- **Once only.** An Issue whose `social_posts.bluesky` is set is refused by both routes with 409 (`reason: "shared"`) and the URL of the earlier post, and the side column shows that post (#494). `existing_bluesky_post()` in `api/bluesky_ops.py` is the check, for the routes and for the MCP tool. See "Posting an Issue again" for the exception.
- **Text only.** The owner's decision allows a link when an Issue has an address that a reader outside the deployment can open. None has one today: the Stream page opens an Issue (`?open=issue:<id>`) only for a signed-in user, and a public Issue's own page went with #375. So the post carries no link and the column offers none.
- The post's URI is recorded in the Issue's `social_posts.bluesky`. If it could not be recorded, the answer is still a success, with a `warning` not to post it again.

### Posting an Issue again (#494)
An Issue may change much after it was shared, so a person may post about it again, by a choice of its own (owner's decision of 2026-12-30). Where the side column says "Already shared", **Post again…** opens the same review; it says that this will be another post and links to the earlier one, and the button is then **Post again**.

- The requests carry `repost_of`, the `uri` of the earlier post from the 409. It is accepted only while that is the Issue's latest post, so a request that is sent twice, or two admins who choose the same, make one post; the other gets 409 with the new one. For an Issue with no recorded post it is refused too (409, `reason: "not_shared"`).
- It needs a reviewed `text`: `repost_of` without it answers 400. `publish_to_bluesky` has no such argument, so an agent on a schedule cannot repeat a post.
- Both posts are kept on the Issue: `social_posts.bluesky` is the latest, and `social_posts.bluesky_earlier` lists the URIs before it, oldest first. Nothing is deleted from Bluesky.
- The rest is as for a first post: one at a time, and an unfinished one is warned about.

### From the conversation to the post
The side column has the conversation about the subject and the share field in one place, and a text worked out in the conversation can be taken to the field. The chat is told (`BLUESKY_DRAFT_RULES` in `api/chat_routes.py`) to write each draft of a post alone in a fenced code block with no language, without the link and without hashtags; not to state how many characters a draft has, since a model miscounts (in the conversation that prompted this, it was off by up to 12) and the field counts; and to state as fact only what the article or the Issue says, marking the rest as interpretation. `answerParts()` in `ui/src/utils/chatDrafts.ts` finds such blocks in an answer, and `SubjectChat.vue` shows each with a small Bluesky button, "Use as the Bluesky post", when the reader may share (an admin, and the deployment has its account). The button puts the draft in the share field as it is, without asking the server for a proposal, and says where it came from; nothing is posted until **Post**. A code block that names a language is code and gets no button.

### One share of an Issue at a time (#506)
Between the check of `social_posts.bluesky` and the record of the post, the model writes the text and Bluesky is asked: seconds to tens of seconds. Two shares of one Issue that overlapped both passed the check and both posted, and the second record replaced the first, so one public post was known to nobody.

A share now **claims** the Issue before the model is asked (`claim_issue_share()` in `api/bluesky_ops.py`, for the route and the MCP tool). The claim is a marker, `social_posts.bluesky_pending` with the time and an id of the share, written with the `_rev` the Issue was read at (`put_couchdb_doc_if_current()` in `api/db.py`). CouchDB accepts one such write; the other share finds the Issue changed, reads it again and sees the claim. What `issue_share_state()` then says:

| The Issue | A share is |
| --- | --- |
| has `social_posts.bluesky`, and the request does not name it in `repost_of` | refused, with the earlier post (`reason: "shared"`) |
| has a claim younger than 10 minutes (see below) | refused: another share is under way (`reason: "in_progress"`; 409 from the routes, the preview too, a validation error from the tool) |
| has a claim older than that | **unfinished**, below |
| has none of these | claimed and posted |

How a claim ends:

- **The post is recorded**: the record replaces the claim (`record_issue_share()`).
- **Nothing was posted, for certain**: the model wrote no text, or Bluesky refused the request (a failed sign-in, a bad request, a rate limit; `post_was_refused()` tells by the type of the error). The claim is taken back and the Issue can be shared again at once.
- **Otherwise the claim stays**: the post failed in a way that does not say whether it went out (a timeout, a lost connection, an error of the server), or it went out and could not be recorded, or the process died. After 10 minutes, or twice the API's request limit (`GUNICORN_TIMEOUT`, 300 s by default) when that is longer, the share reads as unfinished.

A share can still be slower than that, since a call of the MCP tool has no limit. So a share **renews its claim right before it posts** (`renew_issue_share()`), and does not post when another share has taken the Issue over. Releasing the claim and recording the post check the same thing by the id, so a late share never removes the claim of another or overwrites its post.

**An unfinished share** may have posted, so nothing shares that Issue unseen any more: `publish_to_bluesky` and the share route without `text` are refused (`reason: "unfinished"`) and say to check the account. A person can still share it, so that a crashed share does not keep the Issue forever: the preview answers with `unfinished: true` and a `warning` that the post may be out, the side column shows it above the text, and a share with a reviewed `text` and `after_unfinished: true` takes the claim over and posts. A `text` alone is refused with 409 and the same warning: a text from the conversation goes to the field without a preview, so its reader is told when they press **Post**, and the next press posts.

When the claim itself cannot be written (CouchDB is down), nothing is posted: the route answers 503.

## Planned
None of this exists; it is listed so that it is not taken for described behaviour.

- **A link in the post of an Issue.** The owner's decision allows one when an Issue has an address that a reader outside the deployment can open; none has one today (see "Text only" above).
- **Threads and digests.** A post is one post of 300 characters. Nothing writes a thread, and no agent posts a daily or weekly digest of Trends.
- **Mentions, hashtags and attribution of sources** in the text. The model is asked for none.
- **Other platforms.** `platform` in the requests accepts only `bluesky` (`SocialPlatform` in `api/validation.py`).
