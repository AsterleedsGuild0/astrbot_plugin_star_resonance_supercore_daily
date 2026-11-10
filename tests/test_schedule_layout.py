"""定时卡片统一分区、时刻位置与通知提示样式。"""

from html.parser import HTMLParser
from pathlib import Path
import re
from xml.etree.ElementTree import Element, SubElement

import pytest


ROOT = Path(__file__).resolve().parents[1] / "pages/manage"


class PageParser(HTMLParser):
    VOID_TAGS = {"meta", "link", "input", "img", "br", "hr"}

    def __init__(self, source):
        super().__init__()
        self.root = Element("document")
        self.stack = [self.root]
        self.feed(source)
        assert len(self.stack) == 1

    def handle_starttag(self, tag, attrs):
        node = SubElement(self.stack[-1], tag, {key: value or "" for key, value in attrs})
        if tag not in self.VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        assert self.stack[-1].tag == tag
        self.stack.pop()


def has_class(node, name):
    return name in node.get("class", "").split()


def schedule_cards():
    page = PageParser((ROOT / "index.html").read_text(encoding="utf-8"))
    return [node for node in page.root.iter("fieldset") if has_class(node, "schedule-card")]


def test_all_schedule_cards_share_description_controls_and_footer_structure():
    cards = schedule_cards()
    assert len(cards) == 6
    for card in cards:
        assert [node.tag for node in card] == ["legend", "div"]
        body = card[1]
        assert has_class(body, "schedule-card-content")
        assert has_class(body[0], "section-note")
        assert has_class(body[1], "schedule-controls")
        assert has_class(body[2], "schedule-footer")
        assert len(body) == 3
        assert all(node.get("id") for node in body[1].iter("input"))
        assert not list(body[2].iter("input"))
        notes = [node for node in body[2] if has_class(node, "notify-warn")]
        if notes:
            assert body[2][-1] is notes[0]
            assert "hidden" in notes[0].attrib


@pytest.mark.parametrize("card_index,input_id,list_id", [
    (0, "time-input", "time-list"),
    (1, "claim-time-input", "claim-time-list"),
    (5, "link-check-input", "link-check-list"),
])
def test_saved_times_follow_the_picker_in_the_footer(card_index, input_id, list_id):
    body = schedule_cards()[card_index][1]
    assert body[1].find(f".//*[@id='{input_id}']") is not None
    times = body[2][0]
    assert has_class(times, "schedule-times")
    assert has_class(times[0], "schedule-caption")
    assert times.find(f".//*[@id='{list_id}']") is not None


def test_notice_palette_and_responsive_card_layout():
    css = (ROOT / "style.css").read_text(encoding="utf-8")
    notice = re.search(r"\.notify-warn\s*\{([^}]+)\}", css)[1]
    assert "var(--notify-note)" in notice
    assert "var(--notify-note-soft)" in notice
    assert "--bad" not in notice
    assert css.count("--notify-note:") == 2
    assert css.count("--notify-note-soft:") == 2
    assert "grid-auto-rows: 1fr;" in css
    assert "grid-auto-rows: auto;" in css
    assert "overflow: visible;" in re.search(r"\.schedule-card\s*\{([^}]+)\}", css)[1]
