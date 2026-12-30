"""Unit tests for the linking and grouping rules of tasks/event_groups.py (#378)."""

import math
from datetime import datetime, timedelta, timezone

import pytest

from tasks.event_groups import (
    Article,
    EventGroups,
    WordWeights,
    copies,
    embedding_similarity,
    is_linked,
    normalise,
    publisher,
    same_text,
    sources,
    tokenize,
    word_similarity,
)

T0 = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)


def _direction(degrees: float) -> tuple[float, ...]:
    """A unit vector; two of them are as similar as the cosine of their angle."""
    radians = math.radians(degrees)
    return (math.cos(radians), math.sin(radians))


def _article(
    doc_id: str,
    degrees: float,
    source: str,
    hours: float = 0,
    words: dict | None = None,
) -> Article:
    return Article(
        id=doc_id,
        published=T0 + timedelta(hours=hours),
        publisher=source,
        embedding=_direction(degrees),
        words=words or {},
    )


# --- publisher ---------------------------------------------------------------


@pytest.mark.parametrize(
    "link, expected",
    [
        ("https://www.theguardian.com/world/2026/nov/20/x", "theguardian.com"),
        ("https://feeds.theguardian.com/y", "theguardian.com"),
        ("https://www.bbc.co.uk/news/articles/abc", "bbc.co.uk"),
        ("https://www.news.gov.uk/a", "news.gov.uk"),
        ("https://g1.globo.com.br/a", "globo.com.br"),
        ("https://www.abc.net.au/news/a", "abc.net.au"),
        ("https://www.nzherald.co.nz/a", "nzherald.co.nz"),
        ("https://t.co/abc", "t.co"),
        ("https://edition.cnn.com/a", "cnn.com"),
        ("https://yle.fi/a/74-20123456", "yle.fi"),
        ("HTTPS://WWW.HS.FI/maailma/art-1.html", "hs.fi"),
    ],
)
def test_publisher_is_the_registrable_domain_of_the_link(link, expected) -> None:
    assert publisher(link) == expected


def test_two_feeds_of_one_publisher_are_one_publisher() -> None:
    main = publisher("https://www.theguardian.com/a", "https://www.theguardian.com/rss")
    world = publisher(
        "https://www.theguardian.com/a", "https://www.theguardian.com/world/rss"
    )

    assert main == world


def test_publisher_falls_back_to_the_feed_and_then_to_nothing() -> None:
    assert publisher(None, "https://www.is.fi/rss/tuoreimmat.xml") == "is.fi"
    assert publisher("", None) == ""
    assert publisher("not a url") == ""


# --- word weights -------------------------------------------------------------


def test_tokenize_lowercases_and_drops_single_characters() -> None:
    assert tokenize("Ukraina iski Krimin siltaan – a 2. kerran") == [
        "ukraina",
        "iski",
        "krimin",
        "siltaan",
        "kerran",
    ]


def _weights() -> WordWeights:
    texts = [f"news about subject {n}" for n in range(8)]
    texts += ["storm hits coast", "storm closes port"]
    return WordWeights.fit(texts)


def test_a_rare_word_weighs_more_than_a_common_one() -> None:
    weights = _weights()

    assert weights.weight("port") > weights.weight("storm") > 0


def test_a_word_in_too_many_articles_weighs_nothing() -> None:
    weights = _weights()

    # "news" is in 8 of 10 articles.
    assert weights.weight("news") == 0
    assert "news" not in weights.vector("news about the storm")


def test_a_word_not_seen_at_the_fit_counts_as_the_rarest() -> None:
    weights = _weights()

    assert weights.weight("pattinson") > weights.weight("port")
    assert "pattinson" in weights.vector("Pattinson is the new Bond")


def test_word_vectors_have_unit_length_and_compare_by_shared_words() -> None:
    weights = _weights()
    same_a = weights.vector("Storm closes the port of Kotka")
    same_b = weights.vector("Port of Kotka closed by storm")
    other = weights.vector("Election debate in Madrid")

    assert sum(v * v for v in same_a.values()) == pytest.approx(1)
    assert word_similarity(same_a, same_b) > 0.5
    assert word_similarity(same_a, other) == 0
    assert word_similarity(same_a, same_b) == pytest.approx(
        word_similarity(same_b, same_a)
    )


