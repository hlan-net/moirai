# Changelog

Notable design decisions and significant changes to the Moirai project, in reverse chronological order. This is a high-level log — not a commit-by-commit history. See git log for fine-grained detail.

---

## Unreleased

### Stream: conversations stay open beside each other
Opening another article, Event or Trend while a side column was open replaced it: the conversation in it went away, and with it a message being written. Now the new subject opens in a column of its own beside the ones already open, and a column closes only when the reader closes it (its ×, or Escape with the focus in it).

- The address names every open subject (`?open=…&open=…`), so a reload or a shared link opens the same columns; an address with one subject is as before. Back takes away the column opened last.
- A subject that is already open is not opened twice: its column comes into view and gets the focus.
- Each column holds its own conversation: an answer still on its way arrives in the column it was asked in.
- No column is cut off. The columns share the room beside the stream, which keeps the width its header needs while they can be narrower; the ones that do not fit, those used longest ago, fold to narrow tabs that name them top to bottom, each where its column stands. A tab opens its column as it was left, and another folds in its turn. A stream made narrow has its header on two lines.
- At most 12 columns are open: an address is something anyone can write, and one naming hundreds of subjects would make as many columns and requests. A subject opened past that takes the place of the one opened first.
- Escape closes a column only with the focus in it; before, it closed the column from anywhere on the page.
- On a narrow screen one column covers the stream, as before. A row above it, drawn as the tabs of Settings, has **‹ Stream**, which shows the stream without closing anything (a button on the stream leads back), and names the open conversations when there are several.

### Chat: a search for a rare word finds its articles again (#387)
The MCP tool `search_articles` still searched the way the Stream's search did before #387: a pattern over whole documents, with the database helper's 10 seconds and three attempts. In production (1.1.1, 34 483 articles) a search for a rare word needed 11 to 14 seconds, so each of the three attempts was cut off before its answer, the scan ran three times, and after 33 seconds the chat's model was told only that the search had failed. Nothing was logged.

- The tool now searches as `GET /api/articles/search` does: the selector reads only the fields of the search index (`idx_search_text`), so CouchDB answers from the index and loads no document, and the matches are then read by id, without their bodies. One attempt, with 30 seconds to finish.
- It searches `title`, `summary` and `content`. It used to name `description`, a field that articles do not have, so a word that stood only in the summary was not found.
- The results are always newest first; until now only a search with a date range was sorted.
- A search that is cut off answers that it took too long, which is not "nothing matches", and is not marked as worth trying again. That and a failed database request are logged by the MCP server.
- Not changed: a search still reads the whole index. How long that takes with the articles of production is not measured here.

---

## [v1.1.1] — 2026-12-31

### Upgrading to v1.1.1
A patch release: fixes for what 1.1.0 showed in production, and the Bluesky share made usable before it is turned on. No database is new, and the upgrade command of `docs/releasing.md` (step 6) works as it is.

