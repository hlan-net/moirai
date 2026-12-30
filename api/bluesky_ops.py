"""
Bluesky social export helpers.

Provides LLM-based post generation and atproto Client posting.
Used by the two Issue routes (POST /api/issues/<id>/share/preview and
/share, #474), the two article routes (POST /api/articles/share/preview and
/share, #379) and the publish_to_bluesky MCP tool.
"""

import logging
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable, NamedTuple, Optional

from api.db import fetch_from_couchdb, put_couchdb_doc_if_current

logger = logging.getLogger(__name__)

BLUESKY_MAX_CHARS = 300
# What ingestion stores as the language of an article it could not tell.
UNKNOWN_LANGUAGE = "xx"


def bluesky_credentials() -> tuple[str, str]:
    """The deployment's Bluesky account: BLUESKY_HANDLE and BLUESKY_APP_PASSWORD.

    From the environment (a Secret in Helm), as the LLM keys are since #424;
    they were on the userspace document before #438. Empty when not set.
    """
    return (
        os.environ.get("BLUESKY_HANDLE", "").strip(),
        os.environ.get("BLUESKY_APP_PASSWORD", "").strip(),
    )


# Where an account is signed in when nothing says otherwise. bsky.social is
# also the door to every server Bluesky itself runs (*.host.bsky.network),
# which do not take a sign-in directly.
BLUESKY_DEFAULT_SERVICE = "https://bsky.social"
_BLUESKY_HOSTED_SUFFIXES = (".bsky.network", ".bsky.social")
# Finding an account's server asks DNS, the handle's site and the PLC
# directory; a deployment that reaches none of them should not wait long.
_PDS_LOOKUP_TIMEOUT = 5.0


def bluesky_pds_url() -> str:
    """The server the deployment's account lives on, when set: BLUESKY_PDS_URL.

    For an account on a self-hosted PDS (#562), and above all for one that
    is reached by an address of its own, such as a Service in the same
    cluster. Empty when not set; ``bluesky_service()`` then looks it up.
    """
    return os.environ.get("BLUESKY_PDS_URL", "").strip().rstrip("/")


def _discovered_pds(handle: str) -> Optional[str]:
    """The PDS that the handle's DID document names, or None.

    None also when the lookup fails, when the handle is not a handle (an
    email address signs in too) and when the address is not https: the app
    password is sent there.
    """
    from urllib.parse import urlparse

    name = handle.strip().lstrip("@").lower()
    if not name or "@" in name or "." not in name:
        return None
    try:
        from atproto import IdResolver

        resolver = IdResolver(timeout=_PDS_LOOKUP_TIMEOUT)
        did = resolver.handle.resolve(name)
        if not did:
            return None
        pds = resolver.did.resolve_atproto_data(did).pds
    except Exception as exc:
        # The type only, as for a sign-in: nothing of the account is logged.
        logger.warning("Bluesky PDS lookup failed: %s", type(exc).__name__)
        return None
    if not isinstance(pds, str):
        return None
    parsed = urlparse(pds.strip())
    if parsed.scheme != "https" or not parsed.hostname:
        return None
    return pds.strip().rstrip("/")


def bluesky_service(handle: str) -> str:
    """The address the account is signed in at and posted through (#562).

    BLUESKY_PDS_URL when set. Otherwise the PDS named by the handle's DID
    document, so that an account on a self-hosted PDS works with no setting;
    an account that Bluesky hosts, and one whose server cannot be found,
    goes through bsky.social as before.
    """
    explicit = bluesky_pds_url()
    if explicit:
        return explicit
    from urllib.parse import urlparse

    found = _discovered_pds(handle)
    if not found:
        return BLUESKY_DEFAULT_SERVICE
    host = urlparse(found).hostname or ""
    if host == "bsky.social" or host.endswith(_BLUESKY_HOSTED_SUFFIXES):
        return BLUESKY_DEFAULT_SERVICE
    return found


