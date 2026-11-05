from __future__ import annotations

import logging
from pathlib import Path

from core.log_buffer import PluginLogBuffer, attach_log_buffer, detach_log_buffer


ROOT = Path(__file__).resolve().parents[1]


def test_plugin_log_buffer_keeps_only_plugin_records_and_redacts_secrets():
    buffer = PluginLogBuffer(max_records=3)
    logger = logging.getLogger("test-plugin-log-buffer")
    logger.addHandler(buffer)
    logger.setLevel(logging.DEBUG)
    try:
        logger.info("[其他插件] 不应出现在插件日志页")
        logger.info("[超核签到] stage=login success=true")
        logger.warning("[超核签到] T-ACCESS-TOKEN=secret-value")
        logger.error("[超核签到] line one\nline two")
        logger.debug("[超核签到] 最早的一条")

        rows = buffer.snapshot()
        assert len(rows) == 3
        assert rows[0]["level"] == "DEBUG"
        assert rows[0]["message"] == "[超核签到] 最早的一条"
        assert rows[1]["message"] == "[超核签到] line one line two"
        assert "secret-value" not in rows[2]["message"]
        assert rows[2]["message"].endswith("[REDACTED]")
        assert buffer.snapshot(level="ERROR")[0]["level"] == "ERROR"
    finally:
        logger.removeHandler(buffer)
        buffer.close()


def test_attach_log_buffer_captures_debug_records_and_restores_level():
    logger = logging.getLogger("test-plugin-log-buffer-debug")
    previous = logger.level
    logger.setLevel(logging.INFO)
    buffer = PluginLogBuffer()
    try:
        assert attach_log_buffer(logger, buffer)
        logger.debug("[超核签到] debug diagnostics")
        assert buffer.snapshot()[0]["level"] == "DEBUG"
    finally:
        detach_log_buffer(logger, buffer)
        buffer.close()
        logger.setLevel(previous)


def test_management_page_exposes_logs_tab_and_refresh_flow():
    html = (ROOT / "pages/manage/index.html").read_text(encoding="utf-8")
    source = (ROOT / "pages/manage/app.js").read_text(encoding="utf-8")

    assert 'id="tab-logs"' in html
    assert 'id="panel-logs"' in html
    assert 'id="logs-refresh"' in html
    assert 'id="logs-search"' in html
    assert 'id="logs-auto-refresh"' in html
    assert 'aria-checked="true"' in html
    assert 'class="logs-card"' in html
    assert 'autoRefresh: true' in source
    assert 'setLogAutoRefresh(state.logs.autoRefresh);' in source
    assert 'class="log-row-meta"' in source
    assert '<span class="log-source">超核签到</span>\n        <code class="log-message"' in source
    assert 'class="log-source"' in source
    assert 'function visibleLogs()' in source
    assert 'setInterval(() => loadLogs(), 5000)' in source
    assert 'white-space: nowrap' in (ROOT / "pages/manage/style.css").read_text(encoding="utf-8")
    assert '"logs"' in source
    assert 'apiGet("panel/logs"' in source
    assert 'limit: 500' in source
    assert 'enhanceSelect($("logs-level"));' in source
    assert 'const TABS = ["teams", "bindings", "settings", "credentials", "logs"];' in source


def test_management_log_endpoint_returns_recent_rows(tmp_path):
    from tests.test_plugin_smoke import load_plugin, panel_call

    module, plugin, _ = load_plugin(tmp_path)
    plugin._log_buffer.emit(logging.makeLogRecord({
        "levelno": logging.WARNING,
        "levelname": "WARNING",
        "msg": "[超核签到] synthetic warning",
        "args": (),
    }))
    kind, data = panel_call(module, plugin, "panel_logs", query={"limit": "1", "level": "WARNING"})

    assert kind == "json"
    assert data["logs"][0]["level"] == "WARNING"
    assert data["logs"][0]["message"] == "[超核签到] synthetic warning"
    assert data["limit"] == 1

    _, capped = panel_call(module, plugin, "panel_logs", query={"limit": "9999"})
    assert capped["limit"] == 500
