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
    assert len(cards) == 7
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


def test_credential_check_card_is_sixth_and_keeps_controls_inline():
    source = (ROOT / "index.html").read_text(encoding="utf-8")
    cards = schedule_cards()
    assert re.findall(r'<span class="schedule-index">(\d{2})</span>', source) == [
        "01", "02", "03", "04", "05", "06", "07"
    ]
    credential = cards[5]
    assert '<legend><span class="schedule-index">06</span>凭证巡检</legend>' in source
    controls = credential[1][1]
    row = controls[0]
    assert has_class(row, "schedule-enable-row")
    assert row.find(".//*[@id='credential-check-enabled']") is not None
    interval = row.find(".//*[@id='credential-check-interval']")
    assert interval is not None
    assert interval.get("type") == "number"
    assert interval.get("min") == "1"
    assert interval.get("max") == "1440"
    assert row.find(".//*[@id='credential-check-save']") is not None
    jitter = row.find(".//*[@id='credential-check-jitter']")
    assert jitter is not None
    assert jitter.get("type") == "number"
    assert jitter.get("min") == "0"
    assert jitter.get("max") == "1440"
    assert row.find(".//*[@id='credential-check-jitter-save']") is not None
    assert credential[1][2].find(".//*[@id='credential-check-interval']") is None
    assert credential[1][2].find(".//*[@id='credential-check-jitter']") is None
    assert credential[1][2].find(".//*[@id='credential-check-note']") is not None
    css = (ROOT / "style.css").read_text(encoding="utf-8")
    row = re.search(r"\.credential-check-row\s*\{([^}]+)\}", css)
    assert row is not None
    assert "flex-direction: column;" in row.group(1)
    interval_row = re.search(r"\.credential-check-row > \.inline-field\s*\{([^}]+)\}", css)
    assert interval_row is not None
    assert "width: calc(50% - 8px);" in interval_row.group(1)


@pytest.mark.parametrize("card_index,input_id,list_id", [
    (0, "time-input", "time-list"),
    (1, "claim-time-input", "claim-time-list"),
    (2, "supercore-time-input", "supercore-time-list"),
    (6, "link-check-input", "link-check-list"),
])
def test_saved_times_follow_the_picker_in_the_footer(card_index, input_id, list_id):
    body = schedule_cards()[card_index][1]
    assert body[1].find(f".//*[@id='{input_id}']") is not None
    times = body[2][0]
    assert has_class(times, "schedule-times")
    assert any(has_class(node, "schedule-caption") for node in times)
    assert times.find(f".//*[@id='{list_id}']") is not None


def test_claim_cards_have_one_caption_and_note_above_chips_and_personal_entry_beside_switch():
    for card, kind in zip(schedule_cards()[1:3], ["claim", "supercore"]):
        body = card[1]
        times = body[2][0]
        assert [node.get("id") for node in times] == [f"{kind}-times-note", f"{kind}-times-caption", f"{kind}-time-list"]
        assert not list(body[2].iter("button"))
    controls = schedule_cards()[2][1][1]
    row = controls[0]
    assert has_class(row, "schedule-enable-row")
    assert row.find(".//*[@id='supercore-rewards-enabled']") is not None
    assert row[-1].get("data-goto") == "credentials"
    source = (ROOT / "index.html").read_text(encoding="utf-8")
    for removed in ["daily-claim-next", "supercore-reward-next", "独立于提醒时刻运行，小队与个人自动领取共用这份列表。", "留空表示不执行常规领取，兜底单独控制；必须晚于 00:10。"]:
        assert removed not in source
    css = (ROOT / "style.css").read_text(encoding="utf-8")
    chips = re.findall(r"\.time-chip\s*\{([^}]+)\}", css)
    assert "min-height: 37px;" in chips[-1]
    assert "justify-content: center;" in chips[-1]
    assert "padding-inline: 11px;" in re.search(r"\.time-chip\.is-derived\s*\{([^}]+)\}", css)[1]


def test_fallback_help_follows_each_switch_and_explains_only_its_parent():
    card = schedule_cards()[3]
    assert card[0].find(".//*[@data-schedule-help]") is None
    controls = card[1][1]
    assert not any(has_class(node, "switch-note") for node in controls.iter())
    rows = list(controls[0])
    assert len(rows) == 2
    source = (ROOT / "index.html").read_text(encoding="utf-8")
    for row, kind, parent, other in zip(rows, ["daily", "supercore"], ["启用普通自动签到", "启用超核专属奖励"], ["启用超核专属奖励", "启用普通自动签到"]):
        assert has_class(row, "schedule-switch-help")
        assert row[0].get("id") == f"fallback-{kind}-enabled"
        help_button = row[1][0]
        help_text = row[1][1]
        assert "data-schedule-help" in help_button.attrib
        assert "disabled" not in help_button.attrib
        assert help_button.get("aria-controls") == f"fallback-{kind}-help"
        assert help_button.get("aria-describedby") == help_text.get("id")
        assert help_button.get("aria-expanded") == "false"
        assert help_text.get("role") == "tooltip"
        assert "hidden" in help_text.attrib
        warning = help_text.find(f".//*[@id='fallback-{kind}-help-warning']")
        assert warning is not None and has_class(warning, "notify-help-warning")
        assert "hidden" in warning.attrib
        help_source = source.split(f'id="fallback-{kind}-help"', 1)[1].split("</div>", 1)[0]
        for text in [parent, "原设置保留", "重新启用后恢复", "全程不发送群消息", "不得晚于 23:45"]:
            assert text in help_source
        if kind == "supercore":
            assert "跟随提醒但未设置提醒时刻时，跟随全局的开启项目仍会兜底" in help_source
        assert other not in help_source
    note = card[1][2].find(".//*[@id='fallback-disabled-note']")
    assert note is not None and has_class(note, "notify-warn")
    assert "hidden" in note.attrib


def test_reminder_help_and_empty_follow_warnings_are_accessible():
    cards = schedule_cards()
    reminder = cards[0][1][1].find(".//*[@id='reminder-time-help']")
    button = cards[0][1][1].find(".//*[@aria-controls='reminder-time-help']")
    assert reminder is not None and reminder.get("role") == "tooltip"
    assert "hidden" in reminder.attrib
    assert button is not None and "data-schedule-help" in button.attrib
    assert button.get("aria-describedby") == "reminder-time-help"
    source = (ROOT / "index.html").read_text(encoding="utf-8")
    help_text = re.search(r'<span[^>]*id="reminder-time-help"[^>]*>(.*?)</span>', source, re.S)
    assert help_text is not None and help_text.group(1) == (
        "若全部删除，跟随提醒的定时签到和超核领取将停止；"
        "已开启的兜底仍会在兜底时刻尝试执行。请添加提醒时刻或改用独立时刻。"
        "按群关闭所有群的通知，不影响定时签到、超核领取及兜底。"
    )
    for card, kind in zip(cards[1:3], ["claim", "supercore"]):
        select = card.find(f".//*[@id='{kind}-time-source']")
        warning = card.find(f".//*[@id='{kind}-source-warning']")
        assert select.get("aria-describedby") == warning.get("id")
        assert warning.get("aria-live") == "polite" and "hidden" in warning.attrib
        assert select.find("./option[@value='derive']").get("data-disabled-badge") == "无提醒时刻"
    css = (ROOT / "style.css").read_text(encoding="utf-8")
    for selector in ['.select-trigger[aria-invalid="true"]', ".schedule-source-warning", ".select-option-badge"]:
        assert selector in css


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