_OLLAMA_DEFAULT_ENDPOINT = "http://host.docker.internal:11434/v1"


def _complete_post_text(prompt: str, llm_config: dict) -> str:
    """Ask the configured LLM for a post text; raises when the call fails."""
    from api.llm.factory import LLMProviderFactory

    provider_name = llm_config.get("provider", "ollama")
    model = llm_config.get("model", "llama3.1")

    if provider_name == "openai":
        api_key = llm_config.get("openai_api_key") or ""
    elif provider_name == "gemini":
        api_key = llm_config.get("gemini_api_key") or ""
    else:
        api_key = ""

    ollama_base_url = llm_config.get("ollama_endpoint") or _OLLAMA_DEFAULT_ENDPOINT
    llm_provider = LLMProviderFactory().get_provider(
        provider_name, api_key, ollama_base_url
    )
    response = llm_provider.create_chat_completion(
        messages=[{"role": "user", "content": prompt}],
        model=model,
        tools=None,
        tool_choice=None,
    )
    return response.choices[0].message.content.strip()


class IssuePostProposal(NamedTuple):
    """The text proposed for the post of an Issue, and whether the model
    wrote it. ``generated`` is False when the model failed or answered with
    nothing, and ``text`` is then the Issue's title and description (#495)."""

    text: str
    generated: bool


def propose_issue_post_text(
    issue: dict,
    articles: list[dict],
    llm_config: dict,
) -> IssuePostProposal:
    """Ask the configured LLM for the post of an Issue, and say whether it did.

    The model's text is returned as it answered (stripped, not cut): a reader
    who reviews it sees all of it. When the model fails, or answers with an
    empty text, the Issue's title and description, cut at 300 characters,
    are returned with ``generated=False``, so that a caller can tell them
    from a written post (#495).
    """
    article_lines = []
    for art in articles[:5]:
        title = (art.get("title") or art.get("url") or "").strip()
        if title:
            article_lines.append(f"- {title[:120]}")

    article_context = (
        "\n".join(article_lines) if article_lines else "(no linked articles)"
    )

    prompt = (
        f"Write a Bluesky post (max {BLUESKY_MAX_CHARS} characters, no hashtags) "
        f"summarizing this news issue:\n\n"
        f"Title: {issue.get('title', '')}\n"
        f"Description: {issue.get('description', '')}\n\n"
        f"Related articles:\n{article_context}\n\n"
        f"Reply with ONLY the post text, nothing else."
    )

    try:
        text = _complete_post_text(prompt, llm_config)
        if text:
            return IssuePostProposal(text, True)
        logger.warning("LLM answered with an empty post, using fallback")
    except Exception as exc:
        logger.warning("LLM post generation failed, using fallback: %s", exc)
    fallback = (
        f"{issue.get('title', 'Moirai issue')}: {issue.get('description', '')}".strip()
    )
    return IssuePostProposal(fallback[:BLUESKY_MAX_CHARS], False)


class PostTextNotGenerated(RuntimeError):
    """The model did not write the post of an Issue: it failed or answered
    with nothing (#495). Nothing should be posted unseen then."""


def generate_bluesky_post_text(
    issue: dict,
    articles: list[dict],
    llm_config: dict,
) -> str:
    """The model's post of an Issue, cut at 300 characters, to post unseen.

    Raises ``PostTextNotGenerated`` when the model failed or answered with
    nothing: the Issue's title and description are not handed out as if the
    model had written them (#495). A caller that shows the text to a human
    first uses ``propose_issue_post_text``, which returns the fallback marked.
    """
    proposal = propose_issue_post_text(issue, articles, llm_config)
    if not proposal.generated:
        raise PostTextNotGenerated("The model could not write the post")
    return proposal.text[:BLUESKY_MAX_CHARS]


