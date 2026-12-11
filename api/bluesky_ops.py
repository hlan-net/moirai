"""
Bluesky social export helpers.

Provides LLM-based post generation and atproto Client posting.
Used by the share routes of issues and articles (api/routes.py) and the
publish_to_bluesky MCP tool.
"""

import html
import logging
import os
from typing import Optional
from urllib.parse import urlparse

import bleach

logger = logging.getLogger(__name__)

BLUESKY_MAX_CHARS = 300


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


def _complete(prompt: str, llm_config: dict) -> str:
    """One chat completion with *llm_config*; raises when it fails."""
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
    return (response.choices[0].message.content or "").strip()


def _generate_post_text(prompt: str, llm_config: dict, fallback: str) -> str:
    """The LLM's post for *prompt*, cut to the limit of a Bluesky post.

    The configured model is tried first, then each of
    ``llm_config["fallbacks"]`` (the model catalog's further entries). When
    none answers, *fallback* is returned, so there is always a text to review.
    """
    for config in [llm_config, *(llm_config.get("fallbacks") or [])]:
        try:
            text = _complete(prompt, config).strip('"“” \n')
        except Exception as exc:
            logger.warning("LLM post generation failed: %s", exc)
            continue
        if text:
            return text[:BLUESKY_MAX_CHARS]
    return fallback.strip()[:BLUESKY_MAX_CHARS]


def plain_text(value: object) -> str:
    """Text without markup: feed summaries are HTML, a post is plain text."""
    if not isinstance(value, str):
        return ""
    stripped = html.unescape(bleach.clean(value, tags=[], strip=True))
    return " ".join(stripped.split())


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
    fallback = f"{issue.get('title', 'Moirai issue')}: {issue.get('description', '')}"
    return _generate_post_text(prompt, llm_config, fallback)


def generate_article_post_text(article: dict, llm_config: dict) -> str:
    """Call the configured LLM to generate a ≤300-character post on an article.

    The article's address is not part of the text: it travels with the post
    as a link card (see ``article_link_card``). Falls back to the article's
    title if the LLM call fails.
    """
    title = plain_text(article.get("title"))
    summary = plain_text(article.get("summary"))[:1500]
    prompt = (
        f"Write a Bluesky post (max {BLUESKY_MAX_CHARS} characters, no hashtags, "
        f"no link: the link is attached separately) that tells what this news "
        f"article is about, in the language of the article:\n\n"
        f"Title: {title}\n"
        f"Summary: {summary or '(none)'}\n\n"
        f"Reply with ONLY the post text, nothing else."
    )
    return _generate_post_text(prompt, llm_config, title or "An article")


def article_link_card(article: dict) -> Optional[dict]:
    """The link card of an article's post, or None without a web address."""
    link = article.get("link")
    if not isinstance(link, str) or urlparse(link).scheme not in {"http", "https"}:
        return None
    return {
        "uri": link,
        "title": plain_text(article.get("title"))[:BLUESKY_MAX_CHARS] or link,
        "description": plain_text(article.get("summary"))[:BLUESKY_MAX_CHARS],
    }


def post_to_bluesky(
    handle: str, app_password: str, text: str, link_card: Optional[dict] = None
) -> str:
    """Post text to Bluesky and return the URI of the created post.

    *link_card* (``uri``, ``title``, ``description``) is attached as the
    post's external link. Raises on authentication or API failure.
    """
    from atproto import Client, models

    embed = None
    if link_card:
        embed = models.AppBskyEmbedExternal.Main(
            external=models.AppBskyEmbedExternal.External(
                uri=link_card["uri"],
                title=link_card.get("title") or link_card["uri"],
                description=link_card.get("description") or "",
            )
        )

    client = Client()
    client.login(handle, app_password)
    response = client.send_post(text, embed=embed)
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
