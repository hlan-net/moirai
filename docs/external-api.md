# External REST API Documentation

## Stability in 1.0

From 1.0.0 the interfaces below marked **stable** are kept compatible: a stable route or tool changes only in a backwards-compatible way until 2.0. **Experimental** interfaces are kept and work, but they are outside that promise and may change or go in any release. Decided in #425.

### REST API (port 8088)

| State | Routes |
|---|---|
| Stable | `GET /api/stream.rss`, `GET /api/articles/search` |
| Stable | `GET`, `POST /api/feeds`; `PUT`, `DELETE /api/feeds/<id>`; `POST /api/feeds/bulk`; `POST /api/feeds/refresh` |
| Stable | `GET /api/issues/<id>` |
| Stable | `POST /api/chat`; `GET`, `POST /api/chat/history`; `PUT /api/chat/history/<id>` (the conversation of the side column) |
| Stable | `POST /api/auth/login`, `POST /api/auth/register`, `POST /api/auth/login/github`, `GET /api/auth/config`, `GET /api/auth/me`, `PUT /api/auth/me/settings`. Unless the deployment sets `ALLOW_REGISTRATION=true`, `/register` answers 403, and so does `/login/github` for a GitHub user without an account; `GET /api/auth/config` reports it as `allow_registration`. To a signed-in caller `GET /api/auth/config` also names `bluesky_handle`, the handle of the deployment's Bluesky account (empty when sharing is off); an anonymous caller is not told it (#483) |
| Stable | `GET`, `PUT /api/config`; `GET`, `PUT`, `DELETE /api/llm/catalog`; `GET /api/llm/providers`; `GET /api/models`; `GET /api/scheduler/logs` |
| Stable | `GET /api/health`, `GET /metrics` |
| Experimental | `/api/agents` (all methods) |
| Experimental | `/api/sessions`, `/api/sessions/*`, `/api/approvals/*` |
| Experimental | `GET /api/mythology` |
| Experimental | `/mcp/articles`, `/mcp/events`, `/mcp/trends` (described below) |
| Experimental | Writing Issues: `POST /api/issues`, `PATCH`, `DELETE /api/issues/<id>`, `DELETE /api/issues/<id>/members`; and `GET /api/issues`, `GET /api/issues/search` |
| Experimental | The History (#532): `GET /api/history` (signed in; `since`, `until` as ISO 8601 times, `limit` up to 500, default 100, `order=asc` for the oldest first, `include_recurring=true` for the entries about the feasts of every year too, which are marked `recurring` with the words found and left out otherwise; answers `{"entries": [...]}`, newest first; 400 for a time or limit that cannot be read, 503 when the database cannot) |
| Experimental | Bluesky account (admin only, #483): `POST /api/bluesky/account/test` signs in with the deployment's credentials and answers with the account as Bluesky sees it (`handle`, `display_name`, `avatar`, `did`) and `service`, the address of the server the sign-in went to (#562: `BLUESKY_PDS_URL`, else the PDS of the handle's DID document, else `https://bsky.social`); 400 without credentials; 502 when the sign-in fails, never the password, with `reason` `credentials`, `rate_limited` (by Bluesky), `unreachable` or `failed`; 3 per minute, 20 per hour for all callers together (counted in Redis across processes and replicas when `REDIS_HOST` is set, as by the Helm chart; per API process without it) |
| Experimental | Sharing an article (admin only, #379): `POST /api/articles/share/preview` proposes a post and posts nothing (`{platform, link}` gives `{text, link, max_chars, generated}`; `generated` is false, with a `warning`, when the model did not write the text and it is the article's title, or empty when there is no title either; the text does not hold the link); `POST /api/articles/share` posts exactly the text it is given (`{platform, link, text}`, at most 300 characters; the link is not added to the text and not counted, it goes out as a link card beside it; gives `{status, uri, url}`). The article is named by its `link`, as the stream knows it, not by a path id. 400 without the Bluesky credentials, for an empty link or for a text that does not fit, 404 for an unknown link, 502 when Bluesky fails, with an `error` that says the post may still have been published |
| Experimental | Sharing an Issue (admin only, #474): `POST /api/issues/<id>/share/preview` proposes a post and posts nothing (`{platform}` gives `{text, generated, max_chars}`, and `warning` when `generated` is false: the model failed and the text is the Issue's title and description); `POST /api/issues/<id>/share` posts exactly the text it is given (`{platform, text}`, at most 300 characters, text only) or, without `text`, the model's text unseen, and records the post in the Issue's `social_posts` (gives `{status, uri, url}`, with `warning` ("Do not post it again") when the post went out but could not be recorded on the Issue). 400 without the Bluesky credentials or for an empty or oversize text, 404 for an unknown Issue, 409 with `reason`: `shared` and `{uri, url}` of the earlier post when the Issue was already shared (both routes take `repost_of`, that `uri`, to post it again on purpose; the share then needs `text`, else 400, and the earlier URI is kept in `social_posts.bluesky_earlier`, #494), `not_shared` when `repost_of` is given for an Issue with no recorded post, `in_progress` when another share of it is under way (the preview too), or `unfinished` when an earlier share did not finish and the request does not say `after_unfinished: true` with a reviewed `text` (its post may be out; the preview then answers 200 with `unfinished: true` and a `warning`, and a share with both goes through, #506), 503 when the Issue could not be claimed (nothing is posted), 502 when Bluesky fails, with an `error` that says the post may still have been published and the account should be checked before trying again, and 502 when, without `text`, the model cannot write the post (nothing is posted then) |
| Experimental | `GET /api/articles`, `GET /api/articles/recent`, `DELETE /api/articles/<id>`, `POST /api/feeds/refresh/<url>`, `GET /api/stats`, `GET`, `DELETE /api/chat/history/<id>`, `GET /api/chat/history/<id>/export` |

**Events of the grouping in the stream and on the Issue.** In `/api/stream.rss` an article's `<category domain="event">` carries, for an Event that the event grouping made, `moirai:origin="event_group"`, `moirai:sources` (how many publishers report it) and `moirai:languages` (in how many languages its articles are; absent for an Event stored before the grouping kept the list). On the Issue (`GET /api/issues/<id>`) the grouping's data is under `event`; `event.languages` is the sorted list of the language codes of its articles, without those whose language could not be told. `event.articles` names each article by `id`, `link`, `title` (absent when it was not known), `published` and `publisher`, and an article that repeats another publisher's text also by `copy_of`, the `id` of the article it repeats (such a copy is not counted in `moirai:sources`); an Event whose articles have expired carries `event.archived_at` and is kept for `EVENT_ARCHIVE_DAYS` after its last article (#532).

**The history of an Issue (#532).** `history` on an Issue is a list, oldest first, of what happened to it: each entry has `at` (ISO time) and `what`: `created`, `merged` (`from`: the id of the Issue that went into this one), `merged_into` (`into`), `archived`, `title`, `kind`, `status` or `public` (`from`, `to`), `issue_added` or `issue_removed` (`issue`). It only grows, up to 500 entries. An Issue stored before 1.0 has none until it is next changed. Experimental with the rest of the Issue routes.

**The History (#532).** `GET /api/history` answers with entries of the `history` database, which only grows: `_id` (the time, then a random part, so the ids sort by time), `at`, `what`, `subject` (`{type: "issue", id, kind, title}`, with `origin` for an Event of the grouping) and, when there is something to point at, `refs`: articles as `{type: "article", id: <link>, title, publisher, published}` (the last three when known) and Issues as `{type: "issue", id, kind, title}` (kind and title as they were when the entry was written; the id alone when the Issue could not be read). `by` says who did it: `source` is `event_grouping`, `cleanup`, `mcp` or `api`, with `user` when one is known. The `deleted` entry of an Event of the grouping carries, under `event`, its `centroid`, `embedding_model`, `first_published`, `last_published` and `languages`. `what` is one of the names of an Issue's own `history`, with their fields (`from`, `to`, `into`, `issue`), or `articles_added`, `articles_removed`, or `deleted` with a `reason` (`expired`, `orphaned`, `stale`, `deleted`, or `merged` with `into`, the Issue its group went into). What an entry refers to may no longer exist. An Event of the grouping has entries only once it is reported in two languages or by three publishers (or somebody changed it); its `created` entry then stands at the time the Event was made, with `recorded_at` saying when it was written, and `created` and `articles_added` carry the `languages` and `publishers` of the Event at that moment.

### MCP tools (port 8090)

| State | Tools |
|---|---|
| Stable | Feeds: `add_feed`, `list_feeds`, `delete_feed`, `read_feed`, `update_feed_category` |
| Stable | Issues: `create_issue`, `update_issue`, `close_issue`, `list_issues`, `read_issue`, `delete_issue`, `search_issues` |
| Stable | Articles: `search_articles`, `get_recent_articles` |
| Stable | Staleness: `mark_entity_stale`, `delete_stale_entities` |
| Stable | Annotations: `reannotate_article`, `list_unannotated_articles`, `get_annotation_stats` |
| Experimental | Users: `list_users`, `add_user`, `delete_user`, `update_user_role` |
| Experimental | Agents: `add_agent_config`, `get_agent_config`, `list_agent_configs`, `update_agent_config`, `delete_agent_config` |
| Experimental | Sharing: `publish_to_bluesky` (admin only; posts in public from the deployment's account, without review; not given to the chat's model, which drafts a text for the reader to post instead; an Issue already shared is refused with a validation error naming its post, as is one that another share is posting or whose earlier share did not finish (`data.reason`: `in_progress`, `unfinished`; #506), and when the model cannot write the post nothing is posted and the error is not retryable) |
| Removed in 1.0 | The Event and Trend aliases (`add_event`, `list_events`, `read_event`, `get_event`, `update_event`, `delete_event`, the same six for trends, `search_events`, `search_trends`) and the previous names `forge_issue`, `measure_issue`, `seal_issue`. Use the Issue tools with `kind` |

An experimental MCP tool says so in the first sentence of its description, which is what a client and the model see in the tool list.

## The `/mcp` routes

These routes are **experimental** (see above).

This part describes the **REST API endpoints** served by the Flask backend (Port 8088) under the `/mcp` prefix.

**This is NOT the Model Context Protocol (MCP) Server.**
The actual MCP Server runs on Port 8090 via SSE (Server-Sent Events) and is designed for direct connection with MCP clients (like Claude Desktop or the Moirai Chat Agent).

These REST endpoints are provided for external non-MCP services or legacy integrations that need to access the data via standard HTTP methods.

### Authentication

Every `/mcp` endpoint requires admin credentials: a JWT of an admin user in `Authorization: Bearer <token>` (from `POST /api/auth/login`) or HTTP Basic with the admin credentials. Requests without credentials get `401`, and non-admin users get `403`. The endpoints write Issues without the checks of the MCP Issue tools, which is why they are admin-only. The Helm chart's nginx forwards only `/api` to the backend, so these endpoints are reachable only inside the cluster.

### Endpoints

### Articles

#### Retrieve Articles

-   **Method:** `GET`
-   **Path:** `/mcp/articles`
-   **Description:** Retrieves the newest articles, newest first. Rate-limited to 30 requests per minute.
-   **Query Parameters:**
    -   `since`: (Optional) An ISO 8601 timestamp; only articles published at or after it. A timestamp without an offset is read as UTC.
    -   `limit`: (Optional) Number of articles, 1–1000. Default 100.
-   **Example Response:**
    ```json
    [
        {
            "_id": "d1a2b3c4...",
            "title": "Example Article Title",
            "link": "http://example.com/article",
            "description": "This is an example article.",
            "published": "2025-12-19T12:00:00Z",
            "feed_url": "http://example.com/rss"
        }
    ]
    ```

### Events

#### Create Event

-   **Method:** `POST`
-   **Path:** `/mcp/events`
-   **Description:** Creates a new event and links it to one or more articles.
-   **Example Request:**
    ```json
    {
        "name": "New AI Breakthrough",
        "description": "A new AI model has been announced.",
        "article_ids": ["d1a2b3c4...", "e5f6g7h8..."]
    }
    ```
-   **Example Response:**
    ```json
    {
        "status": "success",
        "event_id": "i9j0k1l2..."
    }
    ```

#### List Events

-   **Method:** `GET`
-   **Path:** `/mcp/events`
-   **Description:** Retrieves a list of events.
-   **Example Response:**
    ```json
    [
        {
            "_id": "i9j0k1l2...",
            "name": "New AI Breakthrough",
            "description": "A new AI model has been announced.",
            "article_ids": ["d1a2b3c4...", "e5f6g7h8..."]
        }
    ]
    ```

#### Get Event

-   **Method:** `GET`
-   **Path:** `/mcp/events/<event_id>`
-   **Description:** Retrieves a single event by its ID.
-   **Query Parameters:**
    -   `include_articles`: (Optional) A boolean to indicate whether to include the full article objects in the response.
-   **Example Response:**
    ```json
    {
        "_id": "i9j0k1l2...",
        "name": "New AI Breakthrough",
        "description": "A new AI model has been announced.",
        "article_ids": ["d1a2b3c4...", "e5f6g7h8..."]
    }
    ```

### Trends

#### Create Trend

-   **Method:** `POST`
-   **Path:** `/mcp/trends`
-   **Description:** Creates a new trend and links it to one or more events.
-   **Example Request:**
    ```json
    {
        "name": "Rise of Generative AI",
        "description": "A growing trend of new generative AI models being released.",
        "event_ids": ["i9j0k1l2...", "m3n4o5p6..."]
    }
    ```
-   **Example Response:**
    ```json
    {
        "status": "success",
        "trend_id": "q7r8s9t0..."
    }
    ```

#### List Trends

-   **Method:** `GET`
-   **Path:** `/mcp/trends`
-   **Description:** Retrieves a list of trends.
-   **Example Response:**
    ```json
    [
        {
            "_id": "q7r8s9t0...",
            "name": "Rise of Generative AI",
            "description": "A growing trend of new generative AI models being released.",
            "event_ids": ["i9j0k1l2...", "m3n4o5p6..."]
        }
    ]
    ```

#### Get Trend

-   **Method:** `GET`
-   **Path:** `/mcp/trends/<trend_id>`
-   **Description:** Retrieves a single trend by its ID.
-   **Query Parameters:**
    -   `include_events`: (Optional) A boolean to indicate whether to include the full event objects in the response.
    -   `include_articles`: (Optional) A boolean to indicate whether to include the full article objects linked to the events.
-   **Example Response:**
    ```json
    {
        "_id": "q7r8s9t0...",
        "name": "Rise of Generative AI",
        "description": "A growing trend of new generative AI models being released.",
        "event_ids": ["i9j0k1l2...", "m3n4o5p6..."]
    }
    ```