def existing_bluesky_post(issue: dict) -> Optional[str]:
    """The URI of the post an Issue was last shared by, or None (#494).

    The one check of whether an Issue was posted: another post about the
    same Issue is refused, and the refusal names this post, unless a person
    asks for it (``repost_of`` in ``issue_share_state()``).
    """
    posts = issue.get("social_posts")
    if isinstance(posts, dict):
        uri = posts.get("bluesky")
        if isinstance(uri, str) and uri.strip():
            return uri
    return None


# --- One share of an Issue at a time (#506) ---

# The key in an Issue's ``social_posts`` that says a share is under way.
SHARE_PENDING = "bluesky_pending"
# The URIs of the posts before the one in ``bluesky``, oldest first (#494).
SHARE_EARLIER = "bluesky_earlier"


def _share_claim_minutes() -> float:
    """How long a claim lasts: 10 minutes, or twice the API's request limit
    (GUNICORN_TIMEOUT, 300 s by default) when that is longer, so that a share
    still running is not taken for one that did not finish."""
    try:
        limit = int(os.environ.get("GUNICORN_TIMEOUT", "300"))
    except ValueError:
        limit = 300
    return max(10, 2 * limit / 60)


# A claim older than this counts as left by a share that did not finish. A
# share that is slower still (the MCP server has no request limit) renews its
# claim before it posts, and does not post if it was taken over.
SHARE_CLAIM_MINUTES = _share_claim_minutes()

SHARE_FREE = "free"
SHARE_SHARED = "shared"
SHARE_NOT_SHARED = "not_shared"
SHARE_IN_PROGRESS = "in_progress"
SHARE_UNFINISHED = "unfinished"
SHARE_CLAIMED = "claimed"
SHARE_MISSING = "missing"
SHARE_FAILED = "failed"

SHARE_IN_PROGRESS_MESSAGE = (
    "This Issue is being shared to Bluesky right now. It is not posted twice."
)
SHARE_NOT_SHARED_MESSAGE = (
    "The post to follow is not recorded on this Issue. Nothing was posted."
)
SHARE_UNFINISHED_MESSAGE = (
    "An earlier share of this Issue did not finish, and its post may have "
    "been published. Check the account; if the post is not there, share the "
    "Issue with a text a person has reviewed."
)
SHARE_UNFINISHED_WARNING = (
    "An earlier share of this Issue did not finish, and its post may have "
    "been published. Check the account before you post."
)
SHARE_CLAIM_FAILED_MESSAGE = (
    "The Issue could not be marked as being shared; nothing was posted."
)


def _pending_share(issue: dict) -> Optional[dict]:
    posts = issue.get("social_posts")
    if isinstance(posts, dict) and isinstance(posts.get(SHARE_PENDING), dict):
        return posts[SHARE_PENDING]
    return None


def issue_share_state(
    issue: dict, now: Optional[datetime] = None, repost_of: Optional[str] = None
) -> str:
    """Where an Issue stands with Bluesky (#494, #506).

    ``shared``: its post is recorded (``existing_bluesky_post()``).
    ``in_progress``: a share claimed it less than ``SHARE_CLAIM_MINUTES``
    ago. ``unfinished``: a claim older than that is still there, left by a
    share that crashed, or whose post failed in a way that does not say
    whether it went out, or whose post could not be recorded; the post may
    be public. ``free`` otherwise.

    ``repost_of`` is the URI of the earlier post that a person has seen and
    wants another post after (#494). While it is the Issue's latest post,
    that post does not make the Issue ``shared``. Naming the post, and not
    only saying "again", means that a request sent twice posts once: the
    second one names a post that is no longer the latest. An Issue with no
    post is then ``not_shared``: there is nothing to post again.
    """
    posted = existing_bluesky_post(issue)
    if repost_of and not posted:
        return SHARE_NOT_SHARED
    if posted and posted != repost_of:
        return SHARE_SHARED
    pending = _pending_share(issue)
    if pending is None:
        return SHARE_FREE
    now = now or datetime.now(timezone.utc)
    try:
        claimed = datetime.fromisoformat(str(pending.get("at")))
        if claimed.tzinfo is None:
            claimed = claimed.replace(tzinfo=timezone.utc)
    except ValueError:
        # A claim that does not say when: nobody can still be working on it.
        return SHARE_UNFINISHED
    if now - claimed < timedelta(minutes=SHARE_CLAIM_MINUTES):
        return SHARE_IN_PROGRESS
    return SHARE_UNFINISHED


