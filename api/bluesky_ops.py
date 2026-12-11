"""
Bluesky social export helpers.

Provides LLM-based post generation and atproto Client posting.
Used by the POST /api/issues/<id>/share endpoint and the
publish_to_bluesky MCP tool.
"""

import logging
import os
from typing import Optional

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


def generate_bluesky_post_text(
    issue: dict,
    articles: list[dict],
    llm_config: dict,
) -> str:
    """Call the configured LLM to generate a ≤300-character Bluesky post.

    Falls back to a plain-text summary if the LLM call fails.
    """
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
        llm_provider = LLMProviderFactory().get_provider(
            provider_name, api_key, ollama_base_url
        )
        response = llm_provider.create_chat_completion(
            messages=[{"role": "user", "content": prompt}],
            model=model,
            tools=None,
            tool_choice=None,
        )
        text = response.choices[0].message.content.strip()
        return text[:BLUESKY_MAX_CHARS]
    except Exception as exc:
        logger.warning("LLM post generation failed, using fallback: %s", exc)
        fallback = f"{issue.get('title', 'Moirai issue')}: {issue.get('description', '')}".strip()
        return fallback[:BLUESKY_MAX_CHARS]


def post_to_bluesky(handle: str, app_password: str, text: str) -> str:
    """Post text to Bluesky and return the URI of the created post.

    Raises on authentication or API failure.
    """
    from atproto import Client

    client = Client()
    client.login(handle, app_password)
    response = client.send_post(text)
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
