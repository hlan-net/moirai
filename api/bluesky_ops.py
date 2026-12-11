"""
Bluesky social export helpers.

Provides LLM-based post generation and atproto Client posting.
Used by the two Issue routes (POST /api/issues/<id>/share/preview and
/share, #474), the two article routes (POST /api/articles/share/preview and
/share, #379) and the publish_to_bluesky MCP tool.
"""

import logging
import os
from typing import NamedTuple, Optional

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
    """The URI of the post an Issue was already shared by, or None (#494).

    The one check of whether an Issue was posted: a second post about the
    same Issue is refused, and the refusal names this post.
    """
    posts = issue.get("social_posts")
    if isinstance(posts, dict):
        uri = posts.get("bluesky")
        if isinstance(uri, str) and uri.strip():
            return uri
    return None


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

    The text is in the article's own language and leaves room for the link
    (``fit_post_text`` appends it). When the model fails, or answers with
    nothing, the title, cut to fit, is returned with ``generated=False``,
    so that the reader can be told (as for an Issue, #495). A link that
    leaves no room for a text gives an empty one, and the model is not asked.
    """
    link = article.get("link", "")
    room = max(BLUESKY_MAX_CHARS - len(link) - 1, 0)
    if room == 0:
        return ArticlePostProposal("", False)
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


def fit_post_text(text: str, link: str) -> str:
    """The text to post: stripped, with the link appended unless it holds it.

    Raises ValueError when the result is empty or over 300 characters.
    """
    text = (text or "").strip()
    if link and link not in text:
        text = f"{text}\n{link}".strip()
    if not text:
        raise ValueError("The post is empty")
    if len(text) > BLUESKY_MAX_CHARS:
        raise ValueError(f"The post is over {BLUESKY_MAX_CHARS} characters")
    return text


def post_to_bluesky(
    handle: str, app_password: str, text: str, link: Optional[str] = None
) -> str:
    """Post text to Bluesky and return the URI of the created post.

    With `link`, its place in the text is posted as a clickable link (a
    facet); the text is posted as it is. Raises on authentication or API
    failure.
    """
    from atproto import Client, client_utils

    content: object = text
    if link and link in text:
        before, _, after = text.partition(link)
        content = client_utils.TextBuilder().text(before).link(link, link).text(after)

    client = Client()
    client.login(handle, app_password)
    response = client.send_post(content)
    return response.uri


def bluesky_account(handle: str, app_password: str) -> dict[str, Optional[str]]:
    """Sign in as the deployment's account and say who Bluesky says it is (#483).

    Returns the handle, display name, avatar URL and DID of the profile. A
    server that does not serve the Bluesky profile still lets the sign-in
    through; the handle and DID then come from the session, which has them
    without the profile. Raises on a failed sign-in (see
    ``sign_in_failure()``); the caller must not pass the exception's text
    on, as it may quote the request.
    """
    from atproto import Client

    client = Client()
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
        }
    return {
        "handle": profile.handle,
        "display_name": profile.display_name or None,
        "avatar": profile.avatar or None,
        "did": profile.did,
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
            "in the deployment's Secret",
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