class ShareClaim(NamedTuple):
    """The answer to a claim on an Issue's share. ``state`` is ``claimed``
    (go on and post; ``doc`` is the Issue as stored with the claim, to give
    to ``release_issue_share()`` if nothing is posted after all), or why
    not: ``shared`` (``issue`` then has the post), ``not_shared``, ``in_progress``,
    ``unfinished``, ``missing`` or ``failed``. ``repost_of`` is the earlier
    post that this share is a deliberate repeat of (#494)."""

    state: str
    issue: Optional[dict] = None
    doc: Optional[dict] = None
    repost_of: Optional[str] = None


def _with_share_claim(issue: dict, claim_id: Optional[str] = None) -> dict:
    """The Issue with a claim made now; its other posts are kept. The id
    tells one share's claim from another's."""
    stored = issue.get("social_posts")
    posts = dict(stored) if isinstance(stored, dict) else {}
    posts[SHARE_PENDING] = {
        "at": datetime.now(timezone.utc).isoformat(),
        "id": claim_id or uuid.uuid4().hex,
    }
    return {**issue, "social_posts": posts}


def claim_issue_share(
    issue: dict, reviewed: bool, repost_of: Optional[str] = None
) -> ShareClaim:
    """Claim an Issue for one share, before the model is asked (#506).

    The check of ``social_posts.bluesky`` and the record of the post are
    seconds to tens of seconds apart; two shares that overlapped both
    passed the check and both posted. The claim is a marker in
    ``social_posts`` written with the ``_rev`` the Issue was read at, so of
    two shares only one writes it: the other finds the Issue changed, reads
    it again and sees the claim.

    An unfinished share (see ``issue_share_state()``) is taken over only
    when ``reviewed``: a person saw the warning and the text. A share that
    posts unseen is refused, since the post may be out already. An Issue
    that was shared is claimed only with ``repost_of``, its latest post.
    """
    may_claim = (SHARE_FREE, SHARE_UNFINISHED) if reviewed else (SHARE_FREE,)
    for _ in range(3):
        state = issue_share_state(issue, repost_of=repost_of)
        if state not in may_claim:
            return ShareClaim(state, issue)
        doc = _with_share_claim(issue)
        written, rev = put_couchdb_doc_if_current("issues", doc)
        if written == "ok":
            doc["_rev"] = rev or doc.get("_rev")
            return ShareClaim(SHARE_CLAIMED, issue, doc, repost_of)
        if written != "conflict":
            return ShareClaim(SHARE_FAILED, issue)
        # Written by someone since it was read: by another share, or by
        # something else (the grouping writes Events). Read and look again.
        latest = fetch_from_couchdb("issues", issue["_id"])
        if not isinstance(latest, dict):
            return ShareClaim(SHARE_MISSING)
        issue = latest
    return ShareClaim(SHARE_FAILED, issue)


def _holds_claim(doc: Optional[dict], claim: ShareClaim) -> bool:
    """Whether the claim on the stored Issue is this share's own. A share
    that took over an unfinished one has put its own in its place."""
    pending = _pending_share(doc) if isinstance(doc, dict) else None
    own = _pending_share(claim.doc or {})
    return bool(pending and own and pending.get("id") == own.get("id"))


