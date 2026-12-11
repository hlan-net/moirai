"""An article cannot make the stream's RSS unparseable.

The Stream page parses /api/stream.rss; one item that is not well-formed
XML loses the whole page of articles.
"""

import xml.etree.ElementTree as ET
from datetime import datetime

from api.rss_ops import generate_rss_item_xml


def _item(article: dict) -> ET.Element:
    xml = generate_rss_item_xml(article, {}, datetime.fromisoformat)
    return ET.fromstring(f"<rss>{xml}</rss>").find("item")


def test_control_characters_of_a_feed_are_left_out() -> None:
    item = _item(
        {
            "title": "Storm\x08 over\x0b the \x1fcoast & <more>",
            "link": "https://example.com/a?b=1&c=2",
            "summary": "Line one\nLine\ttwo\x00\ufffe",
            "published": "2026-12-01T10:00:00+00:00",
            "section": "main\x0c",
            "annotations": {"topics": ["wea\x01ther"], "priority": "high"},
        }
    )

    assert item.findtext("title") == "Storm over the coast & <more>"
    assert item.findtext("link") == "https://example.com/a?b=1&c=2"
    assert item.findtext("description") == "Line one\nLine\ttwo"
    assert [c.text for c in item.findall("category")] == ["main", "weather", "high"]


def test_a_missing_text_is_empty_not_an_error() -> None:
    item = _item({"title": None, "link": None, "summary": None})

    assert item.findtext("title") == ""
    assert item.findtext("description") == ""