- **CouchDB builds one index again at the first start.** The `members` view of `issues` changed (#558), so the first reads of it after the upgrade wait for the index.
- **The nginx pod is replaced by the upgrade** (#550): its config changed, and a checksum on the pod rolls it. Nothing is restarted by hand.
- **One Helm value is new and optional**: `bluesky.pdsUrl`, for a Bluesky account on a self-hosted PDS (#562). It is empty by default, and an upgrade with `--reuse-values` that does not set it behaves as empty: the server is looked up from the handle.
- **Articles stored before are kept as they are** (#559): an article of an earlier release is found under its old name, so nothing is stored again. The copies already stored leave with the article limit.
- **The chat can no longer post to Bluesky by itself**: it writes drafts, and a person posts one from the share field. `publish_to_bluesky` is unchanged for MCP clients and agents.
- **`POST /api/articles/share` no longer appends the link to the text** (experimental route): the link goes out as a link card.
- Rollback to 1.1.0 needs nothing undone. 1.1.0 names an article by title, link and feed, so it may store once more an article that 1.1.1 stored under its feed's id; it does not read the fields this release adds (`guid`, `copy_of`, `social_posts.bluesky_pending`, `social_posts.bluesky_earlier`).

### Bluesky: an Issue can be posted again on purpose (#494)
An Issue that was shared could not be shared again, also when it had changed much since. The side column's "Already shared" now has **Post again…**: the same review, which says that this is another post and links to the earlier one.

- The preview and share routes take `repost_of`, the URI of the Issue's latest post. A request that names an older one is refused with 409, so the same request sent twice posts once. The share needs a reviewed `text` with it.
- Both posts are kept: the latest in `social_posts.bluesky`, as before, and those before it in `social_posts.bluesky_earlier`.
- `publish_to_bluesky`, a share without `text` and a plain **Share to Bluesky** still post an Issue once.

### Helm: a chat turn longer than a minute is no longer cut off (#550)
A chat answer that calls tools is sent only when it is done, and in production one took 62 seconds: the chart's front proxy answered `504 Gateway Time-out` at 60, two seconds before the API finished. `ui/nginx.conf` (docker-compose) had been given longer limits; the chart's nginx had not, and ran on nginx's default.

- `location /api` in `helm/templates/nginx-configmap.yaml` has the same limits as `ui/nginx.conf`: 300 s to read and to send, 30 s to connect, within the API's `GUNICORN_TIMEOUT` (300 s). `tests/test_helm_chart.py` holds the two files together.
- The nginx pod is replaced when its config changes (a checksum of the ConfigMap on the pod), so the upgrade takes effect without a restart by hand; nginx reads the file only when it starts.
- The 33 seconds that `search_articles` took of that turn are #387, not changed here.

### Bluesky: two shares of one Issue at the same time post once (#506)
Sharing an Issue checked whether it was shared, asked the model for the text, posted, and then recorded the post. Two shares that overlapped (an agent and an admin, or a client that retried) both passed the check and both posted; the second record replaced the first, and one public post was known to nobody. The same gap let an Issue be posted again when the post had gone out but could not be recorded.

- A share claims its Issue before the model is asked: a marker in `social_posts` (`bluesky_pending`) written with the revision the Issue was read at, which CouchDB accepts from one of them only. A share checks that the claim is still its own before it posts and before it records the post. The other is refused: the routes answer 409 with `reason: "in_progress"`, the tool a validation error. The 409 of an Issue shared before now has `reason: "shared"`.
- The claim is taken back when it is certain that nothing was posted (the model wrote nothing, or Bluesky refused the sign-in or the request), so a wrong app password does not hold the Issue.
- When the post may be out (a timeout, or a post that could not be recorded), the claim stays. After 10 minutes the share counts as unfinished: `publish_to_bluesky` and a share without `text` are refused and say to check the account, the preview warns the reader, and a share with a reviewed text and `after_unfinished: true` goes through. A text taken from the conversation has had no preview, so its reader is warned when they press **Post**, and nothing is posted until they press it again. A crashed share does not keep the Issue forever, and nothing repeats a post unseen.
- An Issue that carries such a marker from an unfinished share needs nothing done to it. `docs/social-export-bluesky.md` describes the states, and was rewritten to say only what the code does (#496): the sections on threads, digests, hashtags and a share button on detail views described things that do not exist and are now under "Planned".

### Bluesky: the paragraphs of a link card's description are kept apart
A feed's summary may be HTML, and the card's description is its text without the tags. Paragraphs that followed each other without a space in between were joined ("AB" from `<p>A</p><p>B</p>`); they now have a space between them. Tags inside a word are still removed without one.

### Bluesky: a post worked out in the chat goes to the share field
A reader who refined a post in the side column's conversation had to copy it by hand, and the share field wrote a proposal of its own, knowing nothing of the conversation.

- A draft in an answer has a small Bluesky button, "Use as the Bluesky post", for a reader who may share (an admin, when the deployment has its account). It puts the draft in the share field as it is; nothing is posted until **Post**. A draft is a code block with no language: the chat is now told to write each draft alone in one, without the link.
- **The chat can no longer post.** Its model is not given the MCP tool `publish_to_bluesky`, and a call of that name is refused before it reaches the MCP server. The tool posts at once, in public, a text nobody has seen, and the chat has no approval step; until now an admin's chat could call it (accepted by the owner on 2026-12-11, changed on 2026-12-30). The tool itself is unchanged for MCP clients and agents.
- The chat no longer states how many characters a draft has (in the conversation that prompted this its counts were off by up to 12); the share field counts. It is also told to state as fact only what the article or the Issue says and to mark the rest as interpretation.

### Bluesky: an article's link is a card, and the text has all 300 characters
The link was appended to the text and counted: beside a link of 109 characters the text had 190. The link now goes out as a link card beside the text (the address, the article's title and the start of its summary; no picture), and `POST /api/articles/share` adds nothing to the text it is given. The preview's `text` no longer ends with the link, and a long link no longer leaves the proposal empty. A client that relied on the link being appended to the text should stop doing so; the routes are experimental.

### Bluesky: an account on a self-hosted PDS can sign in and post (#562)
The sign-in went to bsky.social whatever the account, so an account hosted elsewhere was refused. It now goes to the account's own server: `BLUESKY_PDS_URL` when set (Helm `bluesky.pdsUrl`, or the optional key of that name in the Secret of `bluesky.existingSecret`; Docker Compose passes the variable), otherwise the PDS that the handle's DID document names (looked up at each sign-in, 5 seconds at most, https only), and bsky.social for an account that Bluesky hosts or whose server is not found. Set the address when the PDS is reached by one of its own, such as a Service in the same cluster. "Test sign-in" in Settings says which server it signed in at when that is not bsky.social (`service` in the answer of `POST /api/bluesky/account/test`).

### Chat: a conversation can be copied, with what it was about
A conversation of the side column could only be taken elsewhere by selecting the page's text, which loses what it was about and what answered.

- After the last message there is a small copy icon ("Copy conversation"): the whole conversation goes to the clipboard as Markdown. Before the messages it says what the subject is (an article's source, time, link and its Events and Trends; an Issue's id, kind, status and members), when the conversation began and was copied, its id in the chat history, the page's address and the UI's version. Each answer is followed by the rows its "i" shows (model, provider, endpoint, catalog entry, model calls, tokens, time; `answerDetails()` in `ui/src/utils/conversationExport.ts` gives both) and the tools it called.
- A message is stored with the time it was sent or answered (`at`), so the copy can say when. Messages stored before this have no time.
- UI only: nothing is added to the API.

### About: the copied details name the deployment
"Copy details" on the About tab of Settings copied the versions without saying where they were read. The copied text now has the address of the deployment (the origin of the page, such as `https://moirai.example.org`) on its second line. The page itself shows what it did.

### One article is stored once
An article's document was named by its title, its link and the address of its feed together, so a change in any of them made a second article. In production (1.0.1) 8 668 of 35 033 articles (24.7 %) repeated a link already stored, and nearly all of them had been annotated again: 5 668 after an edited headline, the rest because The Guardian's feeds carry the same articles.

- An article is now named by the id its feed gives the entry (RSS `<guid>`, Atom `<id>`), within its site (`article_id()` in `tasks/article_processor.py`; the article keeps it as `guid`). A publisher keeps that id when it edits a headline and gives the same one in each of its feeds, so neither makes a second article. Entries that share a link but are separate keep ids of their own and stay apart: in the feeds of the deployment, kernel.org's releases (nine entries, one link) and six entries of the BBC's.
- 69 of the 70 feeds give every entry an id, and none repeats one within a feed. An entry without an id is named as before.
- The first version of an article is the one kept: a later headline does not replace it. An article carried by several feeds belongs to the feed it was first read from (`feed_url`, and the section a feed's category gives).
- An article stored by an earlier release is found under its old name, so the upgrade stores nothing again. The copies already stored are not removed; they leave with the article limit (`ARTICLE_EXPIRATION_DAYS`).

### Event groups: one text on several sites is one source
Papers of one owner publish each other's articles (Helsingin Sanomat and Aamulehti, for one), and many papers publish a news agency's article as it is. The grouping counted publishers by the domain of the link, so one article on two sites became an Event "reported by 2 sources", as weighty as an event two newsrooms wrote about. In production (1.0.1) at least 7 of 2 079 automatic Events rested on one text alone, and 11 showed more sources than they had texts.

- An article that repeats an earlier article of another publisher in its group is a copy: the weighted words of title and summary are at least 0.80 alike (`SAME_TEXT_WORDS` in `tasks/event_groups.py`; a text of fewer than eight weighted words is not judged). A copy stays in the group and in the Event, but its publisher is not counted for it: a group needs two publishers that each wrote a text of their own to become an Event.
- The Event marks a copy in `event.articles` with `copy_of`, the id of the article it repeats, and the count of sources (the Stream's flag, the side column, the chat) leaves copies out. The `members` view of `issues` changed, so CouchDB builds its index again at the first start.
- Events stored before this keep their count until the grouping next writes them. The threshold was set on examples, not measured on the production articles.

---

## [v1.1.0] — 2026-12-30

### Upgrading to v1.1.0
A minor release: sharing to Bluesky from the Stream page, a Trend's timeline in the side column, and fixes for what 1.0.1 showed in production. No Helm value is added or removed, no database or index is new, and the upgrade command of `docs/releasing.md` (step 6) works as it is.

- **Sharing to Bluesky stays off until the deployment has its account.** `bluesky.existingSecret` is empty by default, and `--reuse-values` keeps it so. To turn it on, make a Secret with the keys `BLUESKY_HANDLE` and `BLUESKY_APP_PASSWORD` (an app password of the account) and add `--set bluesky.existingSecret=<its name>` to the upgrade; then Settings → System → Bluesky → "Test sign-in". The share shows to a signed-in admin only. The proposed text is written by the model that the model catalog gives the `social_export` purpose; when that model fails, the proposal is the title and says so.
- **`POST /api/issues/<id>/share` is admin-only now** (experimental route). A signed-in user who is not an admin gets 403.
- **Trends are folded once.** With event groups and Trends on, the first linking after the upgrade folds the Trends that are another Trend again; each folded Trend is deleted, with a `deleted` entry (reason `folded`) in the History. A Trend that a person changed is not touched.
- **After the deploy:** the worker logs `Linked the Events: N Trend(s) made, N changed, N Event(s) joined, N Trend(s) folded into another` after a grouping, and no longer `last_seq not saved: {"ok":true,...}`. A Trend opened in the side column of the Stream page lists its Events as a timeline. A new answer in the side column's conversation has an "i" that names its model.
- **Rolling back** to 1.0.1 needs nothing: folded Trends stay folded (the linking of 1.0.1 may make such Trends again), a post already sent stays on Bluesky and in the Issue's `social_posts`, and the model details stored with a chat message are ignored.

### Chat: an answer says what answered it
A conversation in the side column did not say which model it was held with.

- `POST /api/chat` answers with `llm`: the `provider`, the `model` asked for, the `served_model` when the backend names another one (a proxy such as AISA may), the `endpoint` (without a name or password), the `catalog_entry` when the model catalog chose it, and the `llm_turns`, `prompt_tokens` and `completion_tokens` of the answer when the backend reports them. No key is in it.
- In the side column an answer has a small "i" beside "Moirai" that opens these, with the time the answer took. Nothing else of the conversation changes. The details are stored with the message, so a conversation opened again still tells them; answers stored before this have no "i".
- The stored conversation names the provider and model of its latest answer, which its export shows.

### Stream: a Trend's timeline in the side column (#393)
The linking has made Trends since 1.0.1, and the side column named a Trend's Events as a row of buttons, in no order and with no dates.

- A Trend whose Events say when they were reported shows them as a timeline, newest first: the day, the title, and by how many publishers and in how many languages each was reported. An Event whose articles have expired says so; one that no longer exists is listed as the Trend remembers it, and does not open.
- A Trend of the linking says that it was linked automatically, with the number of its Events and the days they span.
- An Event names the Trends that hold it ("In"), and each opens in the same column.
- `GET /api/issues/<id>?expand=issues` carries what this needs: `first_published`, `last_published`, `sources`, `languages` and `archived` on a nested Event of the grouping, `gone` entries for Events that only the Trend remembers, and `parent_issues`, the Issues that hold this one (from the members view; empty when it cannot answer).
### Stream on a phone: the dots keep their size, and a tap opens their details
On a phone a logged-in user's Trend dot was 40 px across and the Event's numbered flag 40 px high, beside annotation dots of 16 px: both are buttons there, and `style.css` gives every button a 40 px minimum below 768 px. The details of a row's dots (priority, sentiment, Events, Trends, topics) opened on hover or keyboard focus only, which a touch screen does not have.

- The dot buttons are exempt from the minimum; a wider hit area stays around them. The row's text, dots and the Discuss button sit on one middle line.
- A tap on a row's dots, any of them, opens the details and keeps them open until a tap elsewhere, a scroll or Escape. There the Events and Trends are buttons that open them in the side column (for a logged-in user). With a mouse nothing changes: hover shows the details, a click on an Event or Trend dot opens it.

### A place in a changes feed that CouchDB saved with 202 is no longer logged as an error
The four listeners of a changes feed (enrichment, annotation, event groups, the agent orchestrator) took only 200 and 201 as a saved place (`config/*_last_seq`). A CouchDB cluster answers 202 when a write is stored before every node the quorum asks for has confirmed it, as can happen while its pods restart, and the listeners logged that as a failure (`EventGroupWorker: last_seq not saved: {"ok":true,...}`) though the place was saved. 202 now counts as saved (`COUCHDB_WRITE_OK` in `api/db_constants.py`), and the event group worker's message names the status. Other writes that take only 200 and 201 are unchanged.

### Trends: one subject is not stored twice (#393)
Read from the first run on real articles (production, 1.0.1: 54 Trends of 210 Events): one subject was stored as two Trends of the same fifteen Events, and another as Trends of 25 and 24 Events with 21 in common. Two Trends can begin in one run from different pairs of Events and then grow into the same Events.

- A Trend of the linking is folded into another when at least 80 % of its Events are in the other and it has at least 80 % of the other's size. The other takes the Events it lacked, so nothing is lost; the folded Trend is deleted, with an entry in the History (`deleted`, reason `folded`, `into`). The first run after the upgrade folds the stored ones.
- A small Trend inside a large one stays: it is a part of the subject seen by itself, which is what overlapping Trends are for.
- A Trend that a person changed (title, description, kind, status, `public`, members) is never folded; a copy of it that the linking made is.
- The log line of a run also says how many Trends were folded.

### Stream: share an Event or a Trend to Bluesky, reviewed before posting (#474)
An admin can share an Event or a Trend from the Stream page's side column, in the two steps of the article share: **Share to Bluesky** shows the proposed post in a text field, and only **Post** sends it, exactly as edited; **Cancel** sends nothing, and opening another subject discards the text. The same component serves both (`ArticleShare.vue` became `BlueskyShare.vue`). The post is text only, since an Issue has no address a reader outside the deployment can open, and it is still recorded in the Issue's `social_posts`.

The new experimental route `POST /api/issues/<id>/share/preview` proposes the text and posts nothing; `POST /api/issues/<id>/share` posts the `text` it is given. **Both are admin-only now**: the share route was open to any signed-in user. Without `text` the share route still writes the post and sends it unseen (owner's decision). The guards of #494 and #495 hold for both: an Issue already shared is refused with 409, and the side column then shows the earlier post; a text the model did not write is never posted unseen, so the preview marks it (`generated: false`, with a `warning` that the dialog shows) and a share without `text` answers 502 and posts nothing. A post that went out but could not be recorded on the Issue is shown as shared with the warning not to post it again, and a stored `social_posts` that is not an object no longer fails the record after the post is out. The dialog names the account the post goes out under. The MCP tool `publish_to_bluesky` is unchanged.

### Stream: share an article to Bluesky, reviewed before posting (#379)
An admin can share an article from the Stream page's side column. **Share to Bluesky** asks the server for a proposed post (the model writes it in the article's language, with the article's link), shows it in a text field with a count of the characters left, and posts only when the reader presses **Post**; **Cancel** sends nothing. What is posted is exactly the text in the field: the server posts the text it is given, never one the reader has not seen. The post is at most 300 characters including the link, which the server appends if the text lacks it, and the link is posted as a clickable link. The count is of what the server will post: a text without the link is counted with the link and the line break the server adds. The dialog names the account the post goes out under. The action shows only to a signed-in admin and only when the deployment has its Bluesky account, which the UI reads from `bluesky_handle` of `GET /api/auth/config` (told to a signed-in caller only, #483); an anonymous caller still learns nothing about the account. Nothing is stored on the article.

When the model fails or answers with nothing, the proposed text is the article's title, cut between words to fit, and the answer says so (`generated: false` and a `warning`, which the dialog shows), as for an Issue (#495); nothing is posted either way until the reader presses **Post**. An article whose link leaves no room for a text gets an empty proposal, and the model is not asked. When Bluesky fails, the 502 says the post may still have been published, as the Issue route's does.

Two experimental routes, both admin-only: `POST /api/articles/share/preview` and `POST /api/articles/share`. They name the article by its `link` in the body, since the stream knows an article by its link and not by its CouchDB id. The article is found through the index on `link` that the `articles` database already has (#473).

### Dependency updates (#556)
UI: tar 8.2.3 (`ui/yarn.lock` only).

---

## [v1.0.1] — 2026-12-29

### Upgrading to v1.0.1
A patch release: fixes for what the first days of 1.0.0 in production showed. No Helm value is added or removed, and the upgrade command of `docs/releasing.md` (step 6) works as it is.

- **The admin's sign-in address may change.** Where `ADMIN_USERNAME` is itself an address (`me@localhost.local`), 1.0.0 and earlier made the admin as `me@localhost.local@localhost.local`. The first start of 1.0.1 renames that user to the address of `ADMIN_USERNAME` and logs `Default admin user '...' renamed to '...': sign in with that address.` The password, the user id and what belongs to the user stay. A deployment whose `ADMIN_USERNAME` has no `@` is not touched.
- **After the deploy:** the scheduler's log no longer has `Starting cleanup task...` or `Cleanup:` lines, and the worker's has them once at its start. With event groups and Trends on, the worker logs `Linked the Events: N Trend(s) made` after a grouping (#393).
- **Rolling back** to 1.0.0 needs nothing: a renamed admin is not renamed back, and 1.0.0 then makes a second admin under the doubled address with the password of `ADMIN_PASSWORD`.

### The cleanup runs in the worker only (#545)
`tasks.init.run()` started the cleanup thread in every process that initialises the database: the worker, and the scheduler at each run, so every 10 minutes with the Helm CronJob, where it was cut off when the job ended some 50 seconds later. Two cleanups could run at once, and since 1.0.0 each could write the same archived or deleted Issue to the History. The cleanup is now started by the worker alone (`init.start_cleanup()` in `run_worker.py`), when it starts and then once a day; the scheduler, the API and `python main.py` only initialise the database. A deployment that runs the scheduler without a worker gets no cleanup; neither the chart nor `docker-compose.yml` is such a deployment. An entry that two cleanups wrote twice stays in the History, which only grows.

### An `ADMIN_USERNAME` that is an address is the admin's email
Start-up made the admin user as `<ADMIN_USERNAME>@localhost.local` whatever the name was, so `ADMIN_USERNAME=me@localhost.local` gave the user `me@localhost.local@localhost.local`. A name that contains `@` is now the email as it is. **Where the admin was made with the domain twice, the next start renames that user** (the same document, so the user id, conversations and agents stay) and says so in the log: sign in with the address of `ADMIN_USERNAME` from then on; the password does not change. A user of that address that already exists is left alone, and so is the doubled one beside it. A name without `@` is unchanged.

### A feed address that serves no feed no longer has its title rewritten at every fetch
A body with no feed title (a web page, for instance) parses to the placeholder "Unknown Feed", and the enrichment worker wrote it over the same placeholder at each fetch, with a log line `Updated registry title ... -> Unknown Feed` and a new revision of the feed's document every time. A placeholder is no longer written. Such a feed shows its problem on the Feeds tab of Settings as before (`last_fetch_problem`).

### Start-up waits for the index of the feed health backfill (#543)
On the first start after the upgrade to 1.0.0, start-up asked for each feed's newest article through an index it had just created (`feed-url-published-index`). While CouchDB built that index the queries timed out after 10 seconds each, every one logged as an `ERROR` with a traceback, and a feed whose query timed out was left without `last_article_at` until the next start. The backfill now tries a query that times out or finds no connection again, for 60 seconds in all, and says so on one `INFO` line. When CouchDB still has not answered by then, it stops with one `WARNING` that counts the feeds left for the next start (with Helm, the scheduler's next run) instead of spending a timeout on each of them. The number it logs counts only the feeds that process wrote: a feed another process had written at the same time was counted by both.

### Trends: Events grouped before 1.0.0 are linked too (#393)
An Event last written before 1.0.0 names no embedding model (`event.embedding_model` came with #532), and the linking left out every Event that did not name the current one. A deployment that already had event groups therefore got no Trends from its stored Events: only Events written after the upgrade could link, and only with each other. Such an Event is now read as of the one model there has been since the grouping began.

### Settings: no scrollbar beside the tabs (#544)
Browsers with classic scrollbars drew a vertical scrollbar at the end of the row of tabs on the Settings page. The row now wraps instead of scrolling.

### Dependency updates (#536–#542)
Python: mcp 2.4.1, httpx2 2.18.2, openai 3.76.1 and atproto 0.0.76. UI: vue-router 5.7.7, axios 1.23, dompurify 3.5.2, marked 18.4.4 and, for development, vite 8.4.6, vue-tsc 3.4.4 and lint-staged 17.7.1. The MCP inspector image in `docker-compose.yml` is 2.21.0.

---

## [v1.0.0] — 2026-12-27

### Upgrading to v1.0.0
This release carries the work on `main` since v0.13.0: the userspace is removed (#438), the old Issue names go (#408), registration is closed by default (#452), the Google and Entra sign-in is removed (#453), feeds back off (#414–#416), the Helm values nothing read are removed (#450) and the deploy is hardened (#480). Two additions come with it and change nothing for a deployment that leaves event groups off: an automatic Event is archived instead of deleted and every Issue gets a history (#532), and Events can be linked into Trends (#393, off by default). A deployment on 0.13.1 or 0.13.2 comes to it directly; 0.13.2 differs from 0.13.1 only by the chart and deploy changes of #480, which 1.0 also has. Several interfaces change without a transition period; the entries below have the details.

Start-up (`tasks/init.py`, run by the API, the MCP server, the worker at its start and the scheduler at each run) changes no stored document in a way that loses data. It creates the `history` database (#532), two new indexes on `articles` (`link-index`, `feed-url-published-index`) and two on `issues` (`origin-event-last-published`, `origin-trend-last-published`), gives `last_article_at` to the feeds that lack it, rewrites the annotation view of `articles` and the members view of `issues` (CouchDB rebuilds each once), no longer creates the `userspaces` database or a userspace document per user, and still renames an Issue with an old field name (on a 0.13 deployment there is none left). Each step is idempotent. The worker deletes the per-userspace event windows in Redis (`events:window:<userspace>`) when it starts, also with event groups off.

**Before the deploy**
- **Back up CouchDB** (the volume, as in `docs/tutorial-admin.md`, "Backup and restore"), and the `userspaces` database at least: nothing reads it after this release, and it holds the Bluesky account. Do not delete it until a return to 0.13 is no longer wanted (see "Rolling back" below).
- **Save the values** of the release: `helm get values <release> -n <namespace> > values-before-1.0.yaml`.
- **Who reads what.** Every signed-in user reads every Issue, other users' Issues that are not public included (#438).
- **Bluesky.** The account moves from the userspace document to a Secret. 0.13 does not return the app password (`/api/userspaces` leaves it out), so read `bluesky_handle` and `bluesky_app_password` from the userspace document in the `userspaces` database of CouchDB (Fauxton, or `GET /userspaces/_all_docs?include_docs=true`), then:

  ```bash
  kubectl create secret generic moirai-bluesky -n <namespace> \
    --from-literal=BLUESKY_HANDLE=<handle> \
    --from-literal=BLUESKY_APP_PASSWORD=<app-password>
  ```

  and name it in `bluesky.existingSecret` (Docker Compose: the variables of the same names in `.env`). Without it, nothing is posted: `POST /api/issues/<id>/share` answers 400 and `publish_to_bluesky` a validation error. With it, a post goes out at once, in public, with nobody reviewing the text: from any signed-in user through `POST /api/issues/<id>/share` (the UI has no button for it), and from an admin's chat in the Stream side panel, whose model has every MCP tool with the admin's rights and can call `publish_to_bluesky` without a confirmation (#475). No agent posts today: no logic module in `ALLOWED_LOGIC_MODULES` calls the tool. For one that would, `require_approval: true` holds the post for a decision through `/api/approvals` (there is no UI), and only when the MCP server has Redis.
- **Registration.** It is closed unless `api.allowRegistration: true` (`ALLOW_REGISTRATION=true`). Existing accounts sign in as before; an admin adds users with the MCP tool `add_user`. `docker-compose.yml` keeps it open.
- **Helm values.** The upgrade command of `docs/releasing.md` (step 6, with `--reuse-values`) works from 0.13 without extra flags (#504): the templates give each value added since 0.13 its default (no Bluesky account, public read and registration off, a feed backoff of 6 hours, one MCP server replica). Add `--set bluesky.existingSecret=<secret>` to turn sharing on. `api.allowPublicRead` is new as a value (the chart hard-coded `ALLOW_PUBLIC_READ=false`); public read set in Settings still overrides it. Run the command once with `--dry-run=server` first. `helm/README.md` says what `--reuse-values` carries and what it does not.
- **Values that no longer exist.** `defaultUserspace` (`DEFAULT_USERSPACE`), `environment`, `openWebui.endpoint` and the top-level `replicaCount` (now `mcpServer.replicaCount`) are not read by any template or by the code, nor are `GOOGLE_CLIENT_ID`, `ENTRA_CLIENT_ID` and `ENTRA_TENANT_ID` (#453). `couchdb.couchdbConfig.databaseConfig` is still passed to the CouchDB subchart from the stored values, which is harmless. A value set earlier with `--set defaultUserspace=...` stays in the release's stored values under `--reuse-values` and does nothing. Leave it until 1.0 has settled: `helm rollback` to the 0.13 revision restores that revision's values, and 0.13 needs it where there is more than one userspace document. Afterwards it can be dropped with `--set defaultUserspace=null` (check with `helm get values`).
- **Event groups.** Only where `eventGroups.enabled` is on: an automatic Event is no longer deleted with its articles but kept for `api.eventArchiveDays` (default 365) after its last article, without the articles (#532). Set it to `0` to keep the behaviour of 0.13. Linking Events into Trends is off unless `eventGroups.trends: true` (#393). Under `--reuse-values` both take their defaults.
- **Images.** `python3 scripts/check_release_images.py 1.0.0` must exit 0 (`docs/releasing.md`, step 5).
- On a deployment still on the 0.13.1 chart: a scheduler job started before the upgrade has no deadline; delete one that is stuck (#480).

**What callers have to change**
- REST: `/api/userspaces` is removed, and no route takes or filters by a userspace (`/api/agents`, `/api/sessions` and `/api/approvals` ignore the parameter). Whoever may read reads every Issue. The old Issue names are gone: `GET /api/issues?longevity=` and `status=eternal`, `name` and `longevity` on `POST /api/issues`, and `DELETE /api/issues/<id>/premises` (use `/members`). `POST /api/auth/login/google` and `/login/entra` are removed, and `google_client_id`, `entra_client_id` and `entra_tenant_id` are gone from `GET /api/auth/config` and `GET`/`PUT /api/config`; `GET /api/auth/config` names the GitHub client id only when the secret is set too. `POST /api/auth/register` and the first GitHub sign-in of an unknown user answer 403 unless registration is open; `GET /api/auth/config` says which in `allow_registration`. `POST /api/feeds` answers 409 for a feed already registered under another spelling of its address or under the address it redirects to. The default rate limit is 60 requests a minute with no hourly or daily cap; `/api/stream.rss` has 30 a minute; sign-in, registration and `POST /api/chat` 10 a minute and 50 an hour.
- MCP: no tool takes a `userspace`; a client that sends one is not refused, the argument is dropped. The lists see everything, including what was stored without a userspace or under another (#429), and `list_feeds` is no longer cut at 25. The Issue tools no longer translate an old `kind` or `status` and refuse a member whose type is not `article` or `issue`. A regular user's agent configuration tools reach only their own configurations. `publish_to_bluesky` is served, for admins (experimental). The error code `INVALID_USERSPACE` is gone. `add_feed` refuses a feed registered under another spelling or redirect (`DUPLICATE_RESOURCE`), as `POST /api/feeds` does.

**After the deploy**
- Follow "Verify" in `docs/releasing.md`: the revision is `deployed`, every Deployment runs `:1.0.0`, the worker has reached "Starting workers", a scheduler job with `:1.0.0` completes, and the About page shows v1.0.0.
- The first stream request after the deploy, and the first annotation statistics, wait for CouchDB to rebuild a view. While a 0.13 pod still starts (a scheduler job of the old image), it writes its own views back and 1.0 writes them again; this ends with the rollout.
- The feed list in Settings shows each feed's last article and last successful fetch; the scheduler log counts the feeds left alone as `not_due`.
- CouchDB has a `history` database (Fauxton, or `GET /_all_dbs`). It only grows and nothing cleans it: add it to the backup (#532). It stays empty until an Issue is made or changed.
- With a Bluesky Secret: the API and MCP server pods have `BLUESKY_HANDLE` in their environment.
- When a return to 0.13 is no longer wanted: delete the `userspaces` database (it is backed up) and drop `defaultUserspace` from the values.

**Rolling back to 0.13.x**
Possible, with `helm rollback` to the 0.13 revision, as long as the `userspaces` database is still there and `defaultUserspace` comes back with the revision's values. Check first that the old images can still be pulled: `python3 scripts/check_release_images.py 0.13.2` (the GHCR housekeeping keeps the two latest releases of each major, #485). 0.13 reads the documents 1.0 writes, and its start-up puts back its own views. But what was made under 1.0 has no userspace, and 0.13 narrows by one in places: its REST API shows such Issues, but its MCP `list_issues`, `search_issues` and `list_feeds` do not list them, its orchestrator skips an `on_new_article` agent configuration without a userspace and marks a scheduled one `ERROR`, and sharing uses the account on the userspace document again. Nothing is lost: on the way back to 1.0 they are seen again. The deleted event windows in Redis are not restored; with event groups on, the grouping starts from an empty window. The cleanup of 0.13 does not know an archived Event: it deletes an automatic Event that nobody has touched once its last article has passed the article limit, so the Events 1.0 archived go at its first run, unless a Trend refers to them. 0.13 neither reads nor writes the `history` database; it stays as it was left.

### Events are linked into Trends that may overlap (#393)
A subject that lasts is reported as a series of Events, each of at most three days, and nothing connected them. Off by default.

- **A Trend of linked Events.** With `EVENT_TRENDS_ENABLED=true` (Helm `eventGroups.trends`; of no effect without the event groups) the worker links Events whose centroids are close (0.75, the value read from a month of data in #393) and keeps linked Events as an Issue of `kind: trend`, marked `origin: "trend_link"`, whose members are the Events. No article is in a Trend except through its Event.
- **Trends overlap.** An Event joins every open Trend it is close to, and two linked Events that no Trend holds together begin one of their own even when each is in others. Moirai is one collector and its readers have viewpoints: an Event can belong to the war it is part of and to a subject of its own. Trends are never joined, and a run only adds.
- **A single link is not enough to join.** An Event joins a Trend when it is close to the Trend as a whole (its centroid) and linked to one of its Events; chained single links gathered a whole topic and unrelated Events with it in the trial of #393. The single link is kept as a Trend of the two.
- **A Trend follows its Events when they merge**: it names the Event that stays, once.
- **What a person changes stays**: the title, description, kind, status and `public` of a Trend are written once, and a member that was taken away is not put back. A Trend that a person closed takes no more Events.
- **A Trend of the linking keeps nothing alive.** Its Events are archived and deleted as other automatic Events are (`EVENT_ARCHIVE_DAYS`), and their articles expire; the Trend remembers what each Event was called and when. This changes what #393 first decided (a Trend keeps its Events and their articles), which was written before an Event outlived its articles (#532) and would keep a third of all articles for good. A Trend that somebody made keeps its Events as before.
- The lists of Issues (API and MCP tools) leave these Trends out, as they do automatic Events, unless asked with `include_automatic`.
- Not in this change: nothing in the UI shows a Trend yet; the thresholds have not been measured against a labelled sample or tried on real articles since #393; a Trend of the linking is never closed or deleted; Events older than three days when the feature is switched on are linked only as partners of newer ones.

### An automatic Event outlives its articles, and an Issue has a history (#532)
The first step towards following Events, Trends and Epics and tracing them afterwards: what was grouped is no longer forgotten after a month.

- **An Event that the event grouping made is archived instead of deleted** when its articles expire. It stays for `EVENT_ARCHIVE_DAYS` (default 365; Helm `api.eventArchiveDays`) after its last article, marked with `event.archived_at`. The article documents are deleted at `ARTICLE_EXPIRATION_DAYS` as before: the Event does not keep them. A value no larger than the article limit (0 included) deletes the Event with its articles, as it was.
- **`event.articles` carries the title of each article**, written when the article joins, so an archived Event names what it held. An Event stored before this has titles only for the articles it gains afterwards.
- **An Issue has a `history`**: a list that only grows, of `{at, what, ...}`. Recorded: `created`; `merged` with `from`, the id of an Issue whose group went into this one (an untouched one is deleted, so this is where its id remains); `merged_into` with `into`; `archived`; `title`, `kind`, `status` and `public` with `from` and `to`; `issue_added` and `issue_removed` with `issue`, for an Issue that joins or leaves the members (an Event entering a Trend). Articles that join are not recorded there. The list is capped at 500 entries, the oldest going first.
- **The History: a timeline beside everything, which only grows.** A database of its own, `history`, gets one entry for each thing that happens to an Issue: it was made (with its articles), articles joined or left, it merged with another, another Issue joined or left its members, its title, kind, status or `public` changed, it was archived, it was deleted (with what it held, and why: `expired`, `orphaned`, `stale`, `deleted`, or `merged` with the Issue it went `into`). An entry names its subject and what it refers to with enough to be read alone (an Issue's id, kind and title; an article's link, title, publisher and time), because what it points at may be deleted as before. An entry cannot be completed later, so it also says who did it (`by`: the event grouping, the cleanup, a tool call or a person through the API), names the Issues it refers to by kind and title, and, for a deleted Event of the grouping, keeps its centroid with the name of the embedding model (now also stored on the Issue as `event.embedding_model`), so that events long gone can still be related to each other by another rule or from another point of view. The same Event may be in several Trends; each membership is an entry of its own. Not everything grouped is history: an Event of the grouping enters when it is reported in at least two languages or by at least three publishers, and until then leaves no entry. When it crosses that line later it is told from its beginning: its first entry stands at the time it was made, with every article it has by then. An Issue that somebody made, changed or published, and every Trend and Epic, always belongs. A feast that returns every year (Christmas, Easter, midsummer and their like, in Finnish, English, Swedish and Danish) is not history in this sense: an Event of the grouping at least 60 % of whose article titles name one has its entries marked `recurring`, and `GET /api/history` leaves those out unless asked with `include_recurring=true`. They are marked rather than dropped, because the titles can mislead (an attack on a Christmas market is named by Christmas in every headline) and an entry that was never written cannot be had back; news that merely falls on a feast day is not marked. The seasons themselves (winter, summer) are not looked for. The cleanup never touches the History, and nothing reads it to decide anything; it is there for looking at how Events, Trends and Epics came about and acted on each other. `GET /api/history` (signed in; `since`, `until`, `limit`, `order`) reads it; there is no UI. A write to the History is best effort: if it fails, a warning is logged and the change to the Issue stands. The database is created at start-up and belongs in the backup.
- Both are additions to the stored Issue: no field is renamed, and an Issue stored before this is read as before and gets its history with its next change. A history does not make an automatic Event somebody's own.
- Not in this change: nothing in the UI shows the history or lists archived Events yet; they are read with `GET /api/issues/<id>` and the Issue tools (`include_automatic`).

### Leftovers removed after a review of the whole code (2026-12-24)
Found by reading the code against what Moirai is now: a reader with one shared space. Nothing a caller or a reader sees changes.

- **The feed list files go.** `feeds/*.txt`, the Helm ConfigMap `<release>-feed-lists` and its mount at `/app/feeds` in the API pod (and in `docker-compose.yml`) come from the time feeds were read from files; nothing has read them since feeds are kept in CouchDB and managed in Settings.
- **`api/db_indexes.py` goes**, with its test. It was a second way to create the CouchDB indexes, run by nothing; start-up (`tasks/init.py`) creates them. Run by hand it made the same indexes again under other names (`idx_published` beside `published-index`).
- **Dead code:** `mcp_service/config.py` and `mcp_service/tools/constants.py` (imported by nothing), the `delay_ignored` argument of `FetchFeedTask`, two unused attributes of the agent orchestrator.
- **Comments** that recorded a thought of the moment instead of the code are rewritten or removed (`api/auth.py`, `api/routes.py`, `api/article_ops.py`, `LoginForm.vue`), and the developer guide no longer names a function that does not exist (`init_dbs`; it is `python init_db.py`).

**Upgrade notes**
- Nothing to do. The upgrade deletes the ConfigMap `<release>-feed-lists`. A database on which `api/db_indexes.py` was once run by hand keeps its `idx_*` indexes; they are duplicates and can be deleted in Fauxton.

### Settings: the page takes the Stream page's look
The Settings page was boxes inside boxes with centred headings, its sections ran past the right edge on a phone, and the headings that open a section were drawn as filled purple bars (a scoped `button` rule that outweighed `.plain-button`). It is now built as the Stream page is: a left-aligned heading, a row of plain tabs and rows parted by a thin line.

- **Tabs** are `User`, `Feeds`, `System` and `About`. The versions moved from the top of the page to `About`.
- **Chat model.** The provider is one choice, and only that provider's fields are shown. OpenAI and Gemini take a typed model name when no list has been fetched.
- **Model Catalog.** A model is one line (name, provider, model, endpoint, capabilities) that opens for editing; a new model starts open.
- **System** groups its settings as Access (public read, GitHub sign-in), Feed refresh, Model Catalog, Bluesky, Chat export and Backup. The two-state settings are switches. One `Save` button, of ordinary size.
- **Feeds.** A feed's section, last article and last fetch are on one line under its name, and the row's actions are plain icons. The list is as long as its feeds and the page scrolls, not a box inside it.
- The shared classes (`.settings-group`, `.settings-row`, `.settings-field`, `.settings-btn`, `.settings-switch`, `.settings-fold`) are in `ui/src/style.css` and described in `ui/STYLE_GUIDE.md`. `--accent-text` is the primary colour as text, readable in both themes.

No setting, request or stored value changes.

### Bluesky: the account that posts go out under is shown, and an admin can test its sign-in (#483)
The deployment's Bluesky account stays in the Secret (`BLUESKY_HANDLE`, `BLUESKY_APP_PASSWORD`, Helm `bluesky.existingSecret`), the only place the password is kept (owner, 2026-12-11); nothing is stored in CouchDB. `GET /api/auth/config` names the handle as `bluesky_handle` to a signed-in caller, empty when sharing is off, so whoever shares can see the account it goes out under; an anonymous caller, who can reach the route when public reading is on, is not told it. A new admin route, `POST /api/bluesky/account/test` (experimental), signs in with those credentials and answers with the account as Bluesky sees it: handle, display name, avatar and DID. Without credentials it answers 400, and when the sign-in fails 502, without the password or the error's text, which could quote the request; the answer's `reason` tells apart rejected credentials (`credentials`), Bluesky limiting the account's sign-ins (`rate_limited`), Bluesky out of reach or not answering (`unreachable`) and anything else (`failed`), each with its own message, by the type of atproto's error, and the log names that type only. It is limited to 3 calls a minute and 20 an hour, one sign-in each, counted once for all callers, since the budget is the one account's, not a token's; the count is shared by the API's processes and replicas when the limiter counts in Redis (`REDIS_HOST`, which the Helm chart sets with `redis.enabled`, the default), and kept per process without it (`docker-compose.yml` turns rate limiting off altogether with `DISABLE_RATE_LIMIT=true`). A caller who is not an admin is turned away before the count. When the server signed in to does not serve the Bluesky profile, the DID and handle come from the session. Settings > System Settings has a Bluesky section for admins: the handle and a "Test sign-in" button, or a line saying sharing is off and which variables turn it on.

**Upgrade notes**
- Nothing to do. Naming the account in the share dialog of the Stream page comes with that dialog (#471, #474).

### Fixes from a review of the code for technical debt (2026-12-11)
Found by reading the code, not reported from use. Each is a commit of its own on `chore/tech-debt-20261211`.

- **MCP: an id given to a tool cannot leave the tool's database.** The id of `read_issue`, `update_issue`, `delete_issue`, `delete_feed`, `update_feed_category`, `reannotate_article`, `delete_user` and `update_user_role` went into the CouchDB URL as the client or the model wrote it. For any signed-in MCP caller, `../users/<id>` in place of an Issue id answered with a user document, password hash included, and `_design/validation` in place of a feed id deleted the design document. The id is now quoted whole, and an empty one, `.`, `..` or one that starts with `_` is answered as not found (quoting leaves `.` and `..` as they are, and as a path segment they may be resolved to the database or the server's root).
- **REST: a document id may not start with an underscore.** `_all_docs`, `_security` and `_changes` passed as a document id and were answered with the endpoint of the database (a 500 on `DELETE /api/feeds/_all_docs`). Now a 400.
- **Sign-in input must be strings.** An object in place of the email in `POST /api/auth/login` went into the Mango selector as an operator and matched any user; a body that was not an object was a 500. Login answers 401 and registration 400. The admin's Basic credentials are compared in constant time.
- **`GET /api/feeds` no longer lists CouchDB's design documents** (`_design/validation` with the source of its function, `_design/health`); the UI had been filtering them out. When CouchDB does not answer, the route says 503 instead of `null`, and the stream goes out without feed titles instead of failing.
- **`POST /api/issues` answers with the id of the Issue** in `issue_id`. It was CouchDB's whole answer (`{ok, id, rev}`).
- **A request body that is not a JSON object is a 400**, not a 500, on `POST /api/issues`, `PUT /api/config`, `PUT /api/feeds/<id>`, `POST /api/chat`, the chat history routes and `PUT /api/auth/me/settings`.
- **One article cannot make `/api/stream.rss` unparseable.** Characters that XML does not allow (control characters that a feed read by the tolerant parser can carry in a title or a summary) are left out of the items, and a title or summary that is null is empty instead of an error.
- **Issues that hold each other no longer recurse for ever** when the articles of one are asked for (`issue_id` of the article list): each is read once.
- **Cleanup: an Event older than a year whose delete fails keeps its articles** for that run, as an automatic Event already did.
- **The age of a feed entry is measured in UTC.** It was compared with the local clock, which matters only where the process does not run in UTC (local development). `add_user` records `created_at` in UTC like the other writers of a user.
- **An approval request is decided by the agent's owner or an admin.** Any signed-in user could approve or deny the pending destructive action of anybody's agent (`POST /api/approvals/<id>/approve`), `publish_to_bluesky` of an admin's agent among them, and cancel anybody's running session (`POST /api/sessions/<id>/cancel`). The approval gate now writes the agent's `owner_user_id` on the request and the session; another user gets 403, and `GET /api/approvals/pending` lists what the caller may decide. A request or session without an owner is an admin's.
- **An Issue cannot be added to itself** with `update_issue` (a validation error). Longer cycles are still accepted; the readers read each Issue once.
- The `app_info` metric of the API carries the version of the build; it said `1.0.0` whatever ran.
- **The legacy `POST /mcp/events` and `POST /mcp/trends` answer the id of the Issue when the same content is sent again** (200 instead of 201). The id is a hash of the content, so the repeat was a conflict in CouchDB and a 500. The create is one request that takes CouchDB's conflict as the answer, with no read before it, so this holds for two equal requests at the same time too: one gets 201, the other 200.
- The `Exported:` line of a chat export is in UTC and says so; it was the server's local time without a zone. The scheduler logs a warning when it cannot read `iteration_interval` instead of silently using the default.
- MCP: `delete_user` and `update_user_role` answer `RESOURCE_NOT_FOUND` for a user that does not exist; it was an internal error.
- Removed, because nothing referred to them: the scratch script `test` at the repository root, `EventUpdateRequest`, `TrendUpdateRequest` and `sanitize_html_content` in `api/validation.py`, `update_user` in `api/db.py`, `fetch_url` in `api/routes.py`.

**Upgrade notes**
- A client that read `issue_id.id` from the answer of `POST /api/issues` must read `issue_id`.
- A client of `GET /api/feeds` that relied on the design documents being in the list no longer gets them.
- Approval requests and sessions written before the upgrade carry no owner: until they expire (ten minutes for a request) only an admin can decide or cancel them.

### The post of a shared Issue is written from its newest articles (#482)
`articles_of_issue()` looked up the first ten article members of an Issue. Members are appended over time and articles expire after `ARTICLE_EXPIRATION_DAYS`, so an Issue older than that got the titles of articles that were gone, and its post was written from the title and description alone ("(no linked articles)"), although it had newer articles. The links are now walked from the newest member until ten articles are found, and returned in the order of the members. A share asks for at most thirty links (`LOOKUPS_PER_ARTICLE` times the limit), so an Issue with hundreds of expired members stays cheap; a link that appears more than once is asked for once. This applies to `POST /api/issues/<id>/share` and to `publish_to_bluesky`.

### Sharing an Issue: once only, and never a text the model did not write (#494, #495)
An Issue could be shared again: neither `publish_to_bluesky` nor `POST /api/issues/<id>/share` looked at the Issue's `social_posts.bluesky`, so a second call (an agent on a schedule, say) made a second post and the Issue forgot the first. Both now refuse an Issue that was already shared, before the model is asked: the tool with a validation error that names the earlier post (`post_url`, `post_uri` in `data`), the route with 409 and the post's `uri` and `url` (#494). There is no way to post an Issue a second time on purpose; whether there should be is not decided.

When the model failed (or answered with nothing), the post was the Issue's title and description, cut at 300 characters, and the share was reported as a success. Now nothing is posted then: the tool answers with an error that is not retried by itself, as a failed post (#486), and the route with 502 (#495). The route's other 502, when Bluesky fails, now says that the post may still have been published and that the account should be checked before trying again; it said only "Bluesky post failed". A post that went out but could not be recorded on the Issue was answered as a plain success; the route now adds a `warning` not to post it again, as the tool's `partial_success` does, and logs an error. `generate_bluesky_post_text()` raises `PostTextNotGenerated` instead of returning the fallback; `propose_issue_post_text()` returns the text with whether the model wrote it.

### MCP: `publish_to_bluesky` is served, for admins (#475)
The tool `publish_to_bluesky` was defined but the MCP server never loaded its module, so no client or agent could call it. It is now served, as an experimental tool. An MCP caller who is not an admin is refused (`PERMISSION_DENIED`) and nothing is posted. An agent running inside the server has no caller and may call it: the model writes the post from the Issue and its articles, and it goes out at once, in public, from the deployment's Bluesky account (`BLUESKY_HANDLE`, `BLUESKY_APP_PASSWORD`), with nobody reviewing the text. The tool is in the approval gate's list of destructive tools, so an agent whose config has `require_approval: true` waits for a human's decision before it posts (when the server has Redis). Without credentials the tool answers with a validation error.

**Upgrade notes**
- An agent whose logic calls `publish_to_bluesky` now posts for real. Set `require_approval: true` on such an agent to review each post first.
- The chat of an admin (the side panel of the Stream page) gives the model every MCP tool with the admin's rights, so the model can now call `publish_to_bluesky` during a conversation. The approval gate does not cover the chat: the post goes out without a confirmation. This is accepted (owner, 2026-12-11).
- A post that fails is not tried again by itself: the answer may have been lost after the post was published. Check the account before posting the Issue again.

### Deploy: an image that cannot be pulled no longer stops the worker and the scheduler (#480)
The deploy of 0.13.1 failed because its arm64 images were missing from GHCR (#478). The worker, which used `Recreate` with event groups on, was down for nine minutes because its old pod was deleted before the new one could start. The scheduler did not run for forty minutes, also after the rollback, because the job created during the upgrade never left `ErrImagePull` and the CronJob's `concurrencyPolicy: Forbid` held back every later run. The scheduler's job now has a deadline, `scheduler.activeDeadlineSeconds` (480 s), after which a run that cannot pull its image or hangs is stopped and its job fails; a run that has not started 5 minutes after its time is skipped (`startingDeadlineSeconds: 300`), and a failed run is retried once (`backoffLimit: 1`). The worker rolls: the new pod starts before the old one stops (`worker.strategy`, `RollingUpdate` by default, with `Recreate` for a model volume that two pods cannot mount). `scripts/check_release_images.py X.Y.Z` checks, anonymously and with the standard library only, that both images of a tag can be pulled for linux/arm64, down to the platform manifest and its layers, and `docs/releasing.md` runs it before the deploy. The documented deploy takes the chart from the release tag and runs `helm upgrade` with `--rollback-on-failure --timeout 10m`.

**Upgrade notes**
- A scheduler job started before this upgrade has no deadline. If one is stuck, delete it (`kubectl delete job <name>`).
- The worker's new pod must stay up for 30 seconds (`minReadySeconds`) before the old one is stopped. A worker that fails later than that is not caught by the rollout; the verification in `docs/releasing.md` checks it.
- With event groups on, the worker now briefly runs a second pod, which requests 1 Gi of memory, beside the old one. Both mount the model volume, which works with an NFS, ReadWriteMany or `local-path` volume. With a volume that a second node cannot attach, set `worker.strategy=Recreate`.
- An upgrade with `--reuse-values` gets both new defaults from the template.

### The post of a shared Issue is written from its articles (#473)
An Issue shared to Bluesky (`POST /api/issues/<id>/share`, and the code of the tool `publish_to_bluesky`) was meant to give the model the titles of the Issue's articles. It gave none: an Issue names its articles by their links, the lookup asked for documents by `_id`, which is a hash, and the prompt always said "(no linked articles)". Both now use one function, `articles_of_issue()` in `api/article_ops.py`, which asks by link, for members of type `article` only, at most ten.

**Upgrade notes**
- A new index on `articles.link` (`link-index`) is created at start-up; CouchDB builds it once.

### Stream: a ring on an Event's flag when it is reported in several languages (#469)
The numbered flag of an automatic Event says how many publishers report it. It now also shows when the story has crossed a language border: an Event whose articles are in two or more languages has a ring around the flag, and the popover and the side column name the number of languages. The number on the flag is still the publisher count.

The grouping keeps the languages on the Issue, with its other data: `event.languages`, the sorted distinct language codes of the group's articles, from the `language` of the article documents (an article whose language could not be told, `xx`, adds none; one article is enough to count a language). It is written when the Issue is made and when an article joins it; Issues that merge bring their languages along. The stream's Issue summaries (the members view and its fallback) carry the count, and `/api/stream.rss` names it as `moirai:languages` beside `moirai:sources`. The article's language travels with the grouping's working data in Redis, not on the article documents.

**Upgrade notes**
- The members view of the `issues` database changes, so CouchDB rebuilds its index once at the first stream request after the deploy.
- Events stored before this release have no list and get no ring until an article joins them; they are not filled, and expire with their articles as before.

### Registration is closed unless the deployment opens it (#452)
Anyone who could reach an instance could create an account with `POST /api/auth/register`, or by signing in with GitHub for the first time. Since #438 a signed-in user reads everything, the Issues not marked public included, and can hold conversations that use the deployment's models, so on an instance reachable from the internet `ALLOW_PUBLIC_READ=false` protected nothing from someone who registered. A new switch, `ALLOW_REGISTRATION` (Helm `api.allowRegistration`), decides it, and it is off unless set. When off, `/register` answers 403 and stores nothing, GitHub sign-in admits only users that already exist (403 for others), and the sign-in page does not offer **Register**. `GET /api/auth/config` says which it is in `allow_registration`. An admin adds users with the MCP tool `add_user`.

**Upgrade notes**
- A deployment that relied on open registration sets `api.allowRegistration: true` in its Helm values (`ALLOW_REGISTRATION=true`). `docker-compose.yml` sets it to true, as it does for public read; `ALLOW_REGISTRATION=false` in `.env` closes it there.
- Existing accounts are not touched and sign in as before, with the password or with GitHub.

### Sign-in: Google and Microsoft Entra are removed; GitHub can be set in Settings (#453)
The sign-in page had Google and Microsoft buttons that only showed an alert ("not yet fully implemented"), and Settings had fields for their client ids. Neither flow existed: nothing in the UI called the Google route, and the Entra route decoded its token without a key, which always fails. They are removed: the two buttons, the Settings fields, `POST /api/auth/login/google` and `POST /api/auth/login/entra` (both experimental), and the `google_client_id`, `entra_client_id` and `entra_tenant_id` keys of `GET /api/auth/config` and `GET`/`PUT /api/config`. Sign-in is by password and by GitHub. The GitHub button is shown only when a client id is configured (it showed an alert otherwise), and the **Authentication Provider Configuration** section of Settings now has the GitHub client id and secret, which could be stored only through the API or the environment before.

Two faults of the GitHub sign-in are fixed with it. The return from GitHub (`/login?code=...`) opened the Stream page and the code was never exchanged, because the app's routes live in the hash and the callback is a path; the return is now moved to the Login route before the app starts, and the code is taken out of the address before it is exchanged. And the sign-in page offered GitHub when only the client id was set, though the sign-in then always failed; `GET /api/auth/config` names the client id only when the secret is set too. The sign-in also sends a one-time `state` to GitHub and exchanges a code only when the return carries it, so a link with somebody else's code cannot sign a browser in to their account. A sign-in that the user cancels at GitHub comes back to the sign-in form and says so.

**Upgrade notes**
- `GOOGLE_CLIENT_ID`, `ENTRA_CLIENT_ID` and `ENTRA_TENANT_ID` are no longer read. Values stored in the config document by an earlier release are ignored, and the next save of the settings (`PUT /api/config`) takes them out of the document; the route ignores the three keys in a request and does not return them.

### Documentation for 1.0; Helm values nothing read are gone (#450)
The installation documents now describe the product as it is. `README.md` gives a quick start that works on a clean checkout: the settings in `.env`, the UI built once (the compose file serves `ui/dist`), the scheduler run by hand or from cron (the compose file has none), and the admin's sign-in email `<ADMIN_USERNAME>@localhost.local`. `docs/tutorial-admin.md` is rewritten: Kubernetes with the Helm chart for a deployment that stays up and docker-compose to try it out, users and roles, feeds and how often they are fetched, agents, health, compaction, backup and updating, checked against the code; its invented parts (`init_dbs`, Prometheus at port 9000, a scaling recipe, a Slack workspace) are gone. `helm/README.md` lists what the chart installs, the values that must be set and every value by area. `.env.example` has `JWT_SECRET_KEY`. The install notes of the chart print the address of the UI.

**Upgrade notes**
- Helm values removed, as nothing read them: `environment` (the `ENVIRONMENT` variable), `openWebui.endpoint` (`OPEN_WEBUI_ENDPOINT`) and `couchdb.couchdbConfig.databaseConfig` (a section CouchDB ignored). An upgrade with `--reuse-values` or an old values file is not affected: the templates ignore the first two, and `databaseConfig`, which the CouchDB subchart still writes to `local.ini` from such values, is the section CouchDB ignores and 0.13 has already.
- The top-level `replicaCount` is now `mcpServer.replicaCount` (1); it set only the MCP server's replicas. Keep it at 1: the MCP server's SSE sessions are not shared between replicas.
- New: `api.allowPublicRead` (false) sets `ALLOW_PUBLIC_READ`, which the chart had hard-coded to false.

### Feeds: a failing feed is asked less often, and the server's wishes are kept (#415)
A feed that failed was asked again on every run, and a server answering 429 was asked again ten minutes later. Now each failure in a row (an HTTP error, a timeout, a refused connection) doubles the wait before the next try (1, 2, 4, … runs) up to the same cap as the backoff of #414 (`FEED_BACKOFF_MAX_HOURS`), with its own counter (`error_streak`); a success ends it, and the empty streak of #414 is left as it is. A 429 or 503 with `Retry-After` (seconds or a date) is not followed by a request before then, up to a day, also when the backoff is off. `Cache-Control: max-age` and the feed's `<ttl>` are a lower bound for the next fetch, up to six hours, so a misconfigured one cannot silence a feed; `no-cache`, `no-store` and `max-age=0` ask for no wait. The registry document keeps the server's interval as `server_interval_s`. `last_fetch_error` still shows the latest error. A manual fetch is never held back.

### Feeds: quiet feeds are asked less often (#414)
Every feed was requested on every scheduler run, though only about 6 % of the fetches brought a new article. Now a fetch without a new article makes the feed skip the next run, and each further empty fetch doubles the runs skipped (1, 2, 4, …) up to a cap, 6 hours by default. A feed with no new article for 30 days is checked once a week, in the night between Sunday and Monday (UTC). A new article puts the feed back on every run, and so do a manual fetch (Refresh) and an edit of the feed. A 304 and an unchanged body count as empty; a changed body counts by the articles the enrichment worker finds new in it. A failed fetch neither resets nor extends the wait. The registry document keeps `empty_streak`, `empty_since`, `next_fetch_at` and `last_new_article_at`; a feed without them is fetched on the next run. The scheduler log counts the feeds left alone as `not_due`.

**Upgrade notes**
- The cap is `FEED_BACKOFF_MAX_HOURS` (Helm `scheduler.feedBackoffMaxHours`, set on the scheduler and the worker); `0` fetches every feed on every run, as before. The length of a skipped run is the scheduler interval from the settings, else `ITERATION_INTERVAL`, else 10 minutes, the chart's schedule.

### Feeds: when a feed last brought an article, and which need a look (#416)
The feed list in Settings shows, for each feed, when it last brought an article (the publication time of the newest article stored from it) and when a fetch last succeeded. A feed with no article for 30 days is marked *Silent*, and one whose last fetch failed, was not a feed or had no entries is marked with the reason. The list can be sorted by last article, oldest first. The registry document gains `last_article_at`, `last_success_at` and `last_fetch_problem` (`unparseable` or `no_entries`). Start-up gives `last_article_at` to the feeds without it from the newest stored article (`null` when there is none within the time articles are kept), with a new index on the articles' `feed_url` and `published`. Adding a feed that is already registered under another spelling of its address (`http` or `https`, `www.`, a trailing slash, the case of the host) or under the address it redirects to is refused with 409, through `POST /api/feeds` and the MCP tool `add_feed`.

### Fixed: the Stream page was refused after a few hours (429)
`GET /api/stream.rss` had no rate limit of its own, so the defaults applied: 50 requests an hour and 200 a day per user or address. The Stream page asks for the stream every two minutes while it is open and again on every section change, so one open tab was answered `429 Too Many Requests` within hours, and a reload then showed an empty stream. The route now has its own limit, 30 a minute, which replaces the defaults. The page's own request is served from the cache.

The default had the same trap for every other route, so it is now **60 requests a minute** with no hourly or daily cap (#444): the routes a page calls on every load (`/api/auth/config`, `/api/auth/me`, `/api/config`, `/api/llm/catalog`, ...) were also refused after a day of reloads. Sign-in and registration (`POST /api/auth/login`, `/register`, `/login/github`, `/login/google`, `/login/entra`) and `POST /api/chat` keep an hourly cap of their own, 10 a minute and 50 an hour; the daily cap is gone from them too. The UI's files served by the API are not limited. When the stream answers 429 the Stream page now says so above the list and waits as long as `Retry-After` asks before it checks again; any other failed refresh is also said on the page instead of only in the console.

### Stream: the dots of a row are one size
An annotation dot (priority, sentiment) and a trend's dot were 8 px, an automatic Event's numbered flag 16 px, so a row with both did not line up. In a row every dot is now 16 px, as large as the flag; a flag with a two-digit number still widens into a pill. The dots in the hover popover stay small.

### Issues: only the plain names (#408)
The old names of the Issue fields were accepted for one release after the rename in v0.13.0; in 1.0 they go. `GET /api/issues` no longer reads `?longevity=` or `status=eternal`, `POST /api/issues` no longer takes `name` or `longevity`, and `DELETE /api/issues/<id>/premises` is gone (use `/members`). The MCP Issue tools no longer translate an old `kind` or `status`, and they refuse a member whose type is not `article` or `issue` (a `message` or `link` member was translated before). No reader renames an Issue on the way any more (`api/db.py`, the MCP tools, the search, the cleanup).

Start-up still renames an Issue stored with the old names (`rename_issue_fields()`), and so does each round of the scheduler, so a deployment that comes to 1.0 from a release before v0.13.0 is renamed, and an Issue that a pod of that release writes during the update is renamed within a round. While an Issue still has an old name, the cleanup deletes nothing. In production after v0.13.0 no Issue had an old name (0 of 218).

### One shared space: the userspace goes (#438)
Moirai is one shared space; 1.0 removes the userspace and keeps users and roles. It replaces the backfill planned in #429. In steps:

- **REST API.** Whoever may read at all reads every Issue, in the lists, the search and by id: the check of #399 by userspace is gone, and an Issue is stored without one. `POST /api/issues/<id>/share` posts with the deployment's Bluesky account, from `BLUESKY_HANDLE` and `BLUESKY_APP_PASSWORD`, instead of the account on the Issue's userspace document. The conversation about an automatic Event reads its articles whatever the Event's userspace.
- **MCP tools and agents.** No MCP tool takes a `userspace`, and none narrows by one: `list_feeds`, `list_issues`, `search_issues`, `list_unannotated_articles` and `get_annotation_stats` now see the feeds, Issues and articles that were stored without one or under another (#429), and `list_feeds` is no longer cut at CouchDB's default of 25. A client that still sends `userspace` is not refused: the MCP SDK drops an argument a tool does not take. `add_feed` finds a feed already registered through the REST API by its address. `publish_to_bluesky` uses the account from `BLUESKY_HANDLE` and `BLUESKY_APP_PASSWORD`. The agent configuration tools hold a regular user to their own configurations, as `/api/agents` does; an admin reaches all. `get_annotation_stats` counts every annotated article (from the annotation view) and gives the breakdowns over the newest 500 (`sample_size`). `add_feed` answers a retryable error when it cannot check whether the address is registered. Agents carry no userspace: an `on_new_article` agent gets every new article, and a scheduled agent without one is no longer marked as an error; `/api/agents`, `/api/sessions` and `/api/approvals` ignore a `userspace` parameter and check only the owner and the role. The chat no longer adds a userspace to its tool calls. The article processor stores no userspace, and the `/mcp/events` and `/mcp/trends` routes no longer require one.
- **Removal.** `api/userspace_ops.py` and `/api/userspaces` (experimental) are removed; `resolve_llm_config()` moves to `api/llm/catalog.py`. Start-up no longer creates a userspace document for each user, creates no `userspaces` database and no longer removes `llm_config` from one (#424). `DEFAULT_USERSPACE` and Helm `defaultUserspace` are gone. Event groups keep one set of Redis keys (`events:window`, `events:weights`, `events:waiting`, `events:lock`, `events:article:<id>`), and an event Issue's id comes from its first article alone. The annotation view emits each article once, under `*`, and `scripts/reannotate_outdated.py` has no `--userspace`. `api/db_indexes.py` no longer makes the indexes keyed by `userspace`. The error code `INVALID_USERSPACE` is gone.

**Upgrade notes**
- If Issues are shared to Bluesky: copy `bluesky_handle` and `bluesky_app_password` from the userspace document into a Secret with the keys `BLUESKY_HANDLE` and `BLUESKY_APP_PASSWORD` and name it in Helm `bluesky.existingSecret` (Docker Compose: the variables of the same names). Without it, sharing answers that no account is set.
- Before the deploy, back up the `userspaces` database if it is wanted for anything; nothing reads it after this release, and it may then be deleted. A deployment that skipped v0.13.0 still has LLM keys in it (`llm_config`, #424): delete it, or remove those blocks, after the backup.
- Remove `defaultUserspace` from the Helm values and `DEFAULT_USERSPACE` from the environment; they are ignored.
- MCP clients: drop the `userspace` argument. One that still sends it keeps working, because the MCP SDK ignores an argument a tool does not take; it no longer chooses anything.
- What was stored without a userspace, or under another one (#429), is seen by every list and tool again; nothing is rewritten, and the `userspace` field of existing documents stays and is ignored.
- Event groups (if they were switched on): the Redis keys of the previous release expire by themselves within six days, except each userspace's window (`events:window:<userspace>`, which had no TTL); the worker deletes those when it starts. The window starts empty, so articles of the last days are not grouped with new ones. Event Issues made before keep their ids and are found as before.

### Helm: an upgrade from 0.13 with `--reuse-values` renders (#504)
With `--reuse-values` Helm renders the new templates with the values of the previous release, not the new chart's `values.yaml`, so a value added since 0.13 did not exist. The upgrade of `docs/releasing.md` stopped at rendering (`nil pointer evaluating interface {}.existingSecret`) unless `bluesky.existingSecret` was passed, and `ALLOW_PUBLIC_READ` and `ALLOW_REGISTRATION` rendered as `"<nil>"`, `FEED_BACKOFF_MAX_HOURS` and the MCP server's `replicas:` empty. The templates now give every value added since v0.13.1 its default themselves: `bluesky.existingSecret` (empty), `api.allowPublicRead` and `api.allowRegistration` (false), `scheduler.feedBackoffMaxHours` (6) and `mcpServer.replicaCount` (1), besides `scheduler.activeDeadlineSeconds` and `worker.strategy`, which had theirs since #480. An explicit `false` or `0` is kept. A fresh install renders as before. A chart test renders the templates with the values of v0.13.1.

**Upgrade notes**
- A 0.13.x release upgrades to 1.0 with the command of `docs/releasing.md` and no extra `--set`; pass a new value only to choose something other than its default (for example `bluesky.existingSecret`). `helm/README.md` says what `--reuse-values` carries and what it does not.

### Dependency updates (#484, #487–#492, #508–#516, #518, #520–#529)
Since v0.13.1. Python: mcp 2.4, starlette 1.11.2, uvicorn 0.58, openai 3.74.1, google-genai 3.12, google-auth 2.63.7, httpx2 2.18.1, redis 8.2.1, prometheus_client 0.27, fastembed 0.10 and the OpenTelemetry packages 1.46.2 (instrumentation 0.67b2). UI: vue 3.5.48, vue-router 5.7.6, pinia 4.1.1, marked 18.4.2 and, for development, vite 8.4.4, `@vitejs/plugin-vue` 6.1.2, vue-tsc 3.4.3, Playwright 1.66.1, prettier 3.10.3 and lint-staged 17.7. In `docker-compose.yml`: CouchDB 3.5.4, nginx 1.30.9 and the MCP inspector 2.20.0. `cryptography` stays at 50.0.2, and Dependabot leaves 51 alone until atproto allows it (#484).

## [v0.13.2] — 2026-12-11

A maintenance release from the `release/0.13` branch, cut from v0.13.1. It carries the deploy hardening of #481 from `main` (the chart, the release procedure and a script that checks a release's images); the application is the same as in 0.13.1, and the work for 1.0 that is on `main` is not in it. Nothing changes for callers.

### Deploy: an image that cannot be pulled no longer stops the worker and the scheduler (#480, backport of #481)
The deploy of 0.13.1 failed because its arm64 images were missing from GHCR (#478). The worker, which used `Recreate` with event groups on, was down for nine minutes because its old pod was deleted before the new one could start. The scheduler did not run for forty minutes, also after the rollback, because the job created during the upgrade never left `ErrImagePull` and the CronJob's `concurrencyPolicy: Forbid` held back every later run. The scheduler's job now has a deadline, `scheduler.activeDeadlineSeconds` (480 s), after which a run that cannot pull its image or hangs is stopped and its job fails; a run that has not started 5 minutes after its time is skipped (`startingDeadlineSeconds: 300`), and a failed run is retried once (`backoffLimit: 1`). The worker rolls: the new pod starts before the old one stops (`worker.strategy`, `RollingUpdate` by default, with `Recreate` for a model volume that two pods cannot mount). `scripts/check_release_images.py X.Y.Z` checks, anonymously and with the standard library only, that both images of a tag can be pulled for linux/arm64, down to the platform manifest and its layers, and `docs/releasing.md` runs it before the deploy. The documented deploy takes the chart from the release tag and runs `helm upgrade` with `--rollback-on-failure --timeout 10m`.

**Upgrade notes**
- A scheduler job started before this upgrade has no deadline. If one is stuck, delete it (`kubectl delete job <name>`).
- The worker's new pod must stay up for 30 seconds (`minReadySeconds`) before the old one is stopped. A worker that fails later than that is not caught by the rollout; the verification in `docs/releasing.md` checks it.
- With event groups on, the worker now briefly runs a second pod, which requests 1 Gi of memory, beside the old one. Both mount the model volume, which works with an NFS, ReadWriteMany or `local-path` volume. With a volume that a second node cannot attach, set `worker.strategy=Recreate`.
- An upgrade with `--reuse-values` gets both new defaults from the template.

---

## [v0.13.1] — 2026-12-07

A maintenance release from the `release/0.13` branch, cut from v0.13.0. It carries dependency updates only; the work for 1.0 that is on `main` (the removal of the userspace, #438, and what followed) is not in it. Nothing changes for callers, and there are no upgrade steps.

### Dependency updates (#455–#458, #460–#464)
Python: openai 3.63, google-genai 3.7, google-auth 2.63.3, httpx2 2.17.1, uvicorn 0.55, bcrypt 5.1, and the OpenTelemetry packages 1.45.3 (instrumentation 0.66b3). UI: vue 3.5.47, vue-router 5.6.1, axios 1.22, dompurify 3.5.1, marked 18.4 and, for development, vite 8.4.1, `@vitejs/plugin-vue` 6.1.1, Playwright 1.65.2, prettier 3.10.2 and lint-staged 17.6.3. The MCP inspector image in `docker-compose.yml` is 2.18.0. `cryptography` stays at 50.0.2: atproto 0.0.75 requires `<51` (#459).

---

## [v0.13.0] — 2026-12-02

### Upgrading to v0.13.0
This release carries the work since v0.12.1 and the first part of the cleanup before 1.0 (#423–#426). Several interfaces change without a transition period; the entries below have the details.

**Before the deploy**
- **Back up the `userspaces` database.** Every userspace document loses its `llm_config` block, API keys included (#424). It cannot be undone. It happens in `tasks.init.run()`, which the worker runs when it starts and the scheduler at each run, so in a normal deploy within minutes; `python init_db.py` (the API's and MCP server's bootstrap) does not do it.
- **LLM purposes.** A purpose that came from a userspace's `llm_config` now comes from the model catalog or the environment default. List `annotation`, `chat`, `event_synthesis` and `social_export` in Helm `llm.purposes`, or check that `llm.provider` / `llm.model` serve them (#424).
- **`defaultUserspace`.** With more than one userspace document and no `DEFAULT_USERSPACE`, no default resolves: users may then use only their own userspaces, and an MCP tool called without a userspace fails (#399). Set `defaultUserspace` in the values (Docker Compose: `DEFAULT_USERSPACE`) if the deployment has more than one. It does not repair data stored without a userspace: feeds added through `POST /api/feeds`, conversations, and articles stored while no default resolved stay as they are. That is #429, after this release.
- **`mcpServer.command`.** A values file that runs `/app/create_dbs.sh` has to run `python init_db.py` instead (#423).

**What callers have to change**
- MCP: the Event and Trend tools, `forge_issue`, `measure_issue`, `seal_issue`, `migrate_agent_configs_userspace` and the `longevity` parameter are removed; use the Issue tools with `kind` (#424, #425). A tool refuses a userspace the caller may not use, and the user tools need an admin (#399).
- REST: `/api/agents` answers 403 for a userspace the caller may not use; the Issue lists show the Issues of the caller's userspaces and those stored without a userspace (#399). `POST` and `PATCH /api/userspaces` ignore `llm_config`, and the userspace routes no longer return it (#424). The old Issue names (`?longevity=`, `status=eternal`, `name` and `longevity` on create, `DELETE /api/issues/<id>/premises`) are still accepted in this release and go in 1.0 (#408).
- Event groups stay off unless switched on: Helm `eventGroups.enabled=true`, Docker Compose `EVENT_EMBEDDING_ENABLED=true` (#378).

**After the deploy**
- Check that no Issue carries an old field name (the start-up renames them, #408) and that the About page shows v0.13.0.
- Record the time of an article search in production (#387).

### Fixed: a read that failed was taken for an empty answer
Three places read CouchDB or the model and went on as if there were nothing when the read had failed. Found in a review of `main` before this release.

- **Cleanup deleted articles held by Issues.** When the Issues could not be read (an HTTP error, a timeout), the daily cleanup went on with no Issues, and every article older than `ARTICLE_EXPIRATION_DAYS` was deleted, those of an Issue too. It now stops and deletes nothing in that run. In every release so far.
- **Event groups: a batch was passed over while the model could not be loaded.** A batch was given up after twenty attempts (about 570 s), before a failed load of the model is tried again (600 s). It now waits until the model loads, when that round could not embed its articles because the model was not loaded; a batch that fails for another reason is still passed over, and one whose articles have no text is not waited on.
- **Event groups: a restart could skip articles.** The worker started from "now" whenever its place in the changes feed could not be read. Only a place that was never saved means that now; any other failure is tried again.

### 1.0 cleanup: which interfaces are stable, and the alias tools go (#425)
Part of the cleanup before 1.0.0 (#427). Since #375 much of the API has no user in this repository, and shipping it unmarked in 1.0 would have made it a promise. Every REST route and MCP tool now has a state, listed in [`docs/external-api.md`](docs/external-api.md#stability-in-10): **stable** (kept compatible from 1.0) or **experimental** (kept, but outside the promise). Stable are the routes the UI uses and the feed, Issue, article, staleness and annotation tools. Experimental are agents, sessions and approvals, `/api/userspaces`, `/api/mythology`, the `/mcp/*` routes, the Google and Entra logins, the user administration and agent configuration tools, and the routes no client in this repository calls (writing Issues, `/api/stats` and others). An experimental MCP tool says so in the first sentence of its description. A test keeps the list complete: a new route or tool without a state fails it.

The twelve Event and Trend alias tools, `search_events` and `search_trends` are removed, and so are the previous names of the Issue tools (`forge_issue`, `measure_issue`, `seal_issue`) and the `longevity` parameter of `list_issues` and `search_issues` (#408). The agent logic and the chat's instructions for an article use `create_issue`, `read_issue` and `update_issue` with `kind`. The agents `create_event_from_articles` and `add_articles_to_event` gave an article as a member by its document id; they now give its link, as a member is defined, so their Events show beside their articles and keep them from expiring. Events they made before keep the ids.

**Upgrade notes**
- MCP clients: use the Issue tools with `kind` instead of the removed ones. `add_event` → `create_issue(kind="event", members=[{"type": "article", "id": ...}])`; `add_trend` → `create_issue(kind="trend", members=[{"type": "issue", "id": ...}])`; `list_events` / `list_trends` → `list_issues(kind=...)`; `read_*` / `get_*` → `read_issue`; `update_*` → `update_issue(add_members=...)`; `delete_*` → `delete_issue`; `search_events` / `search_trends` → `search_issues(kind=...)`; `forge_issue`, `measure_issue`, `seal_issue` → `create_issue`, `update_issue`, `close_issue`; `longevity=` → `kind=`.
- An agent configuration whose `logic_module` is one of the built-in ones needs no change.

### 1.0 cleanup: the transition code is removed (#424)
Part of the cleanup before 1.0.0 (#427). Three transitions that finished long ago kept code that carried old data and old callers across them. A read-only check of production (2026-12-01, in #424) found no data that still needs it.

- **`namespace` → `userspace`.** Queries no longer ask for a document's userspace under the old field name `namespace` as well, and no code reads it. The migration of agent configurations to `userspace` and `owner_user_id`, which ran at every start of the agent orchestrator, is removed, with the MCP tool `migrate_agent_configs_userspace`.
- **MCP responses as strings.** Every tool has returned the response envelope since v0.8.0. The agents no longer accept a bare string as a successful answer, and `wrap_legacy_response()` is gone. The contract is now in [`docs/mcp-tool-responses.md`](docs/mcp-tool-responses.md); the migration guide moved to the archive.
- **LLM configuration in three layers.** A model comes from the catalog, or for a purpose the catalog does not list, from the environment default (`DEFAULT_LLM_PROVIDER`, `MODEL_NAME`, …). The `llm_config` block of a userspace document is no longer read, and `/api/userspaces` no longer takes one. The userspace a user gets at startup no longer copies LLM settings from the user's settings.

**Upgrade notes**
- List every purpose the deployment uses (`annotation`, `chat`, `event_synthesis`, `social_export`) in the Helm `llm.purposes`, or check that the environment default serves it. A purpose that came from a userspace's `llm_config` now comes from the environment default.
- MCP clients: the tool `migrate_agent_configs_userspace` no longer exists.
- `POST` and `PATCH /api/userspaces` ignore an `llm_config` field.
- At startup the `llm_config` block, API keys included, is removed from every userspace document. The userspace routes no longer return it, nor the Bluesky app password (they say `bluesky_configured` instead).

### 1.0 cleanup: dead files, manual test scripts and unused requirements (#423)
The first part of the cleanup before 1.0.0 (#427) removes what nothing used. `create_dbs.sh` said of itself that it would be removed in v0.5.0; `init_db.py` has been the one place that creates the databases since then, and the MCP server of the Helm chart now starts with it, as the one in Docker Compose already did. `build.sh`, `check_balance.py`, `helm/values-dev-internal.yaml`, `EXAMPLES.md` (it described HTTP Basic Auth) and the Vite template logo are gone. So are the scripts in `tests/` that were run by hand against a local stack, and the test that fetched a feed from the internet during the unit test run. The two tests of the `list_articles` MCP tool, removed long ago, go too: one tested a copy of its code inside the test, the other passed whether or not the server answered. Three test files named after a finished fix or after the Playwright sample are renamed for what they test.

`schedule`, `python-dateutil`, `starlette-prometheus`, `google-auth-oauthlib` and `msal` are no longer installed: nothing imports them and no other package needs them. `websockets` and `cryptography` stay, with a comment saying what needs them.

**Upgrade note:** a Helm values file that overrides `mcpServer.command` with `/app/create_dbs.sh && ...` has to change it to `python init_db.py && ...`; the script is no longer in the image.

### Userspaces: the MCP tools and the REST API check who may use one (#399)
An MCP tool took a `userspace` and worked on its data without asking whether the caller could use it: any authenticated caller could name any userspace, and any of them could list, add or promote users through the user tools. The rule is now the one the REST API already had for sessions, approvals and a single Issue (`can_access_userspace`): everyone may use the deployment's userspace, another userspace only its owner and admins. The MCP server's `AuthMiddleware` keeps the verified caller for the request (`mcp_service/caller.py`), and `validate_userspace()`, which every tool with a userspace calls, refuses a userspace the caller may not use before any data is read; the agent configuration tools, which did not call it, now do. The user tools need an admin (`admin_required`, error code `PERMISSION_DENIED`); the decorator `auth_required`, which checked nothing, is gone. Calls from inside the MCP server (the agents, through the in-process client) have no caller and are not restricted: an agent's userspace is checked when it is created. The chat forwards the user's token to the MCP server, so the userspace it injects into tool calls is checked too. `search_articles` and `get_recent_articles` still ignore their userspace, since the articles are one corpus. `reannotate_article` refuses an article of another userspace; an article without one belongs to the deployment's userspace. A userspace UUID is compared in its canonical form, however the caller writes it.

In the REST API, `/api/agents` (list, create, read, update, delete) answers 403 for a userspace the caller may not use; before, a user could create an agent in any userspace, and the agent then ran there with that userspace's data. `POST /api/issues` stores the deployment's userspace instead of the creating user's own id, which no list or Stream page looks at. `GET /api/issues` and `GET /api/issues/search` list only the Issues of the userspaces the caller may use (an anonymous reader, when public reading is on, the deployment's), as `GET /api/issues/<id>` already did; an Issue without a userspace stays visible. `POST /api/issues/<id>/share` posts with the Issue's userspace's Bluesky account and now needs that userspace. A user's own id counts as their userspace, as the migration made it (a userspace document with the user's id), so an Issue stored under it where no default resolves stays the user's. A deployment with one userspace behaves as before.

### Issues: plain names for their fields (#408)
An Issue's fields had names from rhetoric and mythology that hid what they hold, and one of them was wrong for it: a member of type `message` was an article, and in #407 that cost an Event its place in the stream. They are now plain words, in the stored documents, the REST API, the UI and the MCP tools: `logos` → `title`, `premises` → `members`, a member of type `message` → `article`, `born_at` / `passed_at` → `created_at` / `closed_at`, the status `eternal` → `closed`, and `longevity` with `transient`, `temporal` and `epic` → `kind` with `event`, `trend` and `epic`. The names live in `api/issue_fields.py`.

Every start (the API, the worker and each run of the scheduler) renames the Issues that still carry an old name (`rename_issue_fields()` in `tasks/init.py`). A partial index lists exactly those Issues, so once they are renamed the run reads nothing; an Issue that a pod of the previous release writes during an update is renamed by the next run of the scheduler. Where an Issue has both an old and a new name the new one is kept, except for members, whose two lists are joined. Until then the code reads such an Issue as if it were renamed: `api/db.py` gives every reader of the `issues` database (the REST API, the stream, the chat, the event grouping) the new names, and asks a projection for the old ones too; the MCP tools and the cleanup read through the same `rename_issue`. An update writes it back with the new names, so it keeps its members, its close time and the title the grouping gave it, and an Issue not yet renamed still keeps its articles. The API process's own scheduler loop renames at every round, as the CronJob does at every start. The cleanup no longer accepts an article member under the names `message` or `link`: there is one name, `article`.

In this release the REST API still takes the old names where callers send them: `GET /api/issues?longevity=` (read as `kind`, with the old values) and `status=eternal`; `POST /api/issues` with `name` and `longevity`; and `DELETE /api/issues/<id>/premises` beside the new `/members`. They go in 1.0. The MCP tools' old names (`forge_issue`, `measure_issue`, `seal_issue`) and their `longevity` parameter were to stay for one release too, but are already removed in this one (#425). Responses use the new names only (`title`, `kind`, `members_count`, `enriched_members`), as do the stream's Issue summaries and the members view.

### Stream: the side column scrolls as one
In the side column an article's summary, or an issue's description and articles, had its own area above the conversation, up to 45 % of the column's height, and the conversation scrolled in what was left. The text now opens the conversation and the two scroll as one area, from the column's header down to the message field, as the stream does beside it (`SubjectChat.vue` takes the text as its slot). Only the conversation is the live region. A stored conversation opens at its end, as before, so the summary is then above it; a new subject starts from the top. Headings in an answer are the size of the column's text.

### Event groups: new articles about one event become an Issue (#378, off by default)
The articles about one event from different publishers, across languages, form an event group, shown as a flag on the Stream page. The parts below are wired into the worker behind a switch that is off by default, so the application behaves as before until it is switched on. `tasks/event_groups.py` holds the rules a comparison on a month of stored articles arrived at (recorded in #378): two articles are linked by an embedding of title and summary together with their weighted word overlap, and links form groups that only ever grow, under conditions that keep neighbouring events apart. `tasks/event_embedding.py` computes the embedding with a small multilingual model (`paraphrase-multilingual-MiniLM-L12-v2`, run by `fastembed` on ONNX). It is off unless `EVENT_EMBEDDING_ENABLED` is true, and the model is downloaded at first use into `EMBEDDING_MODEL_DIR`, not built into the image. `fastembed` is a new dependency of the image (with `onnxruntime` and `numpy`).

`tasks/event_store.py` keeps what the grouping needs of the articles of the last six days (time, publisher, embedding, weighted words) in Redis, not on the article documents: articles are the highest-volume documents, and a write to one shows in the changes feed that the workers listen to. The records expire by themselves, and a missing Redis means only that there is nothing to compare with.

`tasks/event_issues.py` keeps a group that several publishers report as an Issue of the shortest kind (an Event), marked `origin: "event_group"`. Under `event` the Issue carries its articles, their span and the centroid of their embeddings (for linking Events into trends, #393); its members name the articles by link, as in other Issues. The Issue is also how a group is remembered between runs. Title, description, kind, status and visibility are set once and not written again, so a person can take an Event over; later runs only add articles. When two groups that each have an Issue merge, one Issue stays (one a person has taken over, else the older) and the other is deleted, or only marked as merged if a person had taken it over too. On 4 000 stored articles over six days, groups remembered through Issues were the same 309 groups as groups kept in memory.

`tasks/event_worker.py` wires the parts together in the worker pod. `EventGroupWorker` listens to the changes feed of the articles, as the annotation worker does, and for the new articles of a round computes the embedding and the weighted words, stores them, groups them with the articles of the last days and writes the Issues. It runs one grouping at a time per userspace, under a lock in Redis. An article the feed shows again (an annotation was written to it) is recognised and passed over, and nothing is written to an article document. Word weights are fitted once a day from the articles of the last 30 days (40 000 at most), read from the search index so that no article document is loaded. When Redis, CouchDB or the model is away the round is made again later, and a read that failed is never taken for an empty answer. A new article is put on a waiting list before it is stored and stays there until a run completes, so a round that is given up loses nothing. It starts from the present: articles stored before it was switched on are not grouped.

Switched on with `EVENT_EMBEDDING_ENABLED=true`, in Helm `eventGroups.enabled=true`; in Docker Compose the worker has the Redis connection and a model volume, and reads the same variable. That also gives the worker what it did not have: the Redis connection, a volume for the embedding model (a PersistentVolumeClaim of 2 Gi by default, so the model is downloaded once), a higher memory limit (2 Gi instead of 512 Mi, the model takes close to 1 GB) and the `Recreate` strategy, since the volume can be mounted by one pod. The cleanup treats an automatic Event that nobody has touched and no Trend refers to as working data: it does not keep its articles, which expire by `ARTICLE_EXPIRATION_DAYS` as other articles do, and it is deleted when its last article has passed that limit. An Event a person has taken over (renamed, described, given another kind, closed, published, or given or relieved of a member), or one a Trend refers to, is kept as any other Issue is. The stream asks, for every page of articles, which Issues hold them. CouchDB answered that by reading every Issue and testing its members, which grows with the Events the grouping makes. A view on the `issues` database (`members/by_member`) now answers it from an index, by the links of the page, and its value is what the stream shows of an Issue, so no Issue document is loaded; the trends of events are found through the same view. Where the view cannot be asked the stream reads the Issues as before. Start-up creates the view, and now also the `issues` database, which only the MCP server's start-up made. The lists of Issues leave the automatic Events out unless asked: `GET /api/issues`, `GET /api/issues/search` and the legacy `GET /mcp/events` take `include_automatic=true`, and the MCP tools `list_issues` and `search_issues`, which are what the agents read, take `include_automatic` (`list_events` and `search_events` took it too until #425 removed them). The filter is part of the query, so an Issue somebody made is not crowded out of a list by them. `GET /api/issues` is now a query read in pages of 1000 by `_id` instead of a read of the whole database: the answer is still the whole list, it no longer contains the design documents of the indexes, and a page that cannot be read gives 503 instead of a partial or empty list. `/api/mythology` needs no filter: it lists public Issues, and an automatic Event is public only if a person made it so. On the Stream page an article of an automatic Event shows its flag with the number of publishers that report it, and the popover and the side column say it was grouped automatically and that the grouping can be wrong; the members view now carries an Issue's `origin` and that count, so the stream still loads no Issue document. A conversation about such an Event gets its articles, earliest first, with publisher, time, title and summary, 20 articles and 150 characters of each at most (the cap of the issue agents), read on the server from the Issue's own list, not from the request; before this the model had only the articles' ids.

### The stream answers without Redis; every workload that ingests has it (#410)
The enrichment of the stream called the Redis client without checking that there was one, so without `REDIS_HOST` the stream answered 500 as soon as there were articles. A missing Redis is now a missing cache: the feed mappings are read from the database every time. Docker Compose gave the API no Redis although the stack runs one; it now has the same settings as the MCP server. In the Helm chart the worker had Redis only with `eventGroups.enabled` and the scheduler never, yet both ingest articles and then clear the stream cache, which they silently skipped: the stream could show a cached page until it expired. The settings are now one helper (`moirai.redisEnv`) that the API, the MCP server, the worker and the scheduler all include whenever `redis.enabled`.

### The cleanup deletes articles by `ARTICLE_EXPIRATION_DAYS` (#394)
The daily cleanup deleted unreferenced articles older than a hard-coded 30 days; `ARTICLE_EXPIRATION_DAYS` was read only at ingestion, so changing it changed what was stored, not what was deleted. Both now read the value in one place (`get_article_expiration_days()` in `api/db_config.py`, default 30). A value that is not a whole number of at least 1 falls back to the default, since a zero limit would delete every article. The cleanup compares the exact age, as ingestion does. The Helm chart passed the variable to the API only; the worker and the scheduler, which run the cleanup, and the MCP server, whose `read_feed` ingests, now receive it too, from the same `api.articleExpirationDays`. CI runs `helm lint`, and a test renders the chart and checks the four workloads. The 365 days of an unreferenced Event stay a constant, now named (`TRANSIENT_ISSUE_MAX_AGE_DAYS`).

### Article search is answered from an index (#387)
Search (#377) tested every article by loading it. In production (30 000 articles) a search took 19 to 30 seconds, longer than the 10 second request timeout, and the request was then repeated up to three times: a search for a word that matched nothing never completed. Narrowing it would not have helped, since articles expire after 30 days and nearly all of them are inside any useful time window.

The search now reads a Mango index that holds `published`, `title`, `summary` and `content` (`idx_search_text`), so CouchDB tests the text against the index and loads no document. It asks for the ids of the matches only, then fetches those documents in one request (`fetch_docs_by_ids`). Measured on the production database before release: 4 to 6 seconds for a rare word, a common word and a word that matches nothing. The search makes one attempt with a 20 second timeout (`query_couchdb` takes `use_index`, `timeout` and `retry`). What a search finds is unchanged.

A Mango index holds only the documents that have every indexed field, so an article without a `summary` or `content` would not be found, not even by its title. Three things keep every article in the index: `ArticleProcessor.store_article`, the one place that creates articles, writes an empty string for a text field that is absent or not a string; a partial index (`idx_search_gaps`) lists the articles where one is absent or not a string, and is normally empty; and every start gives those articles an empty string (`backfill_search_text` in `tasks/init.py`). A value that is not a string is replaced, not converted: it could not be searched, and it made the search answer 500 when its article matched. In production all 30 218 articles had the three fields when this was written, so the backfill changes nothing there.

Both indexes are created at start-up (`tasks/init.py`) and by `api/db_indexes.py`, with the same definitions. After deploy: CouchDB builds the search index on the first search, which took about 35 seconds in production, so the first search after the upgrade may fail once. Without the search index CouchDB falls back to the `published` index and a search still works, at the old speed. `tests/test_article_search_integration.py` runs the search against the CouchDB service of the CI `test` job: the index is chosen, no document is loaded, and the fallback answers.

---

## [v0.12.1] — 2026-11-25

### Stream: search (#377)
A logged-in reader can search from the Stream page's header. The results replace the list as the same rows, newest first, from every section and beyond the newest 200 of the stream; each row names its section, and its dots and "Discuss" work as in the stream. The query is in the address (`?q=`). Clearing it shows the stream as it was, without a reload or a request, and the background check for new articles and its badge pause while results are shown. An article opened in the side column stays open, with the message being written in it, when the search is changed, repeated or cleared. Without a login there is no search field and the query is ignored.

Backend: `GET /api/articles/search` takes `format=rss` and then answers with the items of `/api/stream.rss`. It searches the title, summary and content (it named a `description` field that articles do not have, so summaries were never searched) and returns the newest matches first; the order was undefined. A CouchDB error or timeout answers 503 instead of an empty result, so the page says that the search failed rather than that nothing matched (`query_couchdb` takes `raise_on_error` for this).

### Documentation follows the Stream-only UI
Documents about views that #375 removed are in `docs/archive/`: the Dashboard UX plan and its deployment notes, the two issue wizard documents and the pointer interaction design for the draggable chat. `AGENTS.md` no longer carries the mythology tables (Olympians, Titans, Zeitgeist); it states what Moirai is, the state of the UI and the rules that must not be missed, and points to `CLAUDE.md`, which is now the one place where conventions are written. `GEMINI.md` and `.github/copilot-instructions.md` point to the same two files instead of repeating them in older versions. The tutorials, `docs/architecture.md` and `docs/readme.md` describe the UI as it is (Stream, Login, Settings; the UI on port 8088; feeds in Settings), and `docs/observability-intervention-ui.md` says that its page design predates this UI.

### Stream: a side column for conversation, events and trends (#376)
A logged-in reader can open one subject beside the stream: an article ("Discuss" on its row) or an event or trend (the event and trend dots, or the list on an article). The column shows the subject, with the conversation about it below. Changing the subject or closing the column (the button, Escape or Back) neither reloads the page nor refetches the stream. The subject is in the address (`?open=issue:<id>`), the column follows the text direction, and on a narrow screen it covers the stream. A conversation is stored in the chat history and continues when its subject is opened again. Without a login the page offers none of this and makes no request beyond the stream's.

Backend: `/api/stream.rss` items name the article's events and trends from its issues, each with the issue id in a `moirai:id` attribute. Until now the feed read two fields nothing set, so the event and trend dots never appeared. A trend that holds events rather than articles is attached to the articles of those events. `GET /api/chat/history` takes `context_type` and `entity_id` to return the sessions of one subject. `GET /api/issues/<id>` now follows `ALLOW_PUBLIC_READ` like the issue list; it had no check. With `?expand=issues` it adds the issues it holds, each with its article links.

### CI: the test stack runs once per commit (#382)
A push to `main` started the Docker Compose stack and the Playwright suite twice (CI and Docker Dev Build), and a release tag a third time. The tests now run in `ci.yml` only, including the security API tests that the image workflows used to run. The development images are built by a `dev-images` job in `ci.yml` after the tests of the same run pass, and `docker-dev.yml` is gone. `docker-release.yml` waits for a successful CI run of the tagged commit instead of testing it again, and its build reads the registry build cache.

---

## [v0.12.0] — 2026-11-25

### The UI is the Stream page, Login and Settings (#375)
The Stream page is the part of Moirai that is in use. The Dashboard (Feeds, Articles, Events and Trends columns), Lifespan, Chat and the contextual chat, Agents, Sessions and Mythology views are removed from the frontend, with their components, stores and tests. Their paths redirect to the stream. The backend is unchanged: the API routes, the MCP server, issues, chat history and agents remain, and functions return as parts of the Stream page (#376 to #379).

Feed management moves to a **Feeds** tab in Settings (`FeedManager.vue`): list and search, add by bulk or OPML import, rename, delete, refresh, and the section select. Choosing a feed to filter the article column, and chat about a feed, went with the Dashboard.

---

## [v0.11.5] — 2026-11-25

### Stream: several sections at once, in one menu (#344)
The Stream page's header row had five buttons (density, grouping, theme, RSS, refresh) and a row of single-choice section tabs below it. The row now holds Refresh and one menu button. The menu has the sections as checkboxes, the view choices, the theme and *RSS for this view*. The sections in effect are named next to the article count. The choice is kept in the page's URL (`#/stream?sections=sports,culture`) and in the browser, so it survives a reload and a view can be shared. Decisions taken on the issue: a first visit opens on Top stories only, unticking the last section shows the whole stream, and Refresh stays on the row.

`/api/stream.rss?section=` takes several sections, comma-separated, and queries them with `$in`. All four, or none, is the whole stream; an unknown name is still a 400. Each choice has one Redis key whatever its order (`stream_rss_items:sports,culture`), and `STREAM_CACHE_KEYS` lists every combination, so ingestion still clears them all with one `DEL`.

---

## [v0.11.4] — 2026-11-25

### The Mythology page no longer loads every article (#369)
`GET /api/mythology` read the `articles`, `feeds` and `issues` databases whole, with document bodies, to count them and pick out the public issues. With about 30 000 articles one request took an API pod past its 512Mi limit, and the pod was OOMKilled in production on 2026-11-25. The stats now come from `count_docs()` (`api/db.py`), which reads the database info and the design-document index, and the public issues from a `_find` on `public: true`. `fetch_from_couchdb()` now refuses a whole-database read of `articles`.

### `/mcp` REST routes are admin-only; `/mcp/articles` is bounded (#369)
The `/mcp` blueprint (articles, events, trends) had no authentication. Every route now requires admin credentials (JWT or Basic): the routes take a `userspace` from the caller without an ownership check, and admins may act on every userspace. The Helm chart's nginx forwards only `/api`, so the routes were reachable only inside the cluster, and nothing in the repository calls them. `GET /mcp/articles` read every article and filtered in Python. It is now a sorted Mango query with `limit` (default 100, at most 1000), applies `since` in the selector, and allows 30 requests per minute.

### Spans are no longer printed to stdout by default (#369)
The API and the MCP server exported every OpenTelemetry span, health probes included, to stdout as multi-line JSON. `OTEL_TRACES_EXPORTER` now chooses the exporter: `none` (default), `console`, or `otlp` (OTLP/HTTP to `OTEL_EXPORTER_OTLP_ENDPOINT`). Instrumentation still runs, so turning the exporter on needs only the variable.

### Dependency updates (#366, #367, #368)
openai 3.57, pydantic 2.14.4, ruff 0.17.6 (the pre-commit hook follows), google-auth 2.63 and, in the UI, vue 3.5.46. `tenacity` stays at 9.1.4: google-genai, up to 3.6.1, requires `<9.2`. A Dependabot ignore rule keeps `tenacity >= 9.2` out of its PRs until that cap is lifted.

---

## [v0.11.3] — 2026-11-24

### Agents can call tools (#361)
The orchestrator gave agent logic the MCP server object itself, whose `call_tool` is a coroutine that takes the arguments as one dict and returns a protocol result. Agent logic calls `call_tool(name, **kwargs)` synchronously and reads the tool's `MCPResponse` dict, so every tool call from a scheduled or `ON_NEW_ARTICLE` agent raised a TypeError. This had been so since the orchestrator was introduced. `mcp_service/local_client.py` adds `InProcessMCPClient`, which runs the tool in the server's own process and returns the tool's own dict; failures the SDK raises (unknown tool, invalid arguments, an exception in the tool) come back as error envelopes. After the upgrade, agents that call tools start doing so: check the first run of each enabled agent in the session log.

### MCP Python SDK 2.x (#339, #361)
`mcp` moves from 1.30 to 2.3. The server class `FastMCP` is now `MCPServer`; the SSE transport, its `/sse` and `/messages/` endpoints, the tool decorator and the Host-header check behave as before. The chat client reads the renamed result fields (`input_schema`, `is_error`) and builds its HTTP client on `httpx2`, which the SDK's transports now use. A 1.x client can talk to the 2.x server and the reverse, so API and MCP pods can roll in either order.

### Keyboard access and labels in the UI (#321, #360)
Selectable rows and cards (issues, feeds, chat sessions, agent sessions) can be reached with Tab and activated with Enter or Space. Expand triggers and the Settings and Lifespan section headings are real buttons with `aria-expanded`. Inputs without a label have one. Modals close on Escape, and on a press that starts on the overlay rather than a click that ends there, so a text selection dragged out of an input no longer closes the modal. The scheduler log panel is a native `<dialog>`. The cards are focus stops without a role; a separate selection control is tracked in #364.

### Section backfill runs only when owed (#324, #358)
The worker ran the section backfill at every start, paging through every article with its body (about 30 000 documents) even when nothing needed changing. A `config/section_backfill` marker now records a complete scan together with `SECTION_RULES_VERSION` (`tasks/sections.py`); with a current marker a start makes three requests and files only articles that have no section. Bump the version when a sectioning rule changes. The first worker start after this upgrade scans once and writes the marker.

### CouchDB connections are reused (#353, #354)
The API and the MCP server send CouchDB requests through one pooled `requests.Session` per process instead of opening a connection per call. In production a hand-made, stale EndpointSlice had left three dead addresses behind the CouchDB service name, and with a new connection per request about half of all calls waited ~3 s on one of them; the slice has been removed, and connection reuse keeps a single bad address from taxing every request.

### passlib replaced by bcrypt (#337, #357)
Password hashing moves from `passlib.hash.bcrypt` to the `bcrypt` package directly (`api/passwords.py`). passlib 1.7.4 is unmaintained, breaks with bcrypt 5 and imports the `crypt` module that Python 3.13 removed, which was the last blocker for 3.13. Stored hashes are the same `$2b$` format and keep verifying; passwords longer than 72 bytes are truncated as passlib did.

### Gemini model list works (#357)
`GeminiProvider.list_models()` read `supported_generation_methods`, a field of the older google-generativeai SDK that google-genai does not have (there it is `supported_actions`), so listing Gemini models raised for every model. The unit test used mocks that accept any attribute; it now builds real SDK objects.

### Dependency updates (#357, #362, #332)
Supersedes Dependabot PRs #333–#338, #340–#342 and #348. Major versions: openai 3.53, google-genai 3.6 (with websockets 17.4, which google-genai 1.x capped), redis-py 8.1 and the Redis 8 image, gunicorn 27, structlog 26, python-dateutil 4, bcrypt 5. Minor and patch: pydantic 2.14, starlette 1.10, uvicorn 0.54 and others. `tenacity` stays at 9.1.4 because google-genai requires `<9.2`. ruff moves to 0.17.5 with its rule selection pinned to the previous defaults (`E4`, `E7`, `E9`, `F`): 0.17 widened the defaults to several hundred rules. `mcp` 2.x is covered above. In the UI, `dompurify` 3.4.18.

### Pinned images and the CouchDB default (#318, #347, #355, #356)
`docker-compose.yml`, CI and the Helm values no longer use floating image tags (nginx, MCP inspector, CouchDB), and the workflows take the Node version from `ui/.nvmrc` (26). The chart defaults CouchDB to 3.5.3, the version CI and compose test against. An existing release upgraded with `--reuse-values` keeps its CouchDB image; the production upgrade from 3.3.3 is a separate procedure in #355.

### UI internals (#319, #351, #352, #359)
The Events, Trends and Lifespan views share their issue-list logic in `ui/src/composables/useIssueList.ts`. Deliberate fire-and-forget calls are marked `void`. No behaviour change intended.

### Developer setup (#323, #350)
`yarn install` in `ui/` installs the one git hook, `.husky/pre-commit` (prettier on staged UI files; black and ruff through `pre-commit` when Python or YAML is staged). `README.md` has the first-time setup steps. Do not run `pre-commit install`.

---

## [v0.11.2] — 2026-11-20

### Stream page shows articles again (#343)
Since v0.11.0 the Stream page listed no articles in any section. `/api/stream.rss` wrote the request URL into the feed's `<atom:link href>` unescaped, so the `&` between two query parameters made the document malformed XML, and the page always sends two (`limit` and `section`). Every value interpolated into the channel header is now escaped, and the route tests parse the feed as XML for each section with the page's own query. The Redis cache now holds only the feed's items, under new `stream_rss_items…` keys: the channel header, which carries the request's own URL, is built for every response, so a cached feed no longer answers with the self link of whichever request filled the cache, and no malformed document cached by v0.11.1 is served after the upgrade.

### Python pins in requirements files (#317)
The pip pins move from `environment.yml` / `environment-prod.yml` into `requirements.txt` (runtime) and `requirements-dev.txt` (runtime plus test and lint tooling); both conda environments install from them. Dependabot's pip ecosystem reads these files, which it could not do with the environment files, so Python updates and advisories now arrive as PRs. No version changes.

### Build and CI hardening (#320)
Workflows install UI dependencies with `yarn install --immutable` and lifecycle scripts disabled, run Playwright through the locked dependency instead of `npx`, and have job timeouts. `api/Dockerfile` drops a no-op `pip install` and asserts the mode of `/tmp` instead of re-granting it. SonarCloud vulnerabilities go from 21 to 0.

### Docs (#322)
`docs/releasing.md` describes the release flow in use (release PR into `main`, tag, image build, GitHub Release, deploy, verify). `ROADMAP.md` lists what shipped in v0.9–v0.11.

---

## [v0.11.1] — 2026-11-20

### Re-filed articles without annotations are annotated
In v0.11.0 the annotation worker skipped every stored article that the section backfill re-filed, so legacy articles that had never been annotated stayed that way. It now skips only those that already carry annotations; the rest go through the normal annotation path on the first worker start after the upgrade (one LLM call per unannotated stored article, once). `store_annotation` carries the re-filing stamp over to the revision it writes, so annotating a backlog article still does not dispatch `ON_NEW_ARTICLE` agents for it.

### Python 3.12 (#315)
The backend moves from Python 3.10, which reached end of life in October 2026, to 3.12. Both conda environments, the ruff target and the image-pruning paths in `api/Dockerfile` follow. No dependency pins change; unpinned transitive packages that 3.10 held back (filelock, dnspython) resolve to their fixed releases. 3.13 is blocked by `passlib` 1.7.4, which imports the removed `crypt` module. Local environments need recreating from `environment.yml`.

### CI tests the pinned dependency versions (#316)
`ci.yml` and `security.yml` reinstalled `google-genai` 1.3.0 and `google-auth` 2.38.0 with pip after creating the conda environment, below the pinned 1.7.0 and 2.49.1. The step is gone; CI prints the versions it resolved.

### Formatting is enforced (#314)
The codebase is formatted once with `black` and `prettier`, and CI now fails on unformatted code (`black --check`, `prettier --check`). Pre-commit pins black and ruff to the versions in `environment.yml`; the `ruff-format` hook is dropped because it and black reformat each other's output.

---

## [v0.11.0] — 2026-11-20

### Stream sections (#266)
The Stream page is split into four newspaper-style tabs: Top stories (open on load), Sports, Culture and Business. This is a fixed editorial split of the flow, not a reader-composed filter; the Stream model (no search, no inbox semantics) is unchanged. Every article gets exactly one `section` at ingestion (`tasks/sections.py`): a section-specific feed category wins, then the article URL (`hs.fi/urheilu/…`, `kauppalehti.fi`), then the closed annotation topic vocabulary from #249, else `main`. The deciding signal is stored as `section_source` so the asynchronous annotation never overrides a feed or URL decision. `GET /api/stream.rss?section=` filters the stream, each item carries `<category domain="section">`, the Redis cache is keyed per section and a `(section, published)` Mango index is created at startup; the unparameterised endpoint is unchanged apart from the added category. Admins pick a feed's section from a dropdown on the Feeds column (`PUT /api/feeds/<id>` accepts `category`). Existing articles are filed by a backfill (`scripts/backfill_sections.py`) that the worker runs in the background at every start; it pages through the database, writes only changed articles with `_bulk_docs` and retries write conflicts.

Re-filing a stored article is not a new article. The backfill and the feed re-file stamp the revision they write (`section_rewrite_gen`), and the two `articles/_changes` consumers, the agent orchestrator and the annotation worker, skip exactly that revision. Without it the first worker start after the upgrade would have dispatched every `ON_NEW_ARTICLE` agent over the whole backlog. Changing a feed's category re-files its stored articles whether the change comes through `PUT /api/feeds/<id>` or the MCP `update_feed_category` tool. `PUT /api/feeds/<id>` now rejects a body with none of `title`, `new_url`, `category`.

### Stream page uses the stream.rss cache (#308)
`GET /api/stream.rss` was cached in Redis only for `limit=100`, but the Stream page requests `limit=200`, so every poll and tab switch queried CouchDB. The cache key now comes from `stream_cache_key(section, limit)` over a closed set of limits (100 and 200), and `STREAM_CACHE_KEYS` lists every combination so ingestion, annotation, deletion and re-filing invalidate them all.

### Dependency updates (#310)
Supersedes Dependabot PRs #303–#307: axios 1.21.1, marked 18.2.0, vue-router 5.5.0, `@vitejs/plugin-vue` 6.0.11, prettier 3.10.1, vite 8.3.8 and the miniforge3 26.9.4-2 builder image.

---

## [v0.10.2] — 2026-11-05

### Security and dependency updates (#297)
Supersedes Dependabot PRs #290–#296 (axios, marked, follow-redirects, UI dev tooling, nginx / debian / miniforge3 base images) and fixes Python advisories that Dependabot cannot raise PRs for, because its pip ecosystem does not read `environment*.yml`. Python pins move to the newest releases that still support Python 3.10: mcp 1.30.0 (stays on 1.x), starlette 1.7.0, PyJWT 2.15.1, cryptography 50.0.2 (with msal 1.39.0 and atproto 0.0.73, whose caps blocked it), requests 2.34.2, bleach 6.4.0, opentelemetry 1.45.2 / 0.66b2. The UI drops the deprecated `@types/dompurify` stub and refreshes node-gyp, which removes the vulnerable glob / minimatch chain; `yarn npm audit` is clean. Transitive filelock and dnspython fixes need Python 3.11 and remain open.

This release also carries the v0.10.1 cleanup paging fix (#288), whose images were never built because v0.10.1 was not tagged.

---

## [v0.10.1] — 2026-10-31

### Fixes
- Article cleanup reads the `articles` database in pages of 1000 instead of one `_all_docs?include_docs=true` request (#288). At 30-day retention that request returned ~30k docs and 54 MB of JSON on every scheduler CronJob run, enough to OOM-kill the scheduler in production (2026-10-29). Peak RSS is now ~60 MB against production data; deletion rules are unchanged.

---

## [v0.10.0] — 2026-10-27

### Scheduler bounded feed-fetch pool and configurable resources (#246)
`_process_feeds` in `tasks/scheduler.py` previously spawned one unbounded thread per feed simultaneously, buffering every feed body in memory at once and causing periodic `OOMKilled` (exit code 137) restarts of the `scheduler` CronJob at 512Mi. Feed fetching now runs through a bounded `ThreadPoolExecutor` (`SCHEDULER_MAX_WORKERS`, default 4, Helm `scheduler.maxWorkers`), `FetchFeedTask` sends conditional `If-None-Match` / `If-Modified-Since` headers when `etag` / `last_modified` are stored on the feed document and skips unchanged `304 Not Modified` feeds, and `scheduler-cronjob.yaml` reads `scheduler.resources` from Helm values (raised to `1Gi` limit in `values-release.yaml`, matching the worker).

### Model catalog editable in the admin UI
Changing which model serves a purpose needed a Helm values change and an upgrade. Admins now edit the catalog on Settings → System Settings → Model Catalog: models (provider, model, endpoint, API key variable, languages, capabilities) and an ordered model list per purpose. The catalog is stored in `config/llm_catalog` and replaces the Helm one while it exists; "Reset to Helm values" deletes it. Every service re-reads it within 30 seconds and keeps the last known catalog if CouchDB is unreachable. `PUT /api/llm/catalog` validates the whole catalog (`LlmCatalogUpdateRequest`): known providers and capabilities, an endpoint for Ollama, purposes only naming entries with the capability they need, and API key variables restricted to `*_API_KEY` names so an edit cannot hand another secret to a provider.

### Single implicit userspace, step 3: UI and REST API
The Agents and Sessions pages no longer ask for a userspace; the REST API fills in the deployment default. `/api/agents`, `/api/sessions` (non-admin callers) and `/api/approvals/pending` default a missing `userspace` to it, and `POST /api/agents` stores it when the payload has none. Access checks go through `can_access_userspace()`: any authenticated user may use the default userspace, other (legacy) userspaces stay limited to their owner and admins. Chat resolves its LLM config and MCP tool scope from the default userspace instead of the caller's user id, so a user who signs in through GitHub, Google or Entra works on the same data as the admin account.

### Single implicit userspace, step 2: optional MCP `userspace`
The `userspace` argument of the feed, issue, search, annotation, staleness and social-export MCP tools is now optional. When it is empty, `resolve_userspace()` in `mcp_service/core.py` substitutes the deployment default (`DEFAULT_USERSPACE`, or the only userspace document), so MCP clients no longer need to know a UUID. Agent-config tools still require it. `social_export.py` imported `validate_userspace` from the wrong module; the import is fixed (the module is still not registered in `mcp_service/main.py`).

### Model catalog for chat, agents and social export
The catalog's purposes now cover every LLM call: `event_synthesis` (event-creating and -updating agents, with per-call fallback through the listed entries), `chat` and `social_export` (first entry). `resolve_llm_config(userspace, purpose)` returns the catalog entry as an `llm_config` dict and falls back to the userspace document when the purpose is not listed, so deployments without a catalog are unchanged. Agent `llm_model_config`, stored but ignored until now, can pin one entry with `catalog_entry`. Session logs redact API keys inside fallbacks too.

### Model catalog for annotation
Which model served which job was spread over env vars with purpose-specific names (`ANNOTATION_OLLAMA_BASE_URL`, `MODEL_NAME`, ...), and the dedicated annotation tier could only be Ollama. `api/llm/catalog.py` adds a deployment-wide catalog: named entries (provider, endpoint, model, capabilities, languages) and purposes mapping to ordered fallback lists, set in Helm as `llm.catalog` / `llm.purposes` and read from `LLM_CATALOG_FILE`. The annotator now resolves its backends through the `annotation` purpose, so any provider, including AISA, can be a tier. Without a catalog the legacy env vars are synthesised into the same entries, and the rendered chart is unchanged. Chat and agents move onto purposes in a follow-up; Moirai is single-tenant, so there is no per-userspace model layer.

### Single implicit userspace, step 1
Moirai was designed multi-tenant, but it runs as one person's deployment and the dashboard REST API never filtered by userspace anyway. Multi-tenancy is being dismantled: everything belongs to one default userspace, and LLM configuration becomes deployment-level (AISA handles inference cost protection). This first step adds `get_default_userspace()` (`DEFAULT_USERSPACE` env, Helm `defaultUserspace`, falling back to the only document in `userspaces`). Scheduled ingestion now stamps articles with it: articles stored by the enrichment worker had no `userspace` field, so `ON_NEW_ARTICLE` agents silently skipped every article not fetched through the MCP `read_feed` tool. The orchestrator also routes any article still lacking a `userspace` (older articles, or a failed lookup at write time) to the default userspace. The unreachable per-owner `GET /api/userspaces` handler in `api/userspace_routes.py` (shadowed by the one in `api/routes.py`) is removed.

---

## [v0.9.1] — 2026-10-23

### AISA key read from a mounted Secret (#272)
The chart wired the AISA key as the env var `AISA_API_KEY`, which Kubernetes never refreshes: a week after an AISA rotation (the grace period), every call would fail 401 until the pods restarted. The only remedy was `aisa.reloader`, which needs Stakater Reloader in the cluster. With `aisa.enabled`, the chart now mounts the Secret into api, worker, mcp-server and scheduler pods and sets `AISA_API_KEY_FILE` (`aisa.keyFile: true` by default, mount path `aisa.keyMountPath`); `api/llm/aisa.py` already re-reads the file on every request. `aisa.keyFile: false` keeps the env form. The README names the Reloader dependency.

### Re-annotation at backlog scale (#273)
`scripts/reannotate_outdated.py` was shaped for hundreds of articles; production had 25 008 behind version 2 at ~18 s each, with no count, progress or ETA. The script now reports the outdated count up front and the remaining count at the end (from a new `annotation/by_version` reduce view, seconds instead of an 11-minute listing), logs `done/total, rate, ETA` every `--progress-every` articles, and accepts `--concurrency N` (default 1, unchanged behaviour). `--dry-run` now only counts; add `--list` for ids. The docs state what was always true: finished articles are stamped and never revisited, so the job can be stopped and resumed at will.

### Fixes
- API image sets `PYTHONPATH=/app`, so scripts under `scripts/` import `api` and `tasks` however they are started. Documented commands use the module form, e.g. `python -m scripts.reannotate_outdated` (the path form failed with `ModuleNotFoundError: No module named 'api'` in 0.9.0).

---

## [v0.9.0] — 2026-10-22

### AISA in-cluster inference proxy as an LLM provider
`aisa` joins ollama, openai and gemini as a fourth, additive LLM provider. AISA is an in-cluster OpenAI-compatible proxy that reconciles a Secret with the `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `OPENAI_MODEL` contract into the app namespace. Direct providers and their keys are untouched and never routed through AISA.

- Resolution lives in `api/llm/aisa.py` (`AISA_*` env vars, with the standard `OPENAI_*` Secret names accepted as fallbacks).
- Helm: `aisa.enabled`, `aisa.secretName`, `aisa.defaultModel` and an optional Reloader annotation for key rotation. Disabled renders unchanged.
- UI: AISA option in Settings and the chat provider selectors; models are listed without a user key.
- See `docs/llm-configuration.md`.

### Annotation: closed topic vocabulary (#249, #268)
Production tagged a Finnish death notice `politics` / `security` from a single identity term. Topics are now restricted to a fixed `TOPIC_VOCABULARY` (with aliases such as `tech` → `technology`), and the prompt states that topics describe what the article is about, not the group membership of people mentioned. Unknown labels are dropped, falling back to `general`.

- Every annotation stores `annotation_version` (now `2`).
- `scripts/reannotate_outdated.py` regenerates annotations behind the current version (`--dry-run`, `--limit`, `--userspace`). Run it in the worker pod after deploying; the worker never revisits already-annotated articles.

### Docs
- Roadmap entry and design for Stream sections (`docs/stream-sections.md`, #266).

---

## [v0.5.2] — 2026-02-24

### Service Decoupling (Scheduler and Worker split from API)
The API process previously launched the enrichment worker and scheduler as background threads via a Gunicorn `on_starting` hook. This prevented the API from being scaled horizontally.

The background tasks are now separate processes with dedicated entrypoints:
- `run_worker.py` — long-running enrichment worker (CouchDB changes-feed listener).
- `run_scheduler.py` — single-run feed fetcher, designed to be called by a CronJob.

In Docker Compose a `worker` service runs `run_worker.py`. In Kubernetes a `worker` Deployment (single replica) and a `scheduler` CronJob handle the same responsibilities. The API Deployment is now stateless and can be scaled freely via `api.replicaCount`.

### Issues Model ("The Fates" — 2nd iteration domain model)
The `events` and `trends` abstractions were replaced with a unified **Issue** model. Rather than a fixed two-level hierarchy (events group articles, trends group events), Issues are now emergent observations with a **longevity scale**:

- `transient` — high-frequency, short-lived signal bursts.
- `temporal` — sustained patterns that persist across time.
- `epic` — foundational, long-running arcs.

Issues have a **lifecycle**: `active` (currently observed) → `eternal` (passed; immutable historical record).

MCP tools reflect this model: `forge_issue` (Clotho), `measure_issue` (Lachesis), `seal_issue` (Atropos), `list_issues`. Legacy `add_event` / `add_trend` tool aliases are preserved for compatibility and redirect to the `issues` database with appropriate longevity values.

Data is stored in a unified `issues` CouchDB database.

### MCP Metrics Port Split
The MCP server now exposes its Prometheus metrics on a dedicated port, separate from the main SSE endpoint.

---

## [v0.4.0] — 2025

- Renamed namespaces to **userspaces**.
- UI/API container split: dedicated `api` and `ui` Docker images, coordinated by an Nginx reverse proxy.
- Helm chart restructured to support independent `api`, `ui`, and `nginx` deployments.
- JWT authentication replacing HTTP Basic Auth.
- Async enrichment pipeline: `FetchFeedTask` stores raw content only; `EnrichmentWorker` processes it asynchronously via CouchDB `_changes`.
- CouchDB MapReduce views for stats (`by_language`, feed `health`).

## [v0.3.x]

- MCP server introduced (FastMCP / SSE).
- Agent-centric architecture: external agents drive ingestion and synthesis via MCP tools.
- Multi-namespace (userspace) isolation.

## [v0.2.0]

- Events and Trends synthesis layer added.
- CouchDB as primary data store.

## [v0.1.0]

- Initial release: RSS feed ingestion, article storage, Flask API, Vue.js dashboard.