def test_an_empty_text_has_no_words_and_matches_nothing() -> None:
    weights = _weights()

    assert weights.vector("") == {}
    assert weights.vector(None) == {}
    assert word_similarity({}, weights.vector("storm")) == 0


def test_weights_survive_storage() -> None:
    weights = _weights()

    restored = WordWeights.from_dict(weights.to_dict())

    assert restored.vector("storm closes port") == weights.vector("storm closes port")


def test_weights_without_any_article_still_work() -> None:
    weights = WordWeights.fit([])

    assert weights.vector("storm") == {"storm": pytest.approx(1)}


# --- the linking rule ---------------------------------------------------------


@pytest.mark.parametrize(
    "embedding, words, linked",
    [
        (0.80, 0.0, True),  # the embedding alone
        (0.79, 0.0, False),
        (0.60, 0.20, True),  # a weaker embedding with shared words
        (0.60, 0.19, False),
        (0.59, 0.90, False),  # words never link by themselves
    ],
)
def test_linking_rule(embedding, words, linked) -> None:
    assert is_linked(embedding, words) is linked


def test_normalise_makes_the_dot_product_a_cosine() -> None:
    a, b = normalise([3, 0]), normalise([5, 5])

    assert embedding_similarity(a, b) == pytest.approx(math.cos(math.radians(45)))
    assert normalise([0, 0]) == (0, 0)


# --- grouping -----------------------------------------------------------------


def test_one_event_from_two_publishers_is_one_flagged_group() -> None:
    groups = EventGroups()

    groups.add([_article("a", 0, "yle.fi"), _article("b", 20, "bbc.co.uk", hours=2)])

    assert groups.group_of("a") == groups.group_of("b") == "a"
    assert groups.is_flagged("a") and groups.is_flagged("b")
    assert groups.publishers("a") == {"yle.fi", "bbc.co.uk"}


def test_a_finnish_and_an_english_article_group_without_shared_words() -> None:
    weights = _weights()
    fi = _article("fi", 0, "yle.fi", words=weights.vector("Myrsky sulki sataman"))
    en = _article("en", 25, "bbc.co.uk", words=weights.vector("Storm closes port"))
    assert word_similarity(fi.words, en.words) == 0

    groups = EventGroups()
    groups.add([fi, en])

    assert groups.group_of("fi") == groups.group_of("en")


def test_shared_words_link_articles_the_embedding_alone_would_not() -> None:
    weights = _weights()
    shared = weights.vector("storm closes port")
    # 45 degrees apart: 0.71, under the 0.80 the embedding needs alone.
    with_words = [
        _article("a", 0, "yle.fi", words=shared),
        _article("b", 45, "hs.fi", words=shared),
    ]
    without_words = [_article("a", 0, "yle.fi"), _article("b", 45, "hs.fi")]

    linked, unlinked = EventGroups(), EventGroups()
    linked.add(with_words)
    unlinked.add(without_words)

    assert linked.group_of("a") == linked.group_of("b")
    assert unlinked.group_of("a") != unlinked.group_of("b")


def test_a_near_miss_on_the_same_topic_is_not_grouped() -> None:
    groups = EventGroups()

    # 60 degrees apart: 0.50. The same war, a different strike.
    groups.add([_article("a", 0, "yle.fi"), _article("b", 60, "bbc.co.uk")])

    assert groups.group_of("a") != groups.group_of("b")
    assert not groups.is_flagged("a")


def test_two_feeds_of_one_publisher_do_not_make_a_flag() -> None:
    groups = EventGroups()

    groups.add(
        [_article("a", 0, "theguardian.com"), _article("b", 5, "theguardian.com")]
    )

    assert groups.group_of("a") != groups.group_of("b")
    assert not groups.is_flagged("a")


def test_articles_too_far_apart_in_time_are_not_linked() -> None:
    groups = EventGroups()

    groups.add([_article("a", 0, "yle.fi"), _article("b", 5, "hs.fi", hours=73)])

    assert groups.group_of("a") != groups.group_of("b")


def test_a_topic_does_not_collapse_into_one_group() -> None:
    # A chain: each article is close to the next, the ends are far apart
    # (70 degrees: 0.34). Linking alone would chain all three together.
    chain = [
        _article("a", 0, "yle.fi"),
        _article("b", 35, "bbc.co.uk", hours=1),
        _article("c", 70, "dw.com", hours=2),
    ]

    groups = EventGroups()
    groups.add(chain)

    assert groups.group_of("a") != groups.group_of("c")
    assert len(groups.groups()) == 2


