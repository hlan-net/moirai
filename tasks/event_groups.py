"""Event groups: the articles about one event, across publishers (issue #378).

Two articles are *linked* when they report the same event. A link needs an
embedding of title and summary (the caller supplies it; it is the only
signal that joins a Finnish and an English article) and the word overlap of
title and summary, weighted by how rare a word is among stored articles:

    linked  <=>  embedding >= 0.80, or embedding >= 0.60 and words >= 0.20

Links form *groups*. A group is one event, not a topic, so a link alone is
not enough to join two groups: their articles must be similar on average
(>= 0.55), their least similar pair must still be similar (>= 0.45), and
the merged group may span three days at most. The least-similar-pair
condition is what keeps neighbouring events apart (two strikes in one war,
two matches of one team).

Grouping only ever adds. Each call to ``EventGroups.add`` takes the links of
the new articles, strongest first, and never splits a group, so a reader
does not see articles vanish from an event. Two existing groups can still
merge when a new article links them; ``add`` reports those merges.

The rules and thresholds come from the comparison recorded in #378. They
belong to the embedding model used there
(``paraphrase-multilingual-MiniLM-L12-v2``); another model needs its own.

This module has no Flask, CouchDB or numeric-library dependencies so the
workers, the API and scripts can share it.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Iterable, Mapping, Optional, Sequence
from urllib.parse import urlsplit

# --- the linking rule -------------------------------------------------------
LINK_EMBEDDING_ALONE = 0.80
LINK_EMBEDDING_WITH_WORDS = 0.60
LINK_WORDS = 0.20
# Articles further apart in time than this are not compared.
LINK_WINDOW = timedelta(hours=72)

# --- the grouping rule ------------------------------------------------------
GROUP_AVERAGE_SIMILARITY = 0.55
GROUP_LEAST_SIMILARITY = 0.45
GROUP_MAX_SPAN = timedelta(days=3)
# A group is shown (flagged) when this many publishers report the event, each
# with a text of its own (see ``copies``).
FLAG_MIN_PUBLISHERS = 2

# --- one text on several sites ----------------------------------------------
# Papers of one owner publish each other's articles, and many papers publish
# a news agency's article as it is. Such a copy is not a second report of
# the event. Two articles of different publishers are the same text when the
# weighted words of their title and summary are this alike: 1.0 is the same
# words, and two articles written separately about one event are far from
# it (``LINK_WORDS`` is 0.20). The words, not the embedding, so that the
# rule does not belong to the embedding model.
SAME_TEXT_WORDS = 0.80
# A text of fewer weighted words than this is not judged: two papers can
# write the same short headline by themselves.
SAME_TEXT_MIN_WORDS = 8


def same_text(a: Mapping[str, float], b: Mapping[str, float]) -> bool:
    """Are two word vectors (``WordWeights.vector``) one text?"""
    return (
        min(len(a), len(b)) >= SAME_TEXT_MIN_WORDS
        and word_similarity(a, b) >= SAME_TEXT_WORDS
    )


# --- word weights -----------------------------------------------------------
# A word in more than this share of the articles says nothing about an event.
WORD_MAX_SHARE = 0.2
_TOKEN = re.compile(r"\b\w\w+\b")

# One publisher's feeds overlap, so sources are counted by publisher: the
# registrable part of the article's host. Under a country code, a generic
# second level (bbc.co.uk, abc.net.au, news.gov.uk, globo.com.br) belongs to
# the suffix, so such a host keeps three labels. This is a rule of thumb, not
# the Public Suffix List: it covers the news sites this is for without a
# dependency, and a suffix it does not know is taken as two labels.
_GENERIC_SECOND_LEVELS = frozenset({"co", "com", "org", "net", "gov", "ac", "edu"})


# The language an article has when none could be told (``ArticleProcessor``).
UNKNOWN_LANGUAGE = "xx"
LANGUAGE_CODE = re.compile(r"[a-z]{2,3}(-[a-z0-9]{2,8})?")


def language_code(value: object) -> str:
    """An article's language as the Issue lists it; "" when it is not known."""
    if not isinstance(value, str):
        return ""
    code = value.strip().lower()
    if code == UNKNOWN_LANGUAGE or not LANGUAGE_CODE.fullmatch(code):
        return ""
    return code


