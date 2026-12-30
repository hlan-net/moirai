"""Sharing an article to Bluesky, reviewed before posting (#379).

Two routes, both for an admin: ``POST /api/articles/share/preview`` proposes
a text and posts nothing; ``POST /api/articles/share`` posts exactly the text
it is given, with the article's link as a link card beside it, so the link
takes none of the 300 characters. The article is named by its link, as the
stream knows it.
"""

import os
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("ADMIN_PASSWORD", "test_password")
os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)

from flask import g  # noqa: E402

from api.bluesky_ops import (  # noqa: E402
    BLUESKY_MAX_CHARS,
    ArticlePostProposal,
    fit_post_text,
    propose_article_post_text,
    post_to_bluesky,
)

LINK = "https://news.example/story?id=1&x=2"
ARTICLE = {"_id": "abc", "title": "Storm hits", "summary": "A storm.", "link": LINK}
PREVIEW = "/api/articles/share/preview"
SHARE = "/api/articles/share"
URI = "at://did:plc:xyz/app.bsky.feed.post/3kabc"


def _as(user_id: str | None, role: str = "admin"):
    def verify():
        if user_id is None:
            return False, "Token is missing"
        g.user_id = user_id
        g.user_role = role
        return True, ""

    return verify


@pytest.fixture
def app():
    from main import app

    return app


@pytest.fixture(autouse=True)
def no_rate_limit():
    """The routes allow 10 requests a minute; this file makes more."""
    from api.extensions import limiter

    before = limiter.enabled
    limiter.enabled = False
    yield
    limiter.enabled = before


@pytest.fixture
def account(monkeypatch):
    monkeypatch.setenv("BLUESKY_HANDLE", "moirai.bsky.social")
    monkeypatch.setenv("BLUESKY_APP_PASSWORD", "app-pass")


def _call(
    app,
    path,
    body,
    who=None,
    found=(ARTICLE,),
    proposal=ArticlePostProposal("Storm hits", True),
):
    with (
        patch("api.auth.verify_request_auth", side_effect=who or _as("admin-1")),
        patch("api.routes.query_couchdb", return_value=list(found)) as query,
        patch("api.routes.resolve_llm_config", return_value={}),
        patch("api.routes.propose_article_post_text", return_value=proposal) as gen,
        patch("api.routes.post_to_bluesky", return_value=URI) as post,
    ):
        res = app.test_client().post(path, json=body)
    return res, post, gen, query


@pytest.mark.parametrize("path", [PREVIEW, SHARE])
def test_no_token_is_refused(app, account, path) -> None:
    body = {"platform": "bluesky", "link": LINK, "text": "x"}
    res, post, _, _ = _call(app, path, body, who=_as(None))

    assert res.status_code == 401
    post.assert_not_called()


@pytest.mark.parametrize("path", [PREVIEW, SHARE])
def test_a_user_who_is_not_an_admin_is_refused(app, account, path) -> None:
    body = {"platform": "bluesky", "link": LINK, "text": "x"}
    res, post, gen, _ = _call(app, path, body, who=_as("user-1", "user"))

    assert res.status_code == 403
    post.assert_not_called()
    gen.assert_not_called()


@pytest.mark.parametrize("path", [PREVIEW, SHARE])
def test_an_unknown_article_is_404(app, account, path) -> None:
    body = {"platform": "bluesky", "link": LINK, "text": "x"}
    res, post, _, _ = _call(app, path, body, found=())

    assert res.status_code == 404
    post.assert_not_called()


@pytest.mark.parametrize("path", [PREVIEW, SHARE])
def test_without_credentials_it_is_400(app, monkeypatch, path) -> None:
    monkeypatch.setenv("BLUESKY_HANDLE", "")
    monkeypatch.setenv("BLUESKY_APP_PASSWORD", "")
    body = {"platform": "bluesky", "link": LINK, "text": "x"}
    res, post, _, _ = _call(app, path, body)

    assert res.status_code == 400
    assert res.get_json()["error"] == "Bluesky credentials not configured"
    post.assert_not_called()