def test_a_group_spans_three_days_at_most() -> None:
    groups = EventGroups()
    groups.add([_article("a", 0, "yle.fi"), _article("b", 5, "hs.fi", hours=48)])

    # Within 72 hours of "b", so it is linked, but 4 days after "a".
    groups.add([_article("c", 5, "bbc.co.uk", hours=96)])

    assert groups.group_of("a") == groups.group_of("b")
    assert groups.group_of("c") == "c"


def test_the_strongest_link_decides_which_group_an_article_joins() -> None:
    # "new" is linked to both "far" (50 degrees: 0.64, with shared words) and
    # "near" (16 degrees: 0.96). "far" and "near" are too unlike to share a
    # group (66 degrees: 0.41), so "new" can join only one. Taking the weaker
    # link first would put it with "far".
    words = _weights().vector("storm closes port")
    far = _article("far", 0, "yle.fi", words=words)
    near = _article("near", 66, "hs.fi", words=words)
    new = _article("new", 50, "bbc.co.uk", hours=1, words=words)

    for existing in ([far, near], [near, far]):
        groups = EventGroups()
        groups.add(existing)
        groups.add([new])

        assert groups.group_of("new") == "near"
        assert groups.group_of("far") == "far"


def test_adding_never_takes_an_article_out_of_its_group() -> None:
    groups = EventGroups()
    groups.add([_article("a", 0, "yle.fi"), _article("b", 20, "bbc.co.uk", hours=1)])

    # A newcomer far closer to "b" than "a" is.
    groups.add([_article("c", 24, "dw.com", hours=2)])

    assert groups.group_of("a") == groups.group_of("b") == "a"


def test_the_group_id_is_the_earliest_article() -> None:
    groups = EventGroups()

    groups.add([_article("late", 0, "yle.fi", hours=5), _article("early", 10, "hs.fi")])

    assert groups.group_of("late") == "early"
    assert {a.id for a in groups.members("early")} == {"late", "early"}


def test_a_new_article_can_merge_two_groups_and_the_merge_is_reported() -> None:
    groups = EventGroups()
    first = groups.add(
        [_article("a", 0, "yle.fi"), _article("b", 50, "hs.fi", hours=1)]
    )
    assert first == []
    assert groups.group_of("a") != groups.group_of("b")

    # Between the two: close enough to each, and they to one another.
    merges = groups.add([_article("c", 25, "bbc.co.uk", hours=2)])

    assert groups.group_of("a") == groups.group_of("b") == groups.group_of("c") == "a"
    assert merges == [("b", "a")]


def test_two_publishers_under_one_country_suffix_are_two_publishers() -> None:
    assert publisher("https://www.news.gov.uk/a") != publisher(
        "https://www.bbc.co.uk/b"
    )
    assert publisher("https://a.com.br/x") != publisher("https://b.com.br/y")


def test_a_new_article_earlier_than_its_group_is_reported_too() -> None:
    # Feeds deliver late: an article can arrive after a later one.
    groups = EventGroups()
    groups.add([_article("old-id", 0, "yle.fi", hours=5)])

    gone = groups.add([_article("earlier", 10, "hs.fi", hours=1)])

    assert groups.group_of("old-id") == "earlier"
    assert gone == [("old-id", "earlier")]


def test_an_id_that_changes_twice_is_reported_under_its_last_one() -> None:
    groups = EventGroups()
    groups.add(
        [_article("b", 20, "yle.fi", hours=5), _article("c", 40, "hs.fi", hours=6)]
    )
    assert groups.group_of("b") == groups.group_of("c") == "b"

    # Both new articles are earlier than the group, and "a" is the earliest.
    gone = groups.add(
        [_article("a", 25, "dw.com", hours=1), _article("ab", 30, "bbc.co.uk", hours=2)]
    )

    assert groups.group_of("b") == "a"
    assert gone == [("b", "a")]
    assert all(now in groups.groups() for _gone, now in gone)


def test_a_merge_among_new_articles_is_not_reported() -> None:
    groups = EventGroups()

    merges = groups.add([_article("a", 0, "yle.fi"), _article("b", 10, "hs.fi")])

    assert merges == []


