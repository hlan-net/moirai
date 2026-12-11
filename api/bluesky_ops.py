"""
Bluesky social export helpers.

Provides LLM-based post generation and atproto Client posting.
Used by the POST /api/issues/<id>/share endpoint, the two article routes
(POST /api/articles/share/preview and /share, #379) and the
publish_to_bluesky MCP tool.
"""

import logging
import os
from typing import Optional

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


def generate_bluesky_post_text(
    issue: dict,
    articles: list[dict],
    llm_config: dict,
) -> str:
    """Call the configured LLM to generate a ≤300-character Bluesky post.

    Falls back to a plain-text summary if the LLM call fails.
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
        return _complete_post_text(prompt, llm_config)[:BLUESKY_MAX_CHARS]
    except Exception as exc:
        logger.warning("LLM post generation failed, using fallback: %s", exc)
        fallback = f"{issue.get('title', 'Moirai issue')}: {issue.get('description', '')}".strip()
        return fallback[:BLUESKY_MAX_CHARS]


def generate_article_post_text(article: dict, llm_config: dict) -> str:
    """Propose the text of a post about one article, without its link.

    The text is in the article's own language and leaves room for the link
    (``fit_post_text`` appends it). Falls back to the title, cut to fit,
    when the LLM call fails.
    """
    link = article.get("link", "")
    room = max(BLUESKY_MAX_CHARS - len(link) - 1, 0)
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
        return _complete_post_text(prompt, llm_config)[:room].strip()
    except Exception as exc:
        logger.warning("LLM post generation failed, using fallback: %s", exc)
        return title[:room].strip()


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