def _write_as_holder(
    claim: ShareClaim, change: Callable[[dict], dict]
) -> tuple[str, Optional[dict]]:
    """Write the Issue changed by ``change``, but only while this share holds
    its claim: ``("ok", <as stored>)``, ``("lost", <the Issue now>)`` when it
    does not, or ``("failed", None)``."""
    doc = claim.doc
    for attempt in range(1, 6):
        if not _holds_claim(doc, claim):
            return ("lost", doc) if isinstance(doc, dict) else ("failed", None)
        changed = change(doc)
        written, rev = put_couchdb_doc_if_current("issues", changed)
        if written == "ok":
            return "ok", {**changed, "_rev": rev or changed.get("_rev")}
        if written != "conflict":
            return "failed", None
        time.sleep(0.05 * attempt)
        doc = fetch_from_couchdb("issues", doc["_id"])
    return "failed", None


def _without_share_claim(issue: dict) -> dict:
    posts = {k: v for k, v in issue["social_posts"].items() if k != SHARE_PENDING}
    return {**issue, "social_posts": posts}


def renew_issue_share(claim: ShareClaim) -> ShareClaim:
    """Say that the share is still under way, right before it posts (#506).

    The model may have taken longer than a claim lasts, and a reviewed share
    may have taken the Issue over meanwhile. Only a share that still holds
    its claim may post; the renewed claim covers the post itself. Anything
    but ``claimed`` means that nothing may be posted.
    """
    pending = _pending_share(claim.doc or {}) or {}
    written, doc = _write_as_holder(
        claim, lambda issue: _with_share_claim(issue, pending.get("id"))
    )
    if written == "ok":
        return claim._replace(doc=doc)
    if written == "lost" and doc:
        state = issue_share_state(doc, repost_of=claim.repost_of)
        return ShareClaim(SHARE_FAILED if state == SHARE_FREE else state, doc)
    release_issue_share(claim)
    return ShareClaim(SHARE_FAILED, claim.issue)


def release_issue_share(claim: ShareClaim) -> None:
    """Take a claim back when it is certain that nothing was posted (#506):
    the model wrote no text, or Bluesky refused the request. The Issue can
    then be shared again at once. Never after a post that may be out, and
    never the claim of another share."""
    written, _ = _write_as_holder(claim, _without_share_claim)
    if written == "failed":
        # The claim stays and reads as unfinished after a while.
        logger.error("The share claim of an Issue could not be released")


def record_issue_share(claim: ShareClaim, post_uri: str) -> bool:
    """Record the post on the Issue, in place of the share's claim. False
    when it could not be, also when another share holds the Issue by now:
    its claim or its post is not overwritten."""
    written, _ = _write_as_holder(
        claim, lambda issue: _with_post_recorded(issue, post_uri)
    )
    return written == "ok"


def _with_post_recorded(issue: dict, post_uri: str) -> dict:
    """A claimed Issue with its Bluesky post recorded: the other posts are
    kept, the post it follows joins the earlier ones (#494), and the claim is
    dropped, since the record ends the share."""
    freed = _without_share_claim(issue)
    posts = {**freed["social_posts"], "bluesky": post_uri}
    previous = existing_bluesky_post(issue)
    if previous:
        earlier = posts.get(SHARE_EARLIER)
        posts[SHARE_EARLIER] = [
            *(earlier if isinstance(earlier, list) else []),
            previous,
        ]
    return {**freed, "social_posts": posts}


def post_was_refused(exc: Exception) -> bool:
    """Whether a failed post is certain not to be out (#506).

    By the exception's type: Bluesky answered that it refuses the request (a
    failed sign-in, a bad request, a rate limit). A timeout, a lost
    connection or an error of the server does not say; the post may have
    been published before the answer was lost.
    """
    from atproto import exceptions

    if isinstance(exc, exceptions.NetworkError):
        return False
    return isinstance(
        exc,
        (
            exceptions.UnauthorizedError,
            exceptions.BadRequestError,
            exceptions.RateLimitExceededError,
        ),
    )