def test_groups_can_be_restored_and_extended() -> None:
    groups = EventGroups()
    groups.add([_article("a", 0, "yle.fi"), _article("b", 20, "bbc.co.uk", hours=1)])

    restored = EventGroups(groups.groups())
    restored.add([_article("c", 10, "dw.com", hours=2)])

    assert restored.group_of("c") == "a"
    assert restored.publishers("a") == {"yle.fi", "bbc.co.uk", "dw.com"}


def test_adding_the_same_article_twice_changes_nothing() -> None:
    groups = EventGroups()
    article = _article("a", 0, "yle.fi")

    groups.add([article])
    groups.add([article])

    assert [a.id for a in groups.members("a")] == ["a"]


# --- one text on several sites ------------------------------------------------
_WEIGHTS = WordWeights(0, {})
_STORY = _WEIGHTS.vector(
    "Tartuntataudit | Suomessa jyllää nyt influenssaepidemia. Suomessa on "
    "todettu poikkeuksellisen paljon influenssatapauksia joulukuun aikana."
)
_STORY_OTHER_KICKER = _WEIGHTS.vector(
    "Suomessa jyllää nyt influenssaepidemia. Suomessa on todettu "
    "poikkeuksellisen paljon influenssatapauksia joulukuun aikana."
)
_OWN_STORY = _WEIGHTS.vector(
    "THL: Influenssaepidemia on alkanut. Tartuntojen määrä on kasvanut nopeasti, "
    "ja sairaalahoitoon on joutunut erityisesti ikääntyneitä."
)


def test_the_same_words_are_one_text_and_an_own_article_is_not() -> None:
    assert same_text(_STORY, _STORY)
    assert same_text(_STORY, _STORY_OTHER_KICKER)
    assert not same_text(_STORY, _OWN_STORY)


def test_a_short_text_is_not_judged() -> None:
    headline = _WEIGHTS.vector("Myrsky katkoi sähköt")

    assert not same_text(headline, headline)
    assert not same_text({}, {})


def test_one_text_on_two_sites_of_one_owner_does_not_make_a_flag() -> None:
    groups = EventGroups()
    groups.add(
        [
            _article("a", 0, "hs.fi", words=_STORY),
            _article("b", 2, "aamulehti.fi", hours=1, words=_STORY_OTHER_KICKER),
        ]
    )

    assert groups.group_of("a") == groups.group_of("b")
    assert groups.publishers("a") == {"hs.fi", "aamulehti.fi"}
    assert groups.sources("a") == {"hs.fi"}
    assert not groups.is_flagged("a")


def test_a_copy_beside_an_own_article_leaves_two_sources() -> None:
    members = [
        _article("a", 0, "hs.fi", words=_STORY),
        _article("b", 2, "aamulehti.fi", hours=1, words=_STORY),
        _article("c", 4, "is.fi", hours=2, words=_STORY),
        _article("d", 6, "yle.fi", hours=3, words=_OWN_STORY),
    ]
    groups = EventGroups()
    groups.add(members)

    # A copy of a copy names the first one with the text.
    assert copies(members) == {"b": "a", "c": "a"}
    assert sources(members) == {"hs.fi", "yle.fi"}
    assert groups.is_flagged("a")


def test_a_publisher_that_copies_and_also_writes_is_a_source() -> None:
    members = [
        _article("a", 0, "hs.fi", words=_STORY),
        _article("b", 2, "aamulehti.fi", hours=1, words=_STORY),
        _article("c", 4, "aamulehti.fi", hours=2, words=_OWN_STORY),
    ]

    assert copies(members) == {"b": "a"}
    assert sources(members) == {"hs.fi", "aamulehti.fi"}


def test_one_publisher_repeating_itself_is_not_a_copy() -> None:
    members = [
        _article("a", 0, "hs.fi", words=_STORY),
        _article("b", 2, "hs.fi", hours=1, words=_STORY),
    ]

    assert copies(members) == {}


def test_an_article_without_a_publisher_is_not_copied_from() -> None:
    members = [
        _article("a", 0, "", words=_STORY),
        _article("b", 2, "hs.fi", hours=1, words=_STORY),
        _article("c", 4, "yle.fi", hours=2, words=_OWN_STORY),
    ]

    assert copies(members) == {}
    assert sources(members) == {"hs.fi", "yle.fi"}
