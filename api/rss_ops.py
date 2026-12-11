from xml.sax.saxutils import escape, quoteattr

from api.issue_fields import KIND_EVENT

# Namespace of Moirai's own attributes in /api/stream.rss (prefix ``moirai``).
MOIRAI_RSS_NS = "https://github.com/hlan-net/moirai/ns/rss"


def _generate_category_tags(article):
    """Build category tags for the section, events, trends, and AI annotations."""
    categories = []

    # Stream section (#266): main | sports | culture | business
    section = article.get("section")
    if section:
        categories.append(
            f'    <category domain="section">{escape(str(section))}</category>'
        )

    # Events and Trends: the issues the article is a member of, attached by
    # enrich_articles_with_issues(). Each carries the issue id in a namespaced
    # attribute, so the Stream page can open the issue (#376).
    for issue in article.get("issues") or []:
        title = issue.get("title")
        if not title:
            continue
        domain = "event" if issue.get("kind", KIND_EVENT) == KIND_EVENT else "trend"
        issue_id = issue.get("id")
        attrs = f" moirai:id={quoteattr(str(issue_id))}" if issue_id else ""
        # An Event of the grouping (#378) is marked, with the number of
        # publishers that report it and of the languages of its articles
        # (#469); the page shows them on the flag.
        if issue.get("origin"):
            attrs += f" moirai:origin={quoteattr(str(issue['origin']))}"
        sources = issue.get("sources")
        if isinstance(sources, int) and not isinstance(sources, bool):
            attrs += f' moirai:sources="{sources}"'
        languages = issue.get("languages")
        if isinstance(languages, int) and not isinstance(languages, bool):
            attrs += f' moirai:languages="{languages}"'
        categories.append(
            f'    <category domain="{domain}"{attrs}>{escape(str(title))}</category>'
        )

    # AI annotations
    annotations = article.get("annotations")
    if isinstance(annotations, dict):
        categories.extend(_generate_annotation_tags(annotations))

    return "\n".join(categories) if categories else ""


def _generate_annotation_tags(annotations):
    """Helper to build XML for AI annotations."""
    tags = []
    for topic in annotations.get("topics", []):
        tags.append(f'    <category domain="topic">{escape(str(topic))}</category>')

    priority = annotations.get("priority")
    if priority:
        tags.append(
            f'    <category domain="priority">{escape(str(priority))}</category>'
        )

    sentiment = annotations.get("sentiment")
    if sentiment:
        tags.append(
            f'    <category domain="sentiment">{escape(str(sentiment))}</category>'
        )

    return tags


def generate_rss_item_xml(article, feed_title_map, parse_datetime_func):
    """
    Generate the XML string for a single RSS item.
    """
    title = escape(article.get("title", "Untitled"))
    link = escape(article.get("link", ""))
    summary = escape(article.get("summary", ""))
    published = article.get("published", "")

    # Convert ISO datetime to RFC 822 format for RSS
    pub_date = ""
    if published:
        try:
            dt = parse_datetime_func(published)
            pub_date = dt.strftime("%a, %d %b %Y %H:%M:%S %z")
        except Exception:
            pass

    category_xml = _generate_category_tags(article)

    # The document id, for what the page does to this article (#379: share).
    article_id = article.get("_id")
    id_attr = f" moirai:id={quoteattr(str(article_id))}" if article_id else ""

    # Add source feed info
    feed_url = article.get("feed_url", "")
    feed_title = feed_title_map.get(feed_url, "Unknown Source")
    source_xml = (
        f"    <source><title>{escape(feed_title)}</title></source>"
        if feed_title
        else ""
    )

    item_xml = f"""  <item>
    <title>{title}</title>
    <link>{link}</link>
    <description>{summary}</description>
    <pubDate>{pub_date}</pubDate>
    <guid isPermaLink="true"{id_attr}>{link}</guid>
{category_xml}
{source_xml}
  </item>"""

    return item_xml