class ArticlePostProposal(NamedTuple):
    """The text proposed for the post about an article, without its link,
    and whether the model wrote it. ``generated`` is False when the model
    failed, answered with nothing or was not asked, and ``text`` is then
    the article's title, cut to fit (empty when no text fits)."""

    text: str
    generated: bool


def _cut_to_fit(text: str, room: int) -> str:
    """The text in at most ``room`` characters, cut between words when
    it has to be cut and a word boundary is there to cut at."""
    text = text.strip()
    if len(text) <= room:
        return text
    cut = text[:room]
    if not text[room].isspace():
        head, _, _ = cut.rpartition(" ")
        cut = head or cut
    return cut.rstrip()


def propose_article_post_text(article: dict, llm_config: dict) -> ArticlePostProposal:
    """Propose the text of a post about one article, without its link.

    The text is in the article's own language and may fill the whole limit:
    the link goes out as a link card beside it (``post_to_bluesky``). When
    the model fails, or answers with nothing, the title, cut to fit, is
    returned with ``generated=False``, so that the reader can be told (as
    for an Issue, #495).
    """
    room = BLUESKY_MAX_CHARS
    title = (article.get("title") or "").strip()
    # The article's language is a code ("fi"), or "xx" when ingestion could
    # not tell: the title shows the model the language either way.
    code = (article.get("language") or "").strip().lower()
    language = "the same language as the title"
    if code and code != UNKNOWN_LANGUAGE:
        language += f" (language code: {code})"

    prompt = (
        f"Write a Bluesky post (max {room} characters, no hashtags, no link) "
        f"about this news article, written in {language}:\n\n"
        f"Title: {title}\n"
        f"Summary: {(article.get('summary') or '')[:1000]}\n\n"
        f"Reply with ONLY the post text, nothing else."
    )

    try:
        text = _cut_to_fit(_complete_post_text(prompt, llm_config), room)
        if text:
            return ArticlePostProposal(text, True)
        logger.warning("LLM answered with an empty post, using fallback")
    except Exception as exc:
        logger.warning("LLM post generation failed, using fallback: %s", exc)
    return ArticlePostProposal(_cut_to_fit(title, room), False)