def test_the_article_is_looked_up_by_its_link(app, account) -> None:
    body = {"platform": "bluesky", "link": LINK}
    _, _, _, query = _call(app, PREVIEW, body)

    assert query.call_args.args == ("articles", {"link": LINK})


def test_the_preview_posts_nothing_and_holds_the_link(app, account) -> None:
    res, post, gen, _ = _call(app, PREVIEW, {"platform": "bluesky", "link": LINK})

    assert res.status_code == 200
    post.assert_not_called()
    gen.assert_called_once()
    assert res.get_json() == {
        "text": "Storm hits",
        "link": LINK,
        "max_chars": 300,
        "generated": True,
    }


def test_the_preview_says_when_the_model_did_not_write_the_text(app, account) -> None:
    res, post, _, _ = _call(
        app,
        PREVIEW,
        {"platform": "bluesky", "link": LINK},
        proposal=ArticlePostProposal("Storm hits", False),
    )

    body = res.get_json()
    assert res.status_code == 200
    assert body["generated"] is False
    assert body["text"] == "Storm hits"
    assert "title" in body["warning"]
    post.assert_not_called()


def test_a_preview_with_nothing_to_propose_is_empty_and_says_so(app, account) -> None:
    res, _, _, _ = _call(
        app,
        PREVIEW,
        {"platform": "bluesky", "link": LINK},
        proposal=ArticlePostProposal("", False),
    )

    body = res.get_json()
    assert res.status_code == 200
    assert body["text"] == ""
    assert body["generated"] is False
    assert "write the post yourself" in body["warning"]


@pytest.mark.parametrize("path", [PREVIEW, SHARE])
@pytest.mark.parametrize("link", ["   ", "<b></b>"])
def test_a_link_that_is_empty_once_cleaned_is_400(app, account, path, link) -> None:
    body = {"platform": "bluesky", "link": link, "text": "x"}
    res, post, gen, query = _call(app, path, body)

    assert res.status_code == 400
    query.assert_not_called()
    gen.assert_not_called()
    post.assert_not_called()


@pytest.mark.parametrize("path", [PREVIEW, SHARE])
@pytest.mark.parametrize("payload", [[], "text", None])
def test_a_body_that_is_not_an_object_is_400(app, account, path, payload) -> None:
    res, post, _, query = _call(app, path, payload)

    assert res.status_code == 400
    query.assert_not_called()
    post.assert_not_called()


def test_the_share_posts_exactly_the_text_sent(app, account) -> None:
    text = f"My own words about it {LINK} and more"
    body = {"platform": "bluesky", "link": LINK, "text": text}
    res, post, gen, _ = _call(app, SHARE, body)

    assert res.status_code == 200
    # Nothing is generated, nothing is added: the reader's text goes out.
    gen.assert_not_called()
    post.assert_called_once_with(
        "moirai.bsky.social",
        "app-pass",
        text,
        link=LINK,
        link_title="Storm hits",
        link_description="A storm.",
    )
    assert res.get_json() == {
        "status": "shared",
        "uri": URI,
        "url": "https://bsky.app/profile/moirai.bsky.social/post/3kabc",
    }


def test_the_link_is_not_added_to_the_text(app, account) -> None:
    # It goes out as a card (link=...), so the text is the reader's alone.
    body = {"platform": "bluesky", "link": LINK, "text": "Just words"}
    res, post, _, _ = _call(app, SHARE, body)

    assert res.status_code == 200
    assert post.call_args.args[2] == "Just words"
    assert post.call_args.kwargs["link"] == LINK


def test_the_whole_limit_is_the_texts(app, account) -> None:
    # 300 characters and a link: the link is a card and is not counted.
    body = {"platform": "bluesky", "link": LINK, "text": "a" * 300}
    res, post, _, _ = _call(app, SHARE, body)

    assert res.status_code == 200
    assert post.call_args.args[2] == "a" * 300


