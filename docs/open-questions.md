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
| Q9 | **By what address can a post link to an Issue?** The person sharing an Issue chooses whether the post carries a link (Q2), which needs an address a reader outside the deployment can open. A public Issue is served by `GET /api/mythology`, but it has had no page since #375. | #474 | The link option of #474; without an address there is no link and no option | Find out when #474 is built; a page for a public Issue would be work of its own. |
| Q4 | **Do the articles of nested Issues count when an Issue is shared?** The post is written from the articles the Issue holds itself. A Trend that holds only Events gives the model no article titles. | #476 | The quality of a Trend's post; #474 | Include them, up to the same limit of ten, when #474 gives Trends a share action. |

### Storage

| | Question | Comes from | Waits for it | Suggestion |
|---|---|---|---|---|
| Q5 | **Does a Mango `$in` on `articles.link` use the index?** #476 asks for each link by equality (up to ten queries; since #482 up to thirty, walking from the newest member) on the understanding that `$in` is filtered in memory. This was not measured against a real CouchDB. | #476, #482 | Nothing blocks; one query would be simpler if it is as fast | Measure once on the production database (`_explain` and the time of both forms) and write the result to #476 or a follow-up. |

### Releases and dependencies

| | Question | Comes from | Waits for it | Suggestion |
|---|---|---|---|---|
| Q8 | **When is the branch `feat/share-article-bluesky-379` deleted?** Its pull request (#472) was closed in favour of #471; the branch is kept as reference for the Issue half of #474. | #472 | Nothing | Delete it when #474 is merged or decided against. |

## Answered

| | Question | Answer | Date | Recorded in |
|---|---|---|---|---|
| Q3 | **Is `publish_to_bluesky` removed or served?** | Served, as an experimental tool for admins; an agent inside the server may call it, and posts without review unless its config has `require_approval`. | 2026-12-11 | #475 |
| Q1 | **May the server still post a text for an Issue that nobody has reviewed?** | Yes. A request without `text` keeps working; the review step is added beside it, not instead of it. | 2026-12-11 | #474 |
| Q2 | **Does the post of an Event or a Trend carry a link, and to what?** | The person sharing chooses, if the Issue has an address a reader outside can open; otherwise no link and no option. The address is Q9. | 2026-12-11 | #474 |
| Q6 | **Is the fix of #473 part of 1.0?** | Yes: #476 was merged before 1.0, and #471 rebases over it. | 2026-12-11 | #476 |
| Q7 | **What happens to the `cryptography` 51 update?** | #459 was closed; Dependabot ignores `cryptography` 51 and later until `atproto` allows it. | 2026-12-11 | #484 |
