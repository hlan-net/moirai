# Open questions

Decisions that are not yet taken, in one place. A question is here when work is waiting for an answer, or when the answer would change what is built. What is planned is in [`ROADMAP.md`](../ROADMAP.md); the detail of each question is in the issue or pull request it names.

## How this list is kept

- **A question gets a number** (`Q1`, `Q2`, ...) that is never reused, so that an issue or a commit can name it.
- **A question has an owner of the answer** and says what waits for it. A question that nothing waits for belongs in an issue, not here.
- **When it is answered**, the row moves to [Answered](#answered) with the date and the decision in one sentence, and the decision is written where the work is (the issue, the pull request or `ROADMAP.md`). The list is not the record of the decision, only the way to it.
- **"Suggestion"** is the view of whoever wrote the row, not a decision.

## Open

### Sharing to Bluesky

| | Question | Comes from | Waits for it | Suggestion |
|---|---|---|---|---|
| Q1 | **May the server still post a text for an Issue that nobody has reviewed?** `POST /api/issues/<id>/share` without `text` generates a post and sends it in one call. When the review step comes to Issues, such a request can keep working or be refused. | #474 | #474 | Refuse it from 1.0 on: the plan of #379 says the server never posts a text the reader has not seen, and the UI has no caller of the one-call form. |
| Q2 | **Does the post of an Event or a Trend carry a link, and to what?** An article's post holds the article's link. An Issue has no address of its own outside the deployment. | #474 | #474 | Text only, until an Issue has a public page. |
| Q3 | **Is `publish_to_bluesky` removed or served?** The MCP tool is defined and named in the approval gate's documentation, but the MCP server has never registered it. Serving it lets an agent post in public from the deployment's one account. | #475 | #475; the tool's half of #476 is unreachable until then | Remove it: the owner's decision of 2026-12-08 on #379 is that an admin shares after reviewing the text. |
| Q4 | **Do the articles of nested Issues count when an Issue is shared?** The post is written from the articles the Issue holds itself. A Trend that holds only Events gives the model no article titles. | #476 | The quality of a Trend's post; #474 | Include them, up to the same limit of ten, when #474 gives Trends a share action. |

### Storage

| | Question | Comes from | Waits for it | Suggestion |
|---|---|---|---|---|
| Q5 | **Does a Mango `$in` on `articles.link` use the index?** #476 asks for each link by equality (up to ten queries) on the understanding that `$in` is filtered in memory. This was not measured against a real CouchDB. | #476 | Nothing blocks; one query would be simpler if it is as fast | Measure once on the production database (`_explain` and the time of both forms) and write the result to #476 or a follow-up. |

### Releases and dependencies

| | Question | Comes from | Waits for it | Suggestion |
|---|---|---|---|---|
| Q6 | **Is the fix of #473 part of 1.0?** #471 waits until 1.0.0 is released; #476 repairs the Issue share that is already on `main`. Both create the index `link-index`, so the second to merge has a small conflict in `tasks/init.py`. | #476, #471 | The merge of #476 | Merge #476 before 1.0: it is a fix of shipped behaviour, and #471 then rebases over it. |
| Q7 | **What happens to the `cryptography` 51 update?** #459 cannot install: `atproto==0.0.75` requires `cryptography<51`. Dependabot will keep the pull request open and red. | #459 | #459 | Close it with an ignore rule for `cryptography` 51 until `atproto` allows it; Dependabot opens a new one after that. |
| Q8 | **When is the branch `feat/share-article-bluesky-379` deleted?** Its pull request (#472) was closed in favour of #471; the branch is kept as reference for the Issue half of #474. | #472 | Nothing | Delete it when #474 is merged or decided against. |

## Answered

| | Question | Answer | Date | Recorded in |
|---|---|---|---|---|
| | *(none yet)* | | | |