@pytest.mark.parametrize("text", ["", "   ", "a" * 301])
def test_an_empty_or_long_text_is_refused_by_validation(app, account, text) -> None:
    body = {"platform": "bluesky", "link": LINK, "text": text}
    res, post, _, _ = _call(app, SHARE, body)

    assert res.status_code == 400
    post.assert_not_called()


def test_markup_in_the_text_is_dropped_and_the_ampersand_kept(app, account) -> None:
    body = {
        "platform": "bluesky",
        "link": LINK,
        "text": f"<script>x</script>Fish & chips {LINK}",
    }
    res, post, _, _ = _call(app, SHARE, body)

    assert res.status_code == 200
    assert post.call_args.args[2] == f"xFish & chips {LINK}"


def test_a_refusal_by_bluesky_is_502(app, account) -> None:
    body = {"platform": "bluesky", "link": LINK, "text": "Words"}
    with (
        patch("api.auth.verify_request_auth", side_effect=_as("admin-1")),
        patch("api.routes.query_couchdb", return_value=[ARTICLE]),
        patch("api.routes.post_to_bluesky", side_effect=RuntimeError("bad login")),
    ):
        res = app.test_client().post(SHARE, json=body)

    assert res.status_code == 502
    # As for an Issue: a failed call does not say the post is not out.
    error = res.get_json()["error"]
    assert "may still have been published" in error


def test_the_generated_text_falls_back_to_the_title_when_the_llm_fails() -> None:
    with patch("api.llm.factory.LLMProviderFactory.get_provider", side_effect=OSError):
        proposal = propose_article_post_text(ARTICLE, {"provider": "ollama"})

    assert proposal == ArticlePostProposal("Storm hits", False)


def _provider_answering(content: str) -> MagicMock:
    provider = MagicMock()
    provider.create_chat_completion.return_value.choices = [
        MagicMock(message=MagicMock(content=content))
    ]
    return provider


@pytest.mark.parametrize("answer", ["", "   \n"])
def test_an_empty_answer_of_the_llm_falls_back_to_the_title(answer) -> None:
    with patch(
        "api.llm.factory.LLMProviderFactory.get_provider",
        return_value=_provider_answering(answer),
    ):
        proposal = propose_article_post_text(ARTICLE, {"provider": "ollama"})

    assert proposal == ArticlePostProposal("Storm hits", False)


def test_a_long_link_leaves_the_text_its_room() -> None:
    article = {**ARTICLE, "link": "https://news.example/" + "a" * 290}
    with patch(
        "api.llm.factory.LLMProviderFactory.get_provider",
        return_value=_provider_answering("A storm hit the coast."),
    ):
        proposal = propose_article_post_text(article, {"provider": "ollama"})

    assert proposal == ArticlePostProposal("A storm hit the coast.", True)


def test_a_long_answer_is_cut_between_words() -> None:
    room = BLUESKY_MAX_CHARS
    answer = "word " * 100
    with patch(
        "api.llm.factory.LLMProviderFactory.get_provider",
        return_value=_provider_answering(answer),
    ):
        proposal = propose_article_post_text(ARTICLE, {"provider": "ollama"})

    assert proposal.generated is True
    assert len(proposal.text) <= room
    assert set(proposal.text.split(" ")) == {"word"}


def test_the_generated_text_fits_the_limit() -> None:
    provider = MagicMock()
    provider.create_chat_completion.return_value.choices = [
        MagicMock(message=MagicMock(content="x" * 400))
    ]
    with patch(
        "api.llm.factory.LLMProviderFactory.get_provider", return_value=provider
    ):
        text = propose_article_post_text(ARTICLE, {"provider": "ollama"}).text

    assert len(fit_post_text(text)) <= BLUESKY_MAX_CHARS
    prompt = provider.create_chat_completion.call_args.kwargs["messages"][0]["content"]
    assert "Storm hits" in prompt