def fit_post_text(text: str) -> str:
    """The text to post: stripped, and checked against the limit.

    The link is not part of the text: an article's link goes out as a link
    card beside it (``post_to_bluesky``), so the whole limit is the text's.
    Raises ValueError when the text is empty or over 300 characters.
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("The post is empty")
    if len(text) > BLUESKY_MAX_CHARS:
        raise ValueError(f"The post is over {BLUESKY_MAX_CHARS} characters")
    return text


# Bluesky shows a card's title and description cut; these keep the record small.
_CARD_TITLE_CHARS = 300
_CARD_DESCRIPTION_CHARS = 300
# Tags that end a line of text: the words on their two sides are not one word.
_BLOCK_TAG = re.compile(
    r"<(?=/?(?:p|br|div|li|ul|ol|h[1-6]|blockquote|tr|td|th|hr|figcaption)\b)",
    re.IGNORECASE,
)


def _link_card(link: str, title: str, description: str) -> object:
    """A link card (``app.bsky.embed.external``) of an article, without a
    picture: the address, the title and the start of the summary."""
    import html

    import bleach
    from atproto import models

    # A feed's summary may be HTML; the card shows plain text.
    # bleach takes the tags away and puts nothing in their place.
    description = _BLOCK_TAG.sub(" <", description or "")
    description = html.unescape(bleach.clean(description, tags=[], strip=True))
    description = " ".join(description.split())
    return models.AppBskyEmbedExternal.Main(
        external=models.AppBskyEmbedExternal.External(
            uri=link,
            title=(title or link).strip()[:_CARD_TITLE_CHARS],
            description=description[:_CARD_DESCRIPTION_CHARS],
        )
    )


def post_to_bluesky(
    handle: str,
    app_password: str,
    text: str,
    link: Optional[str] = None,
    link_title: str = "",
    link_description: str = "",
) -> str:
    """Post text to Bluesky and return the URI of the created post.

    The text is posted as it is. With `link`, the post carries a link card
    of that address (with `link_title` and `link_description`), which does
    not count against the 300 characters; a text that itself holds the link
    has it clickable there as well. Raises on authentication or API failure.
    """
    from atproto import Client, client_utils

    content: object = text
    embed = None
    if link:
        embed = _link_card(link, link_title, link_description)
        if link in text:
            before, _, after = text.partition(link)
            content = (
                client_utils.TextBuilder().text(before).link(link, link).text(after)
            )

    client = Client(base_url=bluesky_service(handle))
    client.login(handle, app_password)
    response = client.send_post(content, embed=embed)
    return response.uri


def bluesky_account(handle: str, app_password: str) -> dict[str, Optional[str]]:
    """Sign in as the deployment's account and say who Bluesky says it is (#483).

    Returns the handle, display name, avatar URL and DID of the profile. A
    server that does not serve the Bluesky profile still lets the sign-in
    through; the handle and DID then come from the session, which has them
    without the profile. ``service`` is the address the sign-in went to
    (``bluesky_service()``, #562). Raises on a failed sign-in (see
    ``sign_in_failure()``); the caller must not pass the exception's text
    on, as it may quote the request.
    """
    from atproto import Client

    service = bluesky_service(handle)
    client = Client(base_url=service)
    session: dict[str, Optional[str]] = {}

    def remember(_event: object, created: object) -> None:
        session["handle"] = getattr(created, "handle", None)
        session["did"] = getattr(created, "did", None)

    client.on_session_change(remember)
    profile = client.login(handle, app_password)
    if profile is None:
        return {
            "handle": session.get("handle") or handle,
            "display_name": None,
            "avatar": None,
            "did": session.get("did"),
            "service": service,
        }
    return {
        "handle": profile.handle,
        "display_name": profile.display_name or None,
        "avatar": profile.avatar or None,
        "did": profile.did,
        "service": service,
    }


def sign_in_failure(exc: Exception) -> tuple[str, str]:
    """Why a sign-in failed, as a reason code and a short message (#483).

    Told apart by the exception's type only, never its text, which can quote
    the request and so the password. atproto raises UnauthorizedError for a
    401/403 (a wrong handle or app password), RateLimitExceededError for a
    429, and NetworkError (InvokeTimeoutError among them) when Bluesky
    cannot be reached, times out or answers 502.
    """
    from atproto import exceptions

    if isinstance(exc, exceptions.UnauthorizedError):
        return (
            "credentials",
            "Bluesky refused the sign-in: check the handle and the app password "
            "in the deployment's Secret, and BLUESKY_PDS_URL when the account "
            "is on a server of its own",
        )
    if isinstance(exc, exceptions.RateLimitExceededError):
        return (
            "rate_limited",
            "Bluesky is limiting sign-ins to this account: try again later",
        )
    if isinstance(exc, exceptions.NetworkError):
        return (
            "unreachable",
            "Bluesky could not be reached or did not answer: try again later",
        )
    return ("failed", "Bluesky sign-in failed")


def bluesky_uri_to_url(uri: str, handle: str) -> Optional[str]:
    """Convert an atproto URI (at://did:.../rkey) to a Bluesky web URL."""
    try:
        # at://did:plc:xxx/app.bsky.feed.post/rkey
        parts = uri.split("/")
        rkey = parts[-1]
        return f"https://bsky.app/profile/{handle}/post/{rkey}"
    except (AttributeError, IndexError) as exc:
        logger.warning("Failed to parse Bluesky URI '%s': %s", uri, exc)
        return None
