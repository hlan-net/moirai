# Mongo Constants for Mango Queries
MONGO_ELEM_MATCH = "$elemMatch"
MONGO_REGEX = "$regex"
MONGO_OR = "$or"
MONGO_IN = "$in"
MONGO_GT = "$gt"
MONGO_GTE = "$gte"
MONGO_LTE = "$lte"

# Article search (#387). The Mango index holds every field the search reads,
# so a search is answered from the index without loading a document.
# `use_index` names the design document, so the index is created with one.
ARTICLE_SEARCH_INDEX = "idx_search_text"
ARTICLE_SEARCH_TEXT_FIELDS = ("title", "summary", "content")
ARTICLE_SEARCH_INDEX_FIELDS = ["published", *ARTICLE_SEARCH_TEXT_FIELDS]

# A Mango index holds only the documents that have every indexed field, and
# the search asks for a value above null, so an article where `summary` or
# `content` is absent or null would be invisible to the search. A value that
# is not text (a number, a list) matches no search and breaks the code that
# renders the result. Ingestion writes a string for both; this partial index
# lists the articles where one is absent or not a string (written by older
# code or by hand), and start-up gives them an empty string. It is normally
# empty, so reading it costs nothing.
ARTICLE_SEARCH_GAPS_INDEX = "idx_search_gaps"
ARTICLE_SEARCH_BACKFILL_FIELDS = ("summary", "content")
ARTICLE_SEARCH_GAPS_SELECTOR = {
    MONGO_OR: [
        clause
        for field in ARTICLE_SEARCH_BACKFILL_FIELDS
        for clause in (
            {field: {"$exists": False}},
            {field: {"$not": {"$type": "string"}}},
        )
    ]
}

# Which Issues hold an article, or another Issue (#378). The stream asks this
# for every page of articles. A view answers it from an index, by the links
# of the page; without it CouchDB reads every Issue to test its members,
# which grows with the Events the grouping makes. The value is what the
# stream shows of an Issue, so no Issue document is loaded: for an Event of
# the grouping also its mark (`origin`) and how many publishers report it
# (`sources`, null for other Issues) and in how many languages (`languages`,
# from the list the grouping keeps in `event.languages`, #469; null when the
# Issue has no list).
ISSUE_MEMBERS_DESIGN_DOC = "members"
ISSUE_MEMBERS_VIEW = "by_member"
ISSUE_MEMBERS_VIEWS = {
    ISSUE_MEMBERS_VIEW: {
        "map": """
function (doc) {
  if (!Array.isArray(doc.members)) { return; }
  var publishers = {};
  var sources = null;
  if (doc.origin === 'event_group' && doc.event &&
      Array.isArray(doc.event.articles)) {
    doc.event.articles.forEach(function (article) {
      if (article && typeof article.publisher === 'string' && article.publisher &&
          typeof article.copy_of !== 'string') {
        publishers[article.publisher] = true;
      }
    });
    sources = Object.keys(publishers).length;
  }
  var languages = null;
  if (doc.origin === 'event_group' && doc.event &&
      Array.isArray(doc.event.languages)) {
    var codes = {};
    doc.event.languages.forEach(function (code) {
      if (typeof code === 'string' && code) { codes[code] = true; }
    });
    languages = Object.keys(codes).length;
  }
  var summary = {
    title: doc.title || null,
    kind: doc.kind || null,
    status: doc.status || null,
    origin: doc.origin || null,
    sources: sources,
    languages: languages
  };
  var seen = {};
  doc.members.forEach(function (member) {
    if (!member || typeof member.id !== 'string') { return; }
    if (member.type !== 'article' && member.type !== 'issue') { return; }
    var key = member.type + ' ' + member.id;
    if (seen[key]) { return; }
    seen[key] = true;
    emit([member.type, member.id], summary);
  });
}
""".strip()
    }
}


# An article of an Event that repeats another publisher's text names the
# original here, in `event.articles`; it is not counted as a source.
EVENT_ARTICLE_COPY_OF = "copy_of"


def event_source_count(articles: object) -> int:
    """How many publishers report an Event with a text of their own.

    The count of the members view (``ISSUE_MEMBERS_VIEWS``): the distinct
    non-empty publishers of ``event.articles``, without the copies.
    """
    if not isinstance(articles, list):
        return 0
    return len(
        {
            article["publisher"]
            for article in articles
            if isinstance(article, dict)
            and isinstance(article.get("publisher"), str)
            and article["publisher"]
            and not isinstance(article.get(EVENT_ARTICLE_COPY_OF), str)
        }
    )


# An Issue that the event grouping made (issue #378) carries this in `origin`.
EVENT_GROUP_ORIGIN = "event_group"


# A Trend that the linking of Events made (issue #393) carries this.
TREND_LINK_ORIGIN = "trend_link"
AUTOMATIC_ORIGINS = (EVENT_GROUP_ORIGIN, TREND_LINK_ORIGIN)


def without_automatic_events(selector: dict) -> dict:
    """The selector, narrowed to Issues that neither the event grouping nor
    the linking of Events into Trends made.

    The grouping adds tens of Events a day, and the linking makes Trends of
    them; the lists that people and agents
    read are of the Issues somebody made, unless a caller asks otherwise.
    An Issue that somebody made has no `origin` at all, and CouchDB matches
    neither `$ne` nor `$not` against a missing field, so its absence is
    named as a case of its own.
    """
    made_by_somebody = {
        "$or": [
            {"origin": {"$exists": False}},
            {"origin": {"$nin": list(AUTOMATIC_ORIGINS)}},
        ]
    }
    if not selector:
        return made_by_somebody
    return {"$and": [selector, made_by_somebody]}


# What CouchDB answers to a write it has taken. 202 is a write stored by
# fewer nodes of a cluster than the quorum asks for, before the others have
# confirmed it: it is saved, and reaches the rest by itself.
COUCHDB_WRITE_OK = (200, 201, 202)