def publisher(link: Optional[str], feed_url: Optional[str] = None) -> str:
    """Return the publisher of an article: the registrable domain of its link.

    ``www.theguardian.com`` and ``feeds.theguardian.com`` are one publisher;
    ``www.bbc.co.uk`` is ``bbc.co.uk``, see ``_GENERIC_SECOND_LEVELS``. Falls
    back to the feed's host, and to an empty string when neither has one.
    """
    for url in (link, feed_url):
        host = (urlsplit(url or "").hostname or "").lower().rstrip(".")
        if not host:
            continue
        labels = host.split(".")
        under_generic_second_level = (
            len(labels) >= 3
            and len(labels[-1]) == 2
            and labels[-2] in _GENERIC_SECOND_LEVELS
        )
        take = 3 if under_generic_second_level else 2
        return ".".join(labels[-take:])
    return ""


def tokenize(text: Optional[str]) -> list[str]:
    """Lower-cased words of at least two characters."""
    return _TOKEN.findall((text or "").lower())


class WordWeights:
    """How rare each word is among the stored articles (IDF).

    Refit from the stored articles about once a day. A word that was not
    there at the fit counts as the rarest: the names in a new event are
    exactly such words, and dropping them loosens the linking rule.
    """

    def __init__(self, document_count: int, document_frequency: Mapping[str, int]):
        self.document_count = max(0, int(document_count))
        self.document_frequency = dict(document_frequency)

    @classmethod
    def fit(cls, texts: Iterable[Optional[str]]) -> "WordWeights":
        frequency: Counter[str] = Counter()
        count = 0
        for text in texts:
            count += 1
            frequency.update(set(tokenize(text)))
        return cls(count, frequency)

    def to_dict(self) -> dict:
        return {
            "document_count": self.document_count,
            "document_frequency": self.document_frequency,
        }

    @classmethod
    def from_dict(cls, data: Mapping) -> "WordWeights":
        return cls(data.get("document_count", 0), data.get("document_frequency", {}))

    def weight(self, word: str) -> float:
        """The weight of a word: 0 for a too common one, highest for an unseen one."""
        seen = self.document_frequency.get(word, 0)
        total = self.document_count
        if total and seen / total > WORD_MAX_SHARE:
            return 0.0
        return math.log((1 + total) / (1 + seen)) + 1

    def vector(self, text: Optional[str]) -> dict[str, float]:
        """The weighted words of a text, scaled to unit length."""
        weighted = {}
        for word, count in Counter(tokenize(text)).items():
            value = (1 + math.log(count)) * self.weight(word)
            if value:
                weighted[word] = value
        norm = math.sqrt(sum(value * value for value in weighted.values()))
        if not norm:
            return {}
        return {word: value / norm for word, value in weighted.items()}


def word_similarity(a: Mapping[str, float], b: Mapping[str, float]) -> float:
    """Cosine similarity of two word vectors from ``WordWeights.vector``."""
    if len(b) < len(a):
        a, b = b, a
    return sum(value * b.get(word, 0.0) for word, value in a.items())


def normalise(vector: Sequence[float]) -> tuple[float, ...]:
    """Scale an embedding to unit length, so a dot product is the cosine."""
    norm = math.sqrt(sum(value * value for value in vector))
    if not norm:
        return tuple(vector)
    return tuple(value / norm for value in vector)