def test_the_link_is_posted_as_a_link() -> None:
    client = MagicMock()
    client.send_post.return_value.uri = URI
    with patch("atproto.Client", return_value=client):
        post_to_bluesky("h", "p", f"Read {LINK} now", link=LINK)

    sent = client.send_post.call_args.args[0]
    assert sent.build_text() == f"Read {LINK} now"
    (facet,) = sent.build_facets()
    assert facet.features[0].uri == LINK
    assert facet.index.byte_start == len("Read ")
    assert facet.index.byte_end == len("Read ") + len(LINK)


def test_the_link_goes_out_as_a_card_of_the_article() -> None:
    client = MagicMock()
    client.send_post.return_value.uri = URI
    with patch("atproto.Client", return_value=client):
        post_to_bluesky(
            "h",
            "p",
            "Just words",
            link=LINK,
            link_title="Storm hits",
            link_description="<p>A&nbsp;storm &amp; rain.</p>\n<img src='x'>"
            + "z" * 400,
        )

    # The text is untouched: the link is beside it, not in it.
    assert client.send_post.call_args.args[0] == "Just words"
    card = client.send_post.call_args.kwargs["embed"].external
    assert card.uri == LINK
    assert card.title == "Storm hits"
    # Plain text, of a bounded length.
    assert card.description.startswith("A storm & rain. zzz")
    assert len(card.description) <= 300


@pytest.mark.parametrize(
    "summary, shown",
    [
        ("<p>A storm.</p><p>Rain follows.</p>", "A storm. Rain follows."),
        ("A storm.<br/>Rain follows.", "A storm. Rain follows."),
        ("<UL><LI>Storm</LI><LI>Rain</LI></UL>", "Storm Rain"),
        # A tag inside a word does not break it.
        ("A <b>st</b>orm, <i>rain</i>.", "A storm, rain."),
        ("<pre>Storm</pre>s", "Storms"),
        ("5 < 6 and p > 1", "5 < 6 and p > 1"),
    ],
)
def test_the_cards_description_keeps_paragraphs_apart(summary: str, shown: str) -> None:
    from api.bluesky_ops import _link_card

    assert _link_card(LINK, "Storm hits", summary).external.description == shown


def test_a_card_without_a_title_is_named_by_its_link() -> None:
    client = MagicMock()
    client.send_post.return_value.uri = URI
    with patch("atproto.Client", return_value=client):
        post_to_bluesky("h", "p", "Words", link=LINK)

    card = client.send_post.call_args.kwargs["embed"].external
    assert (card.title, card.description) == (LINK, "")


def test_without_a_link_the_text_is_posted_plain() -> None:
    client = MagicMock()
    client.send_post.return_value.uri = URI
    with patch("atproto.Client", return_value=client):
        post_to_bluesky("h", "p", "Plain")

    assert client.send_post.call_args.args[0] == "Plain"
    assert client.send_post.call_args.kwargs["embed"] is None


@pytest.mark.parametrize(
    "language, named",
    [("fi", "(language code: fi)"), ("xx", None), ("", None), (None, None)],
)
def test_the_prompt_names_the_language_only_when_it_is_known(language, named) -> None:
    provider = MagicMock()
    provider.create_chat_completion.return_value.choices = [
        MagicMock(message=MagicMock(content="Myrsky iskee"))
    ]
    with patch(
        "api.llm.factory.LLMProviderFactory.get_provider", return_value=provider
    ):
        propose_article_post_text(
            {**ARTICLE, "language": language}, {"provider": "ollama"}
        )

    prompt = provider.create_chat_completion.call_args.kwargs["messages"][0]["content"]
    assert "the same language as the title" in prompt
    assert "language code" in prompt if named else "language code" not in prompt
    if named:
        assert named in prompt
    assert "xx" not in prompt