def embedding_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity of two unit-length embeddings."""
    return sum(x * y for x, y in zip(a, b))


def is_linked(embedding: float, words: float) -> bool:
    """The linking rule: do two articles report the same event?"""
    return embedding >= LINK_EMBEDDING_ALONE or (
        embedding >= LINK_EMBEDDING_WITH_WORDS and words >= LINK_WORDS
    )


@dataclass(frozen=True)
class Article:
    """What the grouping needs to know of an article."""

    id: str
    published: datetime
    publisher: str
    embedding: tuple[float, ...]  # unit length, see ``normalise``
    words: Mapping[str, float] = field(default_factory=dict)  # WordWeights.vector
    # ``language_code`` of the article's own language; not used to group, only
    # carried to the Issue, which lists the languages of its articles (#469).
    language: str = ""


def _earliest(articles: Iterable[Article]) -> Article:
    return min(articles, key=lambda article: (article.published, article.id))


def copies(members: Iterable[Article]) -> dict[str, str]:
    """The articles that repeat another publisher's text: ``{copy: original}``.

    The original is the earliest article with that text; a copy of a copy
    names the same original. An article of the original's own publisher is
    not a copy here: one publisher is one source however often it writes.
    An article whose publisher is not known is neither a copy nor copied:
    it is no source, so a copy of it would leave its text without one.
    """
    originals: list[Article] = []
    found: dict[str, str] = {}
    for article in sorted(members, key=lambda a: (a.published, a.id)):
        for original in originals:
            if (
                article.publisher
                and original.publisher
                and original.publisher != article.publisher
                and same_text(article.words, original.words)
            ):
                found[article.id] = original.id
                break
        else:
            originals.append(article)
    return found


def sources(members: Iterable[Article]) -> set[str]:
    """The publishers that report with a text of their own."""
    members = list(members)
    copied = copies(members)
    return {a.publisher for a in members if a.publisher and a.id not in copied}


class EventGroups:
    """Event groups that only grow.

    A group's id is the id of its earliest article. It is stable except when
    the group gains an earlier article: by merging with a group that began
    earlier, or because a new article arrives that was published before it.
    ``add`` returns ``(gone, now)`` for every id that existed before the call
    and no longer names a group, with the id its articles are under now, so
    that whatever refers to groups by id (#393) can follow.
    """

    def __init__(self, groups: Optional[Mapping[str, Iterable[Article]]] = None):
        self._members: dict[str, list[Article]] = {}
        self._group_of: dict[str, str] = {}
        for members in (groups or {}).values():
            self._store(list(members))

    # -- reading -------------------------------------------------------------
    def group_of(self, article_id: str) -> Optional[str]:
        return self._group_of.get(article_id)

    def members(self, group_id: str) -> list[Article]:
        return list(self._members.get(group_id, ()))

    def publishers(self, group_id: str) -> set[str]:
        return {a.publisher for a in self._members.get(group_id, ()) if a.publisher}

    def sources(self, group_id: str) -> set[str]:
        """The publishers of the group that report with a text of their own."""
        return sources(self._members.get(group_id, ()))

    def is_flagged(self, article_id: str) -> bool:
        """Is the article's event reported by enough publishers to be shown?

        A publisher that only repeats another's text is not counted.
        """
        group_id = self._group_of.get(article_id)
        return (
            group_id is not None and len(self.sources(group_id)) >= FLAG_MIN_PUBLISHERS
        )

    def groups(self) -> dict[str, list[Article]]:
        return {group_id: list(members) for group_id, members in self._members.items()}

    # -- writing -------------------------------------------------------------
    def add(self, new_articles: Iterable[Article]) -> list[tuple[str, str]]:
        """Add articles and return what became of group ids that disappeared.

        Each new article starts as its own group. The links between a new
        article and every other article are then taken strongest first, and
        a link merges the two groups it joins when the grouping rule allows.
        """
        before = set(self._members)
        fresh = [a for a in new_articles if a.id not in self._group_of]
        for article in fresh:
            self._store([article])

        links = self._links(fresh)
        # A merge can make a link that was refused possible; one more pass
        # picks those up, as in the comparison the thresholds come from.
        for _ in range(2):
            for _strength, first, second in links:
                a, b = self._group_of[first], self._group_of[second]
                if a == b or not self._may_merge(a, b):
                    continue
                self._merge(a, b)
        # Read off at the end, not merge by merge: a group can change id
        # more than once in a call, and only the id it ends under is of use.
        return [
            (gone, self._group_of[gone])
            for gone in sorted(before)
            if gone not in self._members
        ]

    # -- internals -----------------------------------------------------------
    def _store(self, members: list[Article]) -> str:
        group_id = _earliest(members).id
        self._members[group_id] = members
        for article in members:
            self._group_of[article.id] = group_id
        return group_id

    def _links(self, fresh: list[Article]) -> list[tuple[float, str, str]]:
        """Links that involve a new article, strongest first."""
        fresh_ids = {article.id for article in fresh}
        everyone = [a for members in self._members.values() for a in members]
        links = []
        for new in fresh:
            for other in everyone:
                if other.id == new.id or other.publisher == new.publisher:
                    continue
                if other.id in fresh_ids and other.id < new.id:
                    continue  # a pair of new articles is taken once
                if abs(new.published - other.published) > LINK_WINDOW:
                    continue
                strength = embedding_similarity(new.embedding, other.embedding)
                if strength < LINK_EMBEDDING_WITH_WORDS:
                    continue
                if is_linked(strength, word_similarity(new.words, other.words)):
                    links.append((strength, new.id, other.id))
        links.sort(key=lambda link: (-link[0], link[1], link[2]))
        return links

    def _may_merge(self, a: str, b: str) -> bool:
        first, second = self._members[a], self._members[b]
        times = [article.published for article in first + second]
        if max(times) - min(times) > GROUP_MAX_SPAN:
            return False
        total = 0.0
        for x in first:
            for y in second:
                similarity = embedding_similarity(x.embedding, y.embedding)
                if similarity < GROUP_LEAST_SIMILARITY:
                    return False
                total += similarity
        return total / (len(first) * len(second)) >= GROUP_AVERAGE_SIMILARITY

    def _merge(self, a: str, b: str) -> None:
        self._store(self._members.pop(a) + self._members.pop(b))
